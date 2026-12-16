"""Accumulate overlapping cloud scheduler history pages, without storing results.

Input is the run_details.run_history.runs array only. Capture it at least once
per 25 runs and again at evaluation. Missing history is not evidence of failure.
"""
import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from uuid import UUID

if __package__:
    from .trial_stats import BEIJING, TASKS, boundary
else:
    from trial_stats import BEIJING, TASKS, boundary


PROJECT = Path(__file__).resolve().parents[2]
DEFAULT_DB = Path(__file__).resolve().parents[1] / "runtime/trial-cloud.sqlite3"
STATES = ("in_progress", "completed", "failed", "no_update")
SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_runs(
    task TEXT NOT NULL,
    run_hash TEXT NOT NULL,
    scheduled_for TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    recorded_status TEXT NOT NULL,
    PRIMARY KEY(task,run_hash)
)
"""


def stamp(value):
    if not isinstance(value, str):
        raise ValueError("time")
    when = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
    if when.tzinfo is None:
        raise ValueError("timezone")
    return when.astimezone(BEIJING).isoformat(timespec="microseconds")


def normalize(row):
    if not isinstance(row, dict) or not isinstance(row.get("id"), str):
        raise ValueError("run")
    run_id = UUID(row["id"])
    if row["id"].lower() not in (str(run_id), run_id.hex):
        raise ValueError("uuid")
    status = row.get("recorded_status")
    if status not in STATES:
        raise ValueError("status")
    scheduled = stamp(row.get("scheduled_for"))
    start = stamp(row.get("started_at"))
    end = None if row.get("completed_at") is None else stamp(row["completed_at"])
    # The scheduler may start a few seconds before its nominal time.
    if end is not None and (status == "in_progress" or end < start):
        raise ValueError("completion")
    return sha256(run_id.bytes).hexdigest(), scheduled, start, end, status


def capture(path, task, data):
    if task not in TASKS or not isinstance(data, list):
        raise ValueError("input")
    rows = [normalize(row) for row in data]
    path.parent.mkdir(parents=True, exist_ok=True)
    added = updated = 0
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(SCHEMA)
        for run_hash, scheduled, start, end, status in rows:
            inserted = db.execute("""
                INSERT INTO cloud_runs VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task,run_hash) DO NOTHING
                """, (task, run_hash, scheduled, start, end, status)).rowcount
            if inserted:
                added += 1
            elif status != "in_progress":
                updated += db.execute("""
                    UPDATE cloud_runs SET completed_at=?, recorded_status=?
                    WHERE task=? AND run_hash=? AND recorded_status='in_progress'
                      AND scheduled_for=? AND started_at=?
                    """, (end, status, task, run_hash, scheduled, start)).rowcount
    return dict(task=task, added=added, updated=updated, unchanged=len(rows)-added-updated)


def report(path, since, until):
    def empty():
        return dict(runs=0, run_states=dict.fromkeys(STATES, 0))

    tasks = {task: empty() for task in TASKS}
    total = empty()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        for task, status, n in db.execute("""
                SELECT task, recorded_status, count(*) FROM cloud_runs
                WHERE scheduled_for >= ? AND scheduled_for < ?
                GROUP BY task, recorded_status
                """, (since, until)):
            if task not in TASKS or status not in STATES:
                raise ValueError("unexpected category")
            for target in (tasks[task], total):
                target["runs"] += n
                target["run_states"][status] += n
    return dict(since=since, until_exclusive=until, tasks=tasks, total=total,
                basis="仅统计已采集的云端计划时间 scheduled_for，状态取最近已知值。缺记录不代表失败。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="汇总五项试运行任务的云端调度元数据")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    actions = parser.add_subparsers(dest="action", required=True)
    collect = actions.add_parser("capture")
    collect.add_argument("task", choices=TASKS)
    collect.add_argument("inputfile", help="项目根目录相对路径、绝对路径或 - 读取标准输入")
    summary = actions.add_parser("report")
    summary.add_argument("--since", type=boundary, required=True)
    summary.add_argument("--until", type=boundary, required=True)
    for action in (collect, summary):
        action.add_argument("--db", type=Path, default=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.action == "capture":
            raw = (sys.stdin.buffer.read() if args.inputfile == "-"
                   else (PROJECT / args.inputfile).read_bytes())
            result = capture(args.db, args.task, json.loads(raw.decode("utf-8-sig")))
        else:
            if args.since >= args.until:
                parser.error("--until 须晚于 --since")
            result = report(args.db, stamp(args.since.isoformat()), stamp(args.until.isoformat()))
    except (ValueError, OverflowError, OSError, sqlite3.Error) as exc:
        print("云端调度统计失败，请检查运行数组、时间及数据库。错误类型为 " + type(exc).__name__,
              file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
