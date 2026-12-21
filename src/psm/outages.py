"""Local, provider-wide outage disclosure ledger. Never accesses a mailbox."""
import argparse
from contextlib import closing
import datetime as dt
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4

from .signals import CST, require


SCHEMA = """
CREATE TABLE IF NOT EXISTS outages(
 id TEXT PRIMARY KEY, provider TEXT NOT NULL, reason TEXT NOT NULL, opened_at TEXT NOT NULL,
 tasks TEXT NOT NULL, recovered_at TEXT, state TEXT NOT NULL DEFAULT 'pending',
 receipt_hash TEXT, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_outage ON outages(provider) WHERE recovered_at IS NULL;
CREATE TABLE IF NOT EXISTS outage_tools(
 outage_id TEXT NOT NULL REFERENCES outages(id), tool TEXT NOT NULL,
 failed_at TEXT NOT NULL, cleared INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(outage_id, tool));
"""
IMMEDIATE = {"login", "verification", "restricted", "quota", "tool_unavailable", "daily_quota"}
TRANSIENT = {"timeout", "error", "unknown"}
DIAGNOSTICS = {"check_login_status", "zhihu_connection_status",
               "bailian_websearch_connection_status", "firecrawl_credit_usage",
               "baidu_connection_status", "tavily_usage"}
ADVICE = {
    "verification": "暂时遇到验证提示。无需手动解除，冷却后由下一次正常业务请求核实。",
    "login": "请本人在原授权环境检查登录状态，完成官方登录后再解除本机暂停。",
    "restricted": "访问暂时受限。等待冷却后按需再查，不换号或绕过限制。",
    "quota": "核对服务额度和重置时间，等待恢复，勿自行充值。",
    "daily_quota": "该知乎搜索接口今日免费额度已用完或已分配，次日北京时间零点后按需复核。无需手动解锁。",
    "tool_unavailable": "检查当前工作区是否连接并启用了对应工具，核实授权和工具名称。",
}
DEFAULT_ADVICE = "已连续失败并退避。请检查网络和工具连接，等待冷却后以正常业务请求核实。"


def active(db, provider):
    return db.execute("SELECT * FROM outages WHERE provider=? AND recovered_at IS NULL",
                      (provider,)).fetchone()


def touch(db, provider, task):
    row = active(db, provider)
    if row:
        tasks = set(json.loads(row["tasks"]))
        if task not in tasks:
            db.execute("UPDATE outages SET tasks=? WHERE id=?",
                       (json.dumps(sorted(tasks | {task})), row["id"]))


def unresolved(db, provider, scope):
    row = active(db, provider)
    if not row or provider != "xhs":
        return bool(row)
    return any(item[0].startswith("B/") == (scope == "xhs_b") for item in db.execute(
        "SELECT tool FROM outage_tools WHERE outage_id=? AND cleared=0", (row["id"],)))


def report(db, source, reason, stamp, *, scope=None):
    provider, tool, task = source["provider"], source["tool"], source["task"]
    if scope == "xhs_b":
        tool = "B/" + tool
    if reason not in IMMEDIATE:
        gate = db.execute("SELECT reason, consecutive FROM circuits WHERE provider=?",
                          (scope or provider,)).fetchone()
        if (reason not in TRANSIENT or not gate or gate["reason"] != reason
                or gate["consecutive"] < 2):
            return
    row = active(db, provider)
    if row is None:
        uid = "PSMERR" + uuid4().hex[:20]
        db.execute("""INSERT INTO outages(id,provider,reason,opened_at,tasks,updated_at)
                      VALUES(?,?,?,?,?,?)""", (uid, provider, reason, stamp, json.dumps([task]), stamp))
    else:
        uid = row["id"]
        touch(db, provider, task)
        # Never re-arm delivery just because a failure acquires a more useful diagnosis.
        if row["reason"] != "login" and (row["reason"] in TRANSIENT or reason in ("verification", "login", "restricted")):
            db.execute("UPDATE outages SET reason=? WHERE id=?", (reason, uid))
    db.execute("""INSERT INTO outage_tools(outage_id,tool,failed_at) VALUES(?,?,?)
                  ON CONFLICT(outage_id,tool) DO UPDATE SET failed_at=excluded.failed_at,cleared=0""",
               (uid, tool, stamp))


def import_pauses(db, clock):
    """Adopt existing active circuit breakers on upgrade, without replaying old failures."""
    rows = db.execute("""SELECT c.* FROM circuits c WHERE (until_ts IS NULL OR until_ts>?)
                         AND NOT EXISTS (SELECT 1 FROM outages o WHERE o.provider=c.provider
                                         AND o.recovered_at IS NULL)""", (clock.timestamp(),)).fetchall()
    for gate in rows:
        if gate["reason"] not in IMMEDIATE and gate["consecutive"] < 2:
            continue
        prior = db.execute("""SELECT provider,tool,task,finished FROM calls
                              WHERE provider=? AND status=? AND finished IS NOT NULL
                              ORDER BY finished DESC LIMIT 1""",
                           (gate["provider"], gate["reason"])).fetchone()
        if prior:
            report(db, prior, gate["reason"], prior["finished"])


