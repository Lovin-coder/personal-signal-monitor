"""Aggregate local PSM signals for the five parallel monitors. Never send or write.

Runs and observed objects use runs.at. An alert belongs to the task that first
recorded its evidence, even if other tasks later hit the same evidence. States
are current snapshots. Receipt counts use ack time, including acks of older
alerts. A receipt can represent an earlier or cloud delivery, not a new send.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys


DEFAULT_DB = Path(__file__).resolve().parents[1] / "runtime/signals.sqlite3"
BEIJING = timezone(timedelta(hours=8))
TASKS = (
    "bank_and_cmb_internship",
    "hainan666",
    "sichuan_talent_introduction",
    "state_owned_recruitment",
    "high_match_job_scan",
)
RUN_STATES = ("ok", "partial", "failed")
ALERT_STATES = ("pending", "claimed", "uncertain", "acknowledged", "suppressed", "superseded")


def boundary(value):
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if when.tzinfo is not None:
            return when.astimezone(BEIJING)
    except (ValueError, OverflowError):
        pass
    raise argparse.ArgumentTypeError("请提供含时区的 ISO 时间，如 2026-12-16T00:00:00+08:00")


def counts(db, tasks, since, until):
    # Query the combined scope separately. Per-task object and receipt counts
    # overlap, so adding them would inflate the trial totals.
    placeholders = ",".join("?" for _ in tasks)
    scope = f"r.task IN ({placeholders})"
    runs = f"""{scope} AND julianday(r.at) >= julianday(?)
                       AND julianday(r.at) < julianday(?)"""
    args = (*tasks, since, until)
    run_states = dict.fromkeys(RUN_STATES, 0)
    for status, n in db.execute(f"""
            SELECT r.status, count(*) FROM runs r WHERE {runs} GROUP BY r.status
            """, args):
        category = status if status in RUN_STATES else "other"
        run_states[category] = run_states.get(category, 0) + n
    objects, = db.execute(f"""
        SELECT count(DISTINCT e.object_id) FROM runs r
        JOIN hits h ON h.run_id = r.id JOIN evidence e ON e.id = h.evidence_id
        WHERE {runs}
        """, args).fetchone()
    origin = """alerts a JOIN evidence e ON e.id = a.evidence_id
                JOIN runs r ON r.id = e.first_run"""
    states = dict.fromkeys(ALERT_STATES, 0)
    first = 0
    for state, n, initial in db.execute(f"""
            SELECT a.state, count(*), sum(a.reason = '首次线索')
            FROM {origin} WHERE {runs} GROUP BY a.state
            """, args):
        category = state if state in ALERT_STATES else "other"
        states[category] = states.get(category, 0) + n
        first += initial or 0
    suppressed = {"cloud": 0, "local": 0, "baseline": 0}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='suppressions'").fetchone():
        for basis, n in db.execute(f"""
                SELECT s.basis, count(*) FROM {origin}
                JOIN suppressions s ON s.alert_id=a.id
                WHERE {runs} AND a.state='suppressed' GROUP BY s.basis
                """, args):
            if basis in suppressed:
                suppressed[basis] = n
    receipts, = db.execute(f"""
        SELECT count(DISTINCT a.receipt) FROM {origin}
        WHERE {scope} AND a.state = 'acknowledged' AND trim(a.receipt) <> ''
            AND julianday(a.updated_at) >= julianday(?)
            AND julianday(a.updated_at) < julianday(?)
        """, args).fetchone()
    return dict(runs=sum(run_states.values()), run_states=run_states,
                objects=objects, first_alerts=first, change_alerts=sum(states.values()) - first,
                alert_states=states, suppressed_by=suppressed, ack_receipts=receipts)


def report(path, since, until):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        return {
            "since": since,
            "until_exclusive": until,
            "basis": "按运行时间统计监测和命中。提醒归首次录入证据的任务，状态为当前快照。"
                     "回执按确认时间去重，可能含补记。合计对跨任务的对象和回执重新去重。",
            "tasks": {task: counts(db, (task,), since, until) for task in TASKS},
            "total": counts(db, TASKS, since, until),
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读汇总本机五项试运行任务，按北京时间左闭右开统计")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--since", type=boundary, required=True)
    parser.add_argument("--until", type=boundary, required=True)
    args = parser.parse_args(argv)
    if args.since >= args.until:
        parser.error("--until 须晚于 --since")
    try:
        result = report(args.db, args.since.isoformat(), args.until.isoformat())
    except (OSError, sqlite3.Error) as exc:
        print("未能读取本机台账，请检查路径和库结构。错误类型为 " + type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
