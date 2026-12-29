"""Protect scheduled ledger writes; only the local runner can advance its phase."""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from .periodic_run import BANK, FIT, SOE, WINTER, FAILURES, heartbeat_slot, planned
from .signals import CST, require

SC = "sichuan_talent_introduction"
PERIODIC_WRITERS = frozenset({SOE, FIT, BANK, WINTER})
LEDGER = Path(__file__).resolve().parents[2] / "runtime" / "signals.sqlite3"


def location(db, task):
    """Resolve the actual SQLite file, not a caller-provided flag or spelling."""
    if task != SC and task not in PERIODIC_WRITERS:
        return None
    name = next(row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main")
    if not name:
        return None
    p = Path(name).resolve()
    primary = LEDGER.is_file() and LEDGER.samefile(p)
    if primary:
        p = LEDGER.resolve()
    if p.name.casefold() != "signals.sqlite3":
        return None
    periodic = p.parent / "periodic"
    folder = p.parent / "l37-sc" if task == SC else periodic / task
    # A deployed periodic tree must never fall back to unguarded writes when a
    # single task's binding disappears. Standalone analysis DBs remain usable.
    if (periodic.exists() or periodic.is_symlink() or folder.exists() or folder.is_symlink()
            or (primary and (p.parent / "l37-sc").is_dir())):
        return folder
    enrolled = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scheduled_scans'").fetchone()
    if enrolled and (task == SC or db.execute("SELECT 1 FROM scheduled_scans WHERE task=?", (task,)).fetchone()):
        return folder
    return None


def read(path):
    require(path.is_file() and not path.is_symlink(), "写入保护缺少有效状态文件，保留现场核对")
    return json.loads(path.read_bytes())


def host_record(automation_id, home=None):
    if home is None:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    source = home / "sqlite" / "codex.db"
    require(source.is_file() and not source.is_symlink(), "无法核验计划触发")
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True, timeout=3)) as c:
        c.row_factory = sqlite3.Row
        return c.execute("SELECT * FROM automations WHERE id=?", (automation_id,)).fetchone()


def periodic_slot(folder, task, home, now):
    """One host check shared by begin, checkpoint, ingest and finish."""
    b = read(folder / "binding.json")
    require(b["task"] == task, "wrong binding")
    a = host_record(b["id"], home)
    require(a and a["kind"] == "heartbeat" and a["status"] == "ACTIVE" and
            a["target_thread_id"] == b["target"] and a["rrule"] == b["rrule"] and
            sha256(a["prompt"].encode()).hexdigest() == b["digest"], "check current configuration")
    require(a["last_run_at"] and a["last_run_at"] > b["previous"], "no new trigger")
    last = datetime.fromtimestamp(a["last_run_at"] / 1000, CST)
    if task not in PERIODIC_WRITERS:
        return planned(last, now, b["hours"], b["minute"])
    parts = dict(pair.split("=",1) for pair in a["rrule"].removeprefix("RRULE:").split(";"))
    hours = [int(h) for h in parts["BYHOUR"].split(",")]
    minute = int(parts["BYMINUTE"])
    require(parts.get("FREQ") == "DAILY" and parts.get("BYSECOND","0") == "0" and
            hours == b["hours"] and minute == b["minute"], "inconsistent schedule")
    return planned(last, now, hours, minute)


def periodic_phase(state, record):
    if state.get("mode") in ("trial","accepted") and not state.get("reason") and not state.get("stop"):
        return record.get("phase") in ("cleared","finished")
    # Only a later window explicitly opened by the runner may use the old route.
    return (state.get("mode") == "stopped" and record.get("phase") == "legacy"
            and state.get("reason") in FAILURES - {"write_uncertain"})


def approved_periodic(db, folder, task, run, now):
    state = read(folder / "state.json")
    r = state.get("current") or {}
    require(state["task"] == task and periodic_phase(state,r)
            and r.get("phase") != "finished" and not state.get("manual_stop")
            and not r.get("manual_stop") and not r.get("pending"),
            "未写入。仅本轮 checkpoint 返回 ONCE 后可入账，已写或停用时先对账")
    require(run and run == r["run"] == periodic_slot(folder,task,None,now),
            "需传入本轮 --run RUN，禁止错用任务或计划窗口")
    previous = r["before"]["last"]
    require(type(previous) is int and previous >= 0 and r["before"].get("uncertain")==0,
            "缺少有效的入账基线")
    # A new unsettled request or delivery can appear between checkpoint and ingest.
    require(not db.execute("""SELECT 1 FROM alerts a JOIN evidence e ON e.id=a.evidence_id
              JOIN runs r ON r.id=e.first_run WHERE r.task=? AND a.state IN ('claimed','uncertain')
              LIMIT 1""", (task,)).fetchone(), "存在待核送达，暂停写入")
    gate = folder.parent.parent / "retrieval.sqlite3"
    require(gate.is_file() and not gate.is_symlink(), "无法核验取证状态")
    prior = set(read(folder / "binding.json")["prior_unknown"])
    with closing(sqlite3.connect(gate.resolve().as_uri()+"?mode=ro", uri=True, timeout=3)) as c:
        outstanding = c.execute("""SELECT id,status FROM calls WHERE task=?
                                 AND status IN ('running','unknown')""", (task,))
        require(all(status=="unknown" and sha256(cid.encode()).hexdigest() in prior
                    for cid,status in outstanding), "新增未决请求，暂停写入")
    return previous