def usable(call, data):
    return call["tool"] not in DIAGNOSTICS and any(
        any(item.get(k) for k in ("id", "title", "summary", "url")) for item in data["items"])


def confirm(db, call, data, stamp, *, scope=None):
    """Require fresh evidence from the affected tool after the failure."""
    if not usable(call, data):
        return
    row = active(db, call["provider"])
    if not row:
        return
    for item in db.execute("SELECT * FROM outage_tools WHERE outage_id=? AND cleared=0",
                           (row["id"],)).fetchall():
        if item["tool"].startswith("B/") != (scope == "xhs_b"):
            continue
        tool = item["tool"].removeprefix("B/")
        if (tool == call["tool"] or tool in DIAGNOSTICS) and (
                dt.datetime.fromisoformat(call["started"]) >= dt.datetime.fromisoformat(item["failed_at"])):
            db.execute("UPDATE outage_tools SET cleared=1 WHERE outage_id=? AND tool=?",
                       (row["id"], item["tool"]))
    db.execute("""UPDATE outages SET recovered_at=? WHERE id=? AND NOT EXISTS
                  (SELECT 1 FROM outage_tools WHERE outage_id=? AND cleared=0)""",
               (stamp, row["id"], row["id"]))


def records(db, view):
    filters = {"list": "1", "pending": "state='pending'",
               "status": "recovered_at IS NULL OR state<>'acknowledged'"}
    rows = db.execute("SELECT id,provider,reason,opened_at,recovered_at,tasks,state FROM outages WHERE "
                      + filters[view] + " ORDER BY opened_at,id")
    output = []
    for item in rows:
        row = dict(item)
        row["tasks"] = json.loads(row["tasks"])
        row["tools"] = [t[0] for t in db.execute(
            "SELECT tool FROM outage_tools WHERE outage_id=? ORDER BY tool", (row["id"],))]
        advice = ADVICE.get(row["reason"], DEFAULT_ADVICE)
        if row["reason"] == "daily_quota" and row["provider"] in ("baidu","baidu_fetch"):
            advice = ("百度网页抓取" if row["provider"] == "baidu_fetch" else "百度搜索") + "今日免费额度已用完，次日北京时间零点后按需复核，保持免费用尽停止。"
        row["advice"] = "已恢复，当前无需操作。" if row["recovered_at"] else advice
        output.append(row)
    return output


def delivery(db, action, uid, receipt, stamp):
    row = db.execute("SELECT state,receipt_hash FROM outages WHERE id=?", (uid,)).fetchone()
    require(row, "未找到故障编号")
    old = row["state"]
    digest = None
    if action == "claim":
        require(old == "pending", "该故障已领取或已披露")
        state = "claimed"
    elif action == "uncertain":
        require(old in ("claimed", "uncertain"), "请先核对领取状态")
        state = "uncertain"
    else:
        require(action == "ack" and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", receipt or ""),
                "请核对回执编号")
        digest = sha256(receipt.encode("utf8")).hexdigest()
        require(old in ("claimed", "uncertain") or
                (old == "acknowledged" and digest == row["receipt_hash"]), "未领取或回执冲突")
        state = "acknowledged"
    if state != old:
        db.execute("UPDATE outages SET state=?,receipt_hash=?,updated_at=? WHERE id=?",
                   (state, digest, stamp, uid))
    return {"id": uid, "state": state}


def main(argv=None):
    from .retrieval import DB, SCHEMA as BASE_SCHEMA, migrate_pauses
    cli = argparse.ArgumentParser(description="本机故障披露台账，仅记状态，不发送邮件")
    cli.add_argument("--db", type=Path, default=DB)
    subs = cli.add_subparsers(dest="action", required=True)
    for name in ("pending", "list", "claim", "uncertain", "ack"):
        op = subs.add_parser(name)
        if name not in ("pending", "list"):
            op.add_argument("id")
        if name == "ack":
            op.add_argument("--receipt", required=True)
    args = cli.parse_args(argv)
    try:
        args.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(args.db, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(BASE_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            now = dt.datetime.now(CST)
            migrate_pauses(db, now)
            import_pauses(db, now)
            if args.action in ("pending", "list"):
                result = records(db, args.action)
            else:
                result = delivery(db, args.action, args.id, getattr(args, "receipt", None), now.isoformat())
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(json.dumps({"error": str(exc) if type(exc) is ValueError else type(exc).__name__},
                         ensure_ascii=False), file=sys.stderr)
        return 1
