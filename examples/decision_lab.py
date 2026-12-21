"""Reproduce design lessons on disposable ledgers. No accounts, mail or external calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Barrier

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
from psm import retrieval, signals  # noqa: E402

NOW = datetime(2030, 1, 2, 12, tzinfo=signals.CST)
DEFAULT = dict(kind="job", key="示例企业/2030春招/甲市/R7", title="示例开发岗",
               url="https://example.org/jobs/7", source="report",
               deadline="2030-01-31", published_at="2030-01-01")
TASK = {"A": "state_owned_recruitment", "B": "high_match_job_scan"}


def check(actual, expected):
    if actual != expected:
        raise AssertionError((actual, expected))


@contextmanager
def writer(path):
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db


def prepare(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(signals.SCHEMA)


def add(db, task, patch):
    return signals.ingest(db, {"task": TASK[task], "status": "ok", "items": [DEFAULT | patch]},
                          NOW.isoformat())


def changes(path):
    prepare(path)
    steps = json.loads((HERE / "notice_steps.json").read_text(encoding="utf8"))
    results = []
    for i, (name, task, patch, expected) in enumerate(steps, 1):
        with writer(path) as db:
            result = add(db, task, patch)
            counts = [db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                      for table in ("evidence", "hits", "current", "alerts WHERE state='pending'")]
            check(counts, expected)
            due = db.execute("SELECT valid_until FROM current WHERE object_id=?",
                             ("job:" + DEFAULT["key"],)).fetchone()[0][:10]
            results.append([i, name, task, *counts, result["alerts"], due])
    # These last steps are counterexamples, not the desired future behavior.
    check(results[6][-1], "2030-02-18")
    check(results[-1][-1], "2030-01-24")
    return results


def race(path):
    prepare(path)
    gate = Barrier(2, timeout=10)

    def worker(task, claim=False):
        gate.wait()
        with writer(path) as db:
            if not claim:
                return add(db, task, {})["alerts"]
            try:
                return signals.delivery(db, "claim", 1, None, NOW.isoformat())["state"]
            except ValueError as exc:
                if str(exc) != "已占用或已失效":
                    raise
                return "rejected"
    with ThreadPoolExecutor(2) as pool:
        added = sorted(pool.map(worker, TASK))
        claims = sorted(pool.map(worker, TASK, (True, True)))
    check(added, [0, 1])
    check(claims, ["claimed", "rejected"])
    with writer(path) as db:
        check(db.execute("SELECT COUNT(*) FROM hits").fetchone()[0], 2)
        add(db, "B", {"source": "official", "deadline": "2030-02-18"})
        states = [r[0] for r in db.execute("SELECT state FROM alerts ORDER BY id")]
        check(states, ["claimed", "pending"])
        signals.delivery(db, "uncertain", 1, None, NOW.isoformat())
        for _ in range(2):
            signals.delivery(db, "ack", 1, "synthetic-proof", NOW.isoformat())
        check(db.execute("SELECT state FROM alerts WHERE id=1").fetchone()[0], "acknowledged")
    return [added, claims, states]


def interleave(path, guarded):
    """Force the same order on two connections. No network or external side effects."""
    prepare(path)
    with writer(path) as db:
        add(db, "A", {})
    trace = []
    winners = []
    with (closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as a,
          closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as b):
        a.row_factory = b.row_factory = sqlite3.Row

        def see(conn):
            return conn.execute("SELECT state FROM alerts WHERE id=1").fetchone()[0]

        def step(actor, action, result):
            trace.append([actor, action, result, see(b), len(winners)])

        def take(conn, actor):
            if guarded:
                signals.delivery(conn, "claim", 1, None, NOW.isoformat())
                conn.commit()
            else:
                conn.execute("UPDATE alerts SET state='claimed' WHERE id=1")
            winners.append(actor)
            step(actor, "核对、领取、提交" if guarded else "无条件更新，立即提交", "获得资格")

        if guarded:
            a.execute("BEGIN IMMEDIATE")
        check(see(a), "pending")
        step("甲", "先占写事务，再查" if guarded else "读候选", "pending")
        if guarded:
            try:
                b.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc):
                    raise
                step("乙", "申请写事务", "写锁忙，尚未判断资格")
            else:
                raise AssertionError("Unexpected second writer")
        else:
            check(see(b), "pending")
            step("乙", "读候选", "pending")
        take(a, "甲")
        if guarded:
            b.execute("BEGIN IMMEDIATE")
            try:
                take(b, "乙")
            except ValueError as exc:
                check(str(exc), "已占用或已失效")
                b.rollback()
                step("乙", "重新申请并复查", "已占用，停止")
        else:
            take(b, "乙")
        check(see(a), "claimed")
        check(winners, ["甲"] if guarded else ["甲", "乙"])
    return trace


def cooldown(path, reason, expected):
    clock = NOW
    delays = []
    for delay in expected:
        ticket = retrieval.dispatch({"op": "begin", "task": "winter_internship", "provider": "xhs",
                                     "tool": "search_feeds", "params": {"keyword": "synthetic"}}, path, clock)
        check(ticket["status"], "running")
        result = retrieval.dispatch({"op": "end", "id": ticket["id"], "status": reason}, path, clock)
        resume = result.get("retry_at")
        if resume:
            next_time = datetime.fromisoformat(resume)
            actual = int((next_time - clock).total_seconds() / 60)
            clock = next_time
        else:
            check(result["manual"], True)
            actual = None
        check(actual, delay)
        delays.append(actual)
    with closing(sqlite3.connect(path)) as db:
        check(db.execute("SELECT COUNT(*) FROM outages").fetchone()[0], 1)
    return delays


def run():
    with tempfile.TemporaryDirectory(prefix="psm-design-") as temp:
        folder = Path(temp)
        return {"steps": changes(folder / "changes.db"), "race": race(folder / "race.db"),
                "traces": [interleave(folder / f"order-{mode}", mode) for mode in (False, True)],
                "delays": {k: cooldown(folder / k, k, values) for k, values in {
                    "timeout": [1, 30, 60, 90, 120, 120],
                    "verification": [30, 60, 120, 120],
                    "restricted": [30, 60, 120, 120], "login": [None]}.items()}}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=None))
