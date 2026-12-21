"""Count local mcpToolCall metadata independently of retrieval telemetry.

Only accept the five projected fields below. No tool arguments or outputs.
The timestamp is the start of the containing turn, not a call timestamp.
"""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys

if __package__:
    from .trial_stats import TASKS, boundary
else:
    from trial_stats import TASKS, boundary


DEFAULT_DB = Path(__file__).resolve().parents[1] / "runtime/trial-audit.sqlite3"
ALL_TASKS = TASKS + ("winter_internship", "interview_inbox")
FIELDS = {"id", "server", "tool", "status", "started"}
STATES = ("completed", "failed", "cancelled", "running", "unknown")
ALIASES = {"inprogress": "running", "in_progress": "running", "pending": "running",
           "canceled": "cancelled", "interrupted": "cancelled"}
PROVIDERS = {"xiaohongshu": "xhs", "xiaohongshu_b": "xhs", "bailian_websearch": "bailian", "baidu_search":"baidu",
             "netease_mail_mcp": "netease"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_audit(
    task TEXT NOT NULL,
    call_hash TEXT NOT NULL,
    provider TEXT NOT NULL,
    tool TEXT NOT NULL,
    status TEXT NOT NULL,
    started INTEGER NOT NULL,
    PRIMARY KEY(task,call_hash)
)
"""


def label(s):
    if (not isinstance(s, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,127}", s)
            or re.search(r"(?i)(^|[_-])(sk-|bearer[-_]|eyJ[A-Za-z0-9_-]{20,})|\d{11}", s)):
        raise ValueError("name")
    return s.lower().replace("-", "_")


def normalize(row):
    if not isinstance(row, dict) or set(row) != FIELDS:
        raise ValueError("projected fields required")
    ident, started = row["id"], row["started"]
    if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,190}", ident):
        raise ValueError("id")
    if type(started) is not int or not 0 < started < 10_000_000_000:
        raise ValueError("started")
    if not isinstance(row["status"], str):
        raise ValueError("status")
    raw = row["status"].lower()
    state = ALIASES.get(raw, raw)
    if state not in STATES:
        raise ValueError("status")
    server = label(row["server"]).removeprefix("mcp__").removeprefix("codex_apps__")
    tool = label(row["tool"]).removeprefix("mcp__").removeprefix("codex_apps__")
    if server == "codex_apps":
        if "." in tool:
            server, tool = tool.split(".", 1)
        else:
            for prefix in ("gmail", "firecrawl", "automations", "google_drive", "google_calendar"):
                if tool.startswith(prefix + "_"):
                    server = prefix
                    tool = tool[len(prefix) + 1:]
                    break
    server, tool = label(server), label(tool)
    if server == "baidu_search" and tool == "baidu_web_fetch":
        server = "baidu_fetch"
    return sha256(ident.encode()).hexdigest(), PROVIDERS.get(server, server), tool, state, started


def capture(path, task, data):
    if task not in ALL_TASKS or not isinstance(data, list):
        raise ValueError("input")
    rows = [normalize(row) for row in data]
    path.parent.mkdir(parents=True, exist_ok=True)
    added = updated = 0
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(SCHEMA)
        for digest, provider, tool, state, started in rows:
            old = db.execute("SELECT provider,tool,started,status FROM tool_audit "
                             "WHERE task=? AND call_hash=?", (task, digest)).fetchone()
            if not old:
                db.execute("INSERT INTO tool_audit VALUES (?,?,?,?,?,?)",
                           (task, digest, provider, tool, state, started))
                added += 1
            elif old[:3] != (provider, tool, started):
                raise ValueError("inconsistent call identity")
            elif old[3] in ("running", "unknown") and state != old[3] and state != "unknown":
                db.execute("UPDATE tool_audit SET status=? WHERE task=? AND call_hash=?",
                           (state, task, digest))
                updated += 1
    return dict(task=task, added=added, updated=updated, unchanged=len(rows)-added-updated)


def counts():
    return dict(calls=0, **dict.fromkeys(STATES, 0), transport_success_rate=None)


def report(path, since, until, all_tasks=False):
    tasks = {k: counts() for k in (ALL_TASKS if all_tasks else TASKS)}
    providers, tools, total = {}, {}, counts()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        for task, provider, tool, state, n in db.execute("""
                SELECT task,provider,tool,status,count(*) FROM tool_audit
                WHERE started>=? AND started<? GROUP BY task,provider,tool,status
                ORDER BY task,provider,tool,status""", (since.timestamp(), until.timestamp())):
            if task not in tasks:
                continue
            if state not in STATES or label(provider) != provider or label(tool) != tool:
                raise ValueError("invalid stored metadata")
            for group in (total, tasks[task], providers.setdefault(provider, counts()),
                          tools.setdefault(provider + "/" + tool, counts())):
                group["calls"] += n
                group[state] += n
    for group in (total, *tasks.values(), *providers.values(), *tools.values()):
        known = group["completed"] + group["failed"]
        if known:
            group["transport_success_rate"] = group["completed"] / known
    return dict(since=since.isoformat(), until_exclusive=until.isoformat(),
                basis="仅按已采集的本地回合开始时间计数。传输完成率为 completed 除以 completed 与 failed 之和，"
                      "无分母为 null。完成不代表业务成功或有有效线索。不得与检索日志次数相加，缺记录不代表未调用。",
                total=total, tasks=tasks, providers=providers, tools=tools)


def main(argv=None):
    parser = argparse.ArgumentParser(description="审计本机 PSM 回合的 MCP 调用状态")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    actions = parser.add_subparsers(dest="action", required=True)
    collect = actions.add_parser("capture")
    collect.add_argument("task", choices=ALL_TASKS)
    collect.add_argument("inputfile", choices=["-"], help="仅接受 UTF-8 标准输入")
    summary = actions.add_parser("report")
    summary.add_argument("--since", type=boundary, required=True)
    summary.add_argument("--until", type=boundary, required=True)
    summary.add_argument("--all-tasks", action="store_true")
    for action in (collect, summary):
        action.add_argument("--db", type=Path, default=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.action == "capture":
            result = capture(args.db, args.task, json.loads(sys.stdin.buffer.read().decode("utf-8-sig")))
        else:
            if args.since >= args.until:
                parser.error("--until 须晚于 --since")
            result = report(args.db, args.since, args.until, args.all_tasks)
    except (ValueError, OverflowError, OSError, sqlite3.Error, RecursionError) as exc:
        print("工具审计失败，请仅传规定的脱敏元数据并检查数据库。错误类型为 " + type(exc).__name__,
              file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