def approved(folder, run, now):
    state = read(folder / "state.json")
    record = state.get("current") or (state.get("rounds") or [{}])[-1]
    legacy = (state.get("mode") == "stopped" and state.get("last_legacy") == run
              and run and record.get("run") and record["run"] < run)
    valid = (state.get("mode") in ("trial", "assessing", "accepted") and
             record.get("state") == "cleared" and not state.get("stop") and
             not record.get("critical") and record.get("metrics", {}).get("runs") == [])
    require(valid or legacy, "拒绝入账，未写入。采集阶段先执行本轮 prewrite 取得 ONE_SCAN，已入账或停试时只对账，禁止重写")
    require(run and (legacy or run == record["run"]), "需传入本轮 --run RUN，禁止跨轮入账")
    require(not record.get("pending") and not record.get("manual_stop"), "未决或手动停止，禁止入账")
    original = read(folder / "backup" / "original.json")["automation"]
    baseline = read(folder / "baseline.json")
    require(baseline["task"] == SC and original["target_thread_id"] == baseline["target"], "任务范围不符")
    a = host_record(original["id"])
    require(a and a["kind"] == "heartbeat" and a["status"] == "ACTIVE" and
            all(a[k] == original[k] for k in ("name","kind","status","target_thread_id","rrule",
                                               "model","reasoning_effort","notification_policy")) and
            sha256(a["prompt"].encode()).hexdigest() == baseline["prompt_hash"], "原计划绑定不符")
    parts = dict(pair.split("=",1) for pair in a["rrule"].removeprefix("RRULE:").split(";"))
    require(parts.get("FREQ") == "DAILY" and parts.get("BYSECOND","0") == "0", "未知计划类型")
    hours = tuple(int(h) for h in parts["BYHOUR"].split(","))
    slot = heartbeat_slot(datetime.fromtimestamp(a["last_run_at"]/1000, CST), now, hours, int(parts["BYMINUTE"]))
    require(run == slot.strftime("sc37-%Y%m%d-%H%M") and
            slot >= datetime.fromtimestamp(original["next_run_nominal_at"]/1000, CST) and
            (legacy or datetime.fromisoformat(record["slot"]) == slot), "写入许可已过期或轮次不符")
    if legacy:
        return None
    previous = record["before"]["highrun"]
    require(type(previous) is int and previous >= 0, "缺少有效的入账基线")
    return previous


def fingerprint(scan):
    return sha256(json.dumps(scan,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def receipt_matches(db, task, *, run=None, scan=None, run_id=None):
    """A scheduled page update and delivery check must refer to the committed scan."""
    folder = location(db, task)
    if folder is None:
        return True
    state = read(folder / "state.json")
    record = state.get("current") or (state.get("rounds") or [{}])[-1]
    if task in PERIODIC_WRITERS:
        if (state.get("task") != task or not periodic_phase(state,record)
                or state.get("manual_stop") or record.get("manual_stop")):
            return False
        active = record.get("run")
    elif state.get("mode") == "stopped":
        active = state.get("last_legacy")
    else:
        active = record.get("run") if record.get("state") in ("cleared","recorded","done","partial","failed") else None
    if not active or (run is not None and run != active):
        return False
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scheduled_scans'").fetchone():
        return False
    row = db.execute("""SELECT run_id,scan_hash FROM scheduled_scans
                        WHERE task=? AND run_key=? AND run_id=(SELECT max(id) FROM runs WHERE task=?)""",
                     (task,active,task)).fetchone()
    return bool(row and (run_id is None or run_id == row[0])
                and (scan is None or fingerprint(scan) == row[1]))


def write_once(db, folder, task, run, scan, insert):
    """Hold the runner lock until both the scan and its unique receipt commit."""
    require(not db.in_transaction, "受管入账必须独占事务")
    try:
        lock_path = folder / ("serial.sqlite3" if task == SC else "guard.sqlite3")
        require(folder.is_dir() and not folder.is_symlink() and
                lock_path.is_file() and not lock_path.is_symlink(), "缺少有效的任务串行锁")
        with closing(sqlite3.connect(lock_path, timeout=5)) as serial, db:
            serial.execute("BEGIN IMMEDIATE")
            db.execute("BEGIN IMMEDIATE")
            now = datetime.now(CST)
            previous = (approved(folder, run, now) if task == SC
                        else approved_periodic(db, folder, task, run, now))
            last = db.execute("SELECT COALESCE(MAX(id),0) FROM runs WHERE task=?", (task,)).fetchone()[0]
            require(previous is None or previous == last,
                    "本轮可能已入账或台账已变化，核对原记录，不重复写入")
            db.execute("""CREATE TABLE IF NOT EXISTS scheduled_scans(
                task TEXT NOT NULL, run_key TEXT NOT NULL, scan_hash TEXT NOT NULL,
                run_id INTEGER NOT NULL UNIQUE REFERENCES runs(id), PRIMARY KEY(task,run_key))""")
            require(not db.execute("SELECT 1 FROM scheduled_scans WHERE task=? AND run_key=?",
                                   (task,run)).fetchone(), "本轮已有回执，不重复入账")
            result = insert(db,scan,now.isoformat(timespec="seconds"))
            db.execute("INSERT INTO scheduled_scans(task,run_key,scan_hash,run_id) VALUES(?,?,?,?)",
                       (task,run,fingerprint(scan),result["run_id"]))
            return result
    except (KeyError, IndexError, AttributeError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("运行状态或许可不完整，禁止写入") from exc
