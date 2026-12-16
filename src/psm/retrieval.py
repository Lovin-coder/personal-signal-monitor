"""Public research gate. Fetch official allowance outside SQLite transactions."""
import argparse
import datetime as dt
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata
from contextlib import closing
from uuid import uuid4

from . import note_watch, outages, zhihu_quota as quota
from .retrieval_safe import safe_payload
from .signals import TASKS, CST, require

DB = Path(__file__).resolve().parents[2] / "runtime/retrieval.sqlite3"
SCOPES = (set(TASKS) - {"phd_admissions"}) | {"interview_inbox"}
ANNOUNCEMENT_TASKS = frozenset({
    "sichuan_talent_introduction", "state_owned_recruitment", "high_match_job_scan",
})
COMMUNITY_PROVIDERS = frozenset({"xhs", "zhihu"})
AIR_GAPS = frozenset({"window", "availability", "rules"})
TEMPORARY_LIMITS = frozenset({"verification", "restricted"})
TOOLS = {
    "xhs": {"search_feeds": 1800, "get_feed_detail": 1200, "check_login_status": 180, "user_profile": 3600},
    "zhihu": {"zhihu_search": 3600, "global_search": 3600, "zhihu_connection_status": 900},
    "bailian": {"bailian_web_search": 3600, "bailian_websearch_connection_status": 900},
    "firecrawl": {"firecrawl_search": 3600, "firecrawl_scrape": 3600, "firecrawl_credit_usage": 300},
    "web": {"search": 1200, "open": 1800},
}
FAIL = {"timeout", "verification", "login", "restricted", "quota", "error", "unknown"}
OK = {"success", "partial"}
LEASE = 240
# Local trial budget, not an assertion about any site's limits.
XHS_WINDOW = 1800
XHS_TASK_LIMIT = 12
XHS_SHARED_LIMIT = 18
SCHEMA = """
CREATE TABLE IF NOT EXISTS calls(
 id TEXT PRIMARY KEY, task TEXT, provider TEXT, tool TEXT, started TEXT, status TEXT,
 units REAL, unit TEXT, cache_key TEXT, note TEXT, expires REAL, finished TEXT, origin TEXT);
CREATE INDEX IF NOT EXISTS call_idx ON calls(provider,status,expires);
CREATE INDEX IF NOT EXISTS call_time ON calls(started);
CREATE TABLE IF NOT EXISTS cache(
 key TEXT PRIMARY KEY, origin TEXT, fetched TEXT, valid REAL, discard REAL, data TEXT);
CREATE TABLE IF NOT EXISTS circuits(
 provider TEXT PRIMARY KEY, reason TEXT, consecutive INTEGER, until_ts REAL);
CREATE TABLE IF NOT EXISTS findings(
 call_id TEXT REFERENCES calls(id), event_hash TEXT, PRIMARY KEY(call_id,event_hash));
CREATE TABLE IF NOT EXISTS comments(
 note TEXT, cid TEXT, parent TEXT, digest TEXT, first_seen TEXT, last_seen TEXT,
 PRIMARY KEY(note,cid));
CREATE TABLE IF NOT EXISTS seen(
 task TEXT, note TEXT, cid TEXT, digest TEXT, PRIMARY KEY(task,note,cid));
""" + outages.SCHEMA + quota.SCHEMA + note_watch.SCHEMA
def digest(v):
    return sha256(v.encode("utf8")).hexdigest()


def canonical(v):
    if isinstance(v, str):
        return " ".join(unicodedata.normalize("NFKC", v).split())
    if isinstance(v, list):
        return [canonical(a) for a in v]
    if isinstance(v, dict):
        return {k: canonical(a) for k, a in v.items()}
    return v


def key_for(provider, tool, params):
    # Do not persist the search or any service arguments.
    encoded = json.dumps(canonical(params), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    require(len(encoded) <= 16000 and not re.search(
        r'(?i)(xsec[_-]?token|cookie|authorization|api[_-]?key|password|bearer |signed_url|access_token)', encoded),
        "禁止提交认证材料或私有参数")
    version = ("search-v2/" if provider in ("zhihu","bailian") else
               "post-v1/" if provider=="xhs" and tool=="get_feed_detail" else "")
    return digest(version + provider + "/" + tool + "/" + encoded)


def retry_delay(n):
    return (1800, 3600, 7200)[min(3, max(n, 1)) - 1]


def migrate_pauses(db, clock):
    """Convert pre-upgrade indefinite verification holds without touching logins."""
    # Legacy provider-wide holds cannot identify the exhausted Zhihu API.
    # Live searches now require a new per-API allowance check instead.
    db.execute("DELETE FROM circuits WHERE provider='zhihu' AND reason='quota'")
    for gate in db.execute("""SELECT * FROM circuits WHERE until_ts IS NULL
                            AND reason IN ('verification','restricted')""").fetchall():
        latest, = db.execute("""SELECT MAX(finished) FROM calls WHERE provider=?
                               AND status IN ('verification','restricted')""",
                             (gate["provider"],)).fetchone()
        start = dt.datetime.fromisoformat(latest).timestamp() if latest else clock.timestamp()
        db.execute("UPDATE circuits SET until_ts=? WHERE provider=?",
                   (start + retry_delay(gate["consecutive"]), gate["provider"]))


def circuit_status(row, now):
    until = row["until_ts"]
    return dict(row, active=until is None or until > now, manual=until is None,
                retry_at=dt.datetime.fromtimestamp(until, CST).isoformat() if until is not None else None)


def breaker(db, provider, reason, now):
    current = db.execute("SELECT * FROM circuits WHERE provider=?", (provider,)).fetchone()
    if current:
        # Earlier in-flight responses cannot cancel a stronger, still-active hold.
        if current["until_ts"] is None:
            return
        if current["until_ts"] > now and reason != "login":
            if current["reason"] == "quota":
                return
            if current["reason"] in TEMPORARY_LIMITS and reason != "quota":
                return
    if reason == "success":
        db.execute("DELETE FROM circuits WHERE provider=?", (provider,))
        return
    n = 1 + (current["consecutive"] if current else 0)
    if reason == "login":
        until = None  # explicit human recovery only
    elif reason in TEMPORARY_LIMITS:
        if current and current["reason"] not in TEMPORARY_LIMITS:
            n = 1
        until = now + retry_delay(n)
    elif reason == "quota":
        until = now + 86400
    else:
        until = now + (60 if n == 1 else min(7200, 1800 * (n-1)))
    db.execute("INSERT OR REPLACE INTO circuits VALUES(?,?,?,?)", (provider,reason,n,until))


def delta(db, task, note, payload, stamp, live):
    """Global versions, separate per-task cursors. Never infer a deletion."""
    if not note:
        return {}
    result = {"new": [], "edited": [], "unchanged": 0}
    for c in payload["comments"]:
        cid = c["id"]
        fp = digest(c["text"] + "\n" + c["parent_id"])
        prev = db.execute("SELECT digest FROM comments WHERE note=? AND cid=?", (note,cid)).fetchone()
        if not live and (not prev or prev[0] != fp):
            # An older cache variant must never rewind the cursor.
            continue
        if live:
            db.execute("""INSERT INTO comments VALUES(?,?,?,?,?,?) ON CONFLICT(note,cid)
                DO UPDATE SET digest=excluded.digest,parent=excluded.parent,last_seen=excluded.last_seen""",
                (note,cid,c["parent_id"],fp,stamp,stamp))
        old = db.execute("SELECT digest FROM seen WHERE task=? AND note=? AND cid=?", (task,note,cid)).fetchone()
        if old and old[0] == fp:
            result["unchanged"] += 1
            continue
        result["edited" if old else "new"].append(cid)
        db.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?,?)", (task,note,cid,fp))
    return result


def acquire(db, req, clock, *, checked=False):
    task, provider, tool = req["task"], req["provider"], req["tool"]
    require(task in SCOPES and tool in TOOLS.get(provider, {}), "未知任务或工具")
    args = req.get("params", {})
    require(isinstance(args, dict), "参数须为对象")
    note = ""
    if tool == "get_feed_detail":
        note = args.get("feed_id", "")
        require(re.fullmatch("[0-9a-fA-F]{24}", note), "需要公开笔记编号")
    key = key_for(provider, tool, args)
    now, stamp = clock.timestamp(), clock.isoformat()
    for row in db.execute("SELECT id,provider,tool,task FROM calls WHERE status='running' AND expires<=?", (now,)).fetchall():
        db.execute("UPDATE calls SET status='unknown',finished=? WHERE id=?", (stamp,row["id"]))
        breaker(db, row["provider"], "unknown", now)
        outages.report(db, row, "unknown", stamp)
    missing = req.get("tool_missing", False)
    require(type(missing) is bool, "工具缺失标志无效")
    if missing:
        outages.report(db, req, "tool_unavailable", stamp)
    outages.touch(db, provider, task)
    db.execute("DELETE FROM cache WHERE discard<=?", (now,))
    hit = db.execute("SELECT * FROM cache WHERE key=?", (key,)).fetchone()
    if hit and note and not note_watch.current_cache(db,note,json.loads(hit["data"])):
        hit = None
    gate = db.execute("SELECT * FROM circuits WHERE provider=?", (provider,)).fetchone()
    paused = gate and (gate["until_ts"] is None or gate["until_ts"] > now)
    probe = bool(gate and not paused and gate["reason"] in TEMPORARY_LIMITS)
    busy = db.execute("""SELECT 1 FROM calls WHERE provider=? AND status='running'
                        AND (cache_key=? OR provider='xhs' OR ?)""", (provider,key,probe)).fetchone()
    state, reason = "running", ""
    guarded = provider == "zhihu" and tool in quota.SEARCH
    allowance = quota.read(db, tool, clock) if guarded else None
    extra = {}
    if hit and hit["valid"]>now:
        state = "cache"
    elif allowance and allowance["available"] == 0:
        state, reason = "blocked", "daily_quota"
        extra["retry_at"] = quota.midnight(clock)
        outages.report(db, req, reason, stamp)
    elif paused:
        state, reason = "blocked", gate["reason"]
    elif probe and tool in outages.DIAGNOSTICS:
        state, reason = "blocked", "business_request_required"
    elif busy:
        state, reason = "busy", "in_flight"
    elif missing or req.get("cache_only"):
        state, reason = "blocked", "cache_only"
    elif guarded:
        if allowance and allowance["check_error"] and allowance["retry_ts"] > now:
            state, reason = "blocked", "quota_unavailable"
            extra.update(error_code=allowance["check_error"],
                         retry_at=dt.datetime.fromtimestamp(allowance["retry_ts"], CST).isoformat())
        elif not checked:
            return {"_check_quota": [tool]}
        else:
            reserved = db.execute("""UPDATE zhihu_daily SET available=available-1
                                     WHERE day=? AND tool=? AND available>0 AND check_error IS NULL""",
                                  (quota.day(clock), tool))
            require(reserved.rowcount == 1, "未确认可用免费额度")
    elif provider == "xhs":
        start = (clock-dt.timedelta(seconds=XHS_WINDOW)).isoformat()
        total, own = db.execute("""SELECT count(*),coalesce(sum(task=?),0) FROM calls
            WHERE provider='xhs' AND started>? AND status NOT IN ('cache','busy','blocked','stale')""",
            (task,start)).fetchone()
        if total>=XHS_SHARED_LIMIT or own>=XHS_TASK_LIMIT:
            state, reason = "blocked", "local_budget"
    if state in ("busy","blocked") and hit:
        state = "stale"
    cid = uuid4().hex
    out = dict(id=cid, status=state, reason=reason, **extra)
    if state in ("cache","stale"):
        data = json.loads(hit["data"])
        out.update(payload=data, fetched=hit["fetched"], origin=hit["origin"])
        if state == "cache":
            out["delta"] = delta(db, task, note, data, stamp, False)
            ticket=note_watch.adopt_cached(db, task, note, hit["origin"], data, clock)
            if ticket:
                out["post"]={"kind":"baseline","revision":data["note_revision"],"ticket":ticket}
    if paused and reason != "daily_quota":
        out["paused"] = gate["reason"]
        out["manual"] = gate["until_ts"] is None
        out["retry_at"] = circuit_status(gate, now)["retry_at"]
    db.execute("""INSERT INTO calls(id,task,provider,tool,started,status,cache_key,note,expires,origin)
                  VALUES(?,?,?,?,?,?,?,?,?,?)""",
               (cid,task,provider,tool,stamp,state,key,note,now+LEASE,out.get("origin")))
    if reason:
        db.execute("INSERT INTO call_diagnostics VALUES(?,?,?)", (cid, reason, out.get("error_code")))
    return out


def finish(db, req, clock):
    row = db.execute("SELECT * FROM calls WHERE id=? AND status='running'", (req["id"],)).fetchone()
    require(row is not None, "没有可完成的调用或已处理")
    now, stamp = clock.timestamp(), clock.isoformat()
    provider, tool = row["provider"], row["tool"]
    status = req["status"]
    require(status in FAIL | OK, "状态无效")
    units, unit = req.get("units"), req.get("unit")
    if units is not None:
        require(type(units) in (int,float) and math.isfinite(units) and units>=0 and
                unit in ("credits","requests","tokens","points"), "仅允许实际返回的用量和单位")
    else:
        unit = None
    out = dict(id=row["id"])
    if row["expires"] <= now:
        status = "unknown"
    if status in OK:
        data = safe_payload(req.get("payload", {}))
        if data["partial"]:
            status = "partial"
        if status == "partial":
            data["partial"] = True
        ttl = TOOLS[provider][tool]
        if status == "partial" or not data["items"]:
            ttl = min(300, ttl)
        if row["note"] and not data["items"]:
            status = "error"
            breaker(db, provider, status, now)
        else:
            if status == "success":
                outages.confirm(db, row, data, stamp)
            # An incomplete response can still help the caller. Keep the
            # single-request recovery gate until live business evidence returns.
            gate = db.execute("SELECT reason FROM circuits WHERE provider=?", (provider,)).fetchone()
            if not (gate and gate["reason"] in TEMPORARY_LIMITS and
                    (not outages.usable(row, data) or status != "success" or outages.active(db, provider))):
                breaker(db, provider, "success", now)
            if row["note"]:
                out["post"]=note_watch.observe(db,row,data,req.get("note_meta"),clock)
            # No cache for status-only checks with no evidence.
            if data["items"] or data["comments"] or tool in ("search_feeds","zhihu_search","global_search","bailian_web_search","firecrawl_search","search"):
                db.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?,?,?,?)",
                           (row["cache_key"],row["id"],stamp,now+ttl,now+86400,json.dumps(data,ensure_ascii=False)))
            out.update(payload=data, fetched=stamp, delta=delta(db,row["task"],row["note"],data,stamp,True))
    elif provider == "zhihu" and status == "quota":
        # One exhausted allowance must not take down the other API for 24h.
        if tool in quota.SEARCH:
            started = dt.datetime.fromisoformat(row["started"])
            quota.exhausted(db, tool, started)
            out.update(reason="daily_quota", retry_at=quota.midnight(started))
    else:
        breaker(db, provider, status, now)
    db.execute("UPDATE calls SET status=?,finished=?,units=?,unit=? WHERE id=?",
               (status,stamp,units,unit,row["id"]))
    out["status"] = status
    if status in FAIL:
        code = quota.error_code(req.get("error_code"))
        if code and provider in ("zhihu","bailian"):
            out["error_code"] = code
        db.execute("INSERT INTO call_diagnostics VALUES(?,?,?)",
                   (row["id"], out.get("reason", status), out.get("error_code")))
        outages.report(db, row, out.get("reason", status), stamp)
        out["fallback"] = True
        gate = db.execute("SELECT * FROM circuits WHERE provider=?", (provider,)).fetchone()
        out["manual"] = bool(gate and gate["until_ts"] is None)
        if gate and "retry_at" not in out:
            out["retry_at"] = circuit_status(gate, now)["retry_at"]
    return out


def execute(db, req, clock, *, checked=False):
    op = req["op"]
    if op == "watch_plan":
        return note_watch.plan(db,req["task"],clock,req.get("candidates",[]))
    if op == "watch_set":
        return note_watch.configure(db,req["task"],req["note"],req["priority"],
                                    req["reason"],req["depth"],clock)
    if op == "begin":
        return acquire(db,req,clock,checked=checked)
    if op == "quota":
        if not checked:
            names = [k for k,v in quota.status(db,clock).items() if v["available"] != 0
                     and not (v.get("check_error") and v["retry_at"]
                              and dt.datetime.fromisoformat(v["retry_at"]) > clock)]
            if names:
                return {"_check_quota":names}
        return {"zhihu_quota": quota.status(db, clock)}
    if op == "errors":
        entries = db.execute("""SELECT c.task,c.provider,c.tool,c.started,c.status,d.reason,d.error_code
                                FROM call_diagnostics d JOIN calls c ON d.call_id=c.id
                                WHERE d.error_code IS NOT NULL OR c.status NOT IN ('busy','blocked','stale')
                                ORDER BY c.started DESC LIMIT 30""")
        return [dict(row) for row in entries]
    if op == "end":
        return finish(db,req,clock)
    if op == "credit":
        # One stable public event per fact. No query or original claim is persisted.
        event = canonical(req["event"])
        require(isinstance(event,str) and 4<=len(event)<=512, "需提供统一事件键")
        row = db.execute("SELECT * FROM calls WHERE id=?", (req["id"],)).fetchone()
        require(row is not None and row["task"]==req["task"], "无本任务调用")
        if row["status"] in ("cache","stale"):
            return {"credited":False,"reason":"cache"}
        require(row["status"] in OK, "失败调用不可归因")
        inserted = db.execute("INSERT OR IGNORE INTO findings VALUES(?,?)",
                              (row["id"],digest(event.casefold()))).rowcount
        return {"credited":bool(inserted)}
    if op == "status":
        return {"circuits":[circuit_status(r, clock.timestamp()) for r in db.execute("SELECT * FROM circuits")],
                "zhihu_quota":quota.status(db,clock),
                "outages":outages.records(db, "status"),
                "inflight":db.execute("SELECT count(*) FROM calls WHERE status='running' AND expires>?",
                                      (clock.timestamp(),)).fetchone()[0],
                "fresh":db.execute("SELECT count(*) FROM cache WHERE valid>?",(clock.timestamp(),)).fetchone()[0],
                "comment_ids":db.execute("SELECT count(*) FROM comments").fetchone()[0]}
    if op == "resume":
        require(req["provider"] in TOOLS and req.get("confirmed") is True, "已人工恢复后方可解除暂停")
        return {"resumed":db.execute("DELETE FROM circuits WHERE provider=?", (req["provider"],)).rowcount}
    raise ValueError("未知操作")


def dispatch(req, path=DB, clock=None):
    require(isinstance(req,dict), "仅接收 JSON 对象")
    if req.get("op") == "begin":
        task, provider, tool = req["task"], req["provider"], req["tool"]
        require(task in SCOPES and tool in TOOLS.get(provider, {}), "未知任务或工具")
        # Intentional skips must not read cached community data, move cursors,
        # import existing outages, or appear in tool usage and reliability totals.
        if task in ANNOUNCEMENT_TASKS and provider in COMMUNITY_PROVIDERS:
            return {"status": "skipped", "reason": "provider_disabled"}
        if task == "hainan666" and provider in COMMUNITY_PROVIDERS and req.get("announcement_gap") not in AIR_GAPS:
            return {"status": "skipped", "reason": "announcement_gap_required"}
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            now = clock.astimezone(CST) if clock else dt.datetime.now(CST)
            migrate_pauses(db, now)
            outages.import_pauses(db, now)
            result = execute(db,req,now)
        if not isinstance(result,dict) or "_check_quota" not in result:
            return result
        # No caller-supplied allowance. After fetching, recheck all active
        # guards before spending the final unit in a new short transaction.
        observations = quota.check(result["_check_quota"])
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = clock.astimezone(CST) if clock else dt.datetime.now(CST)
            for tool, value in observations.items():
                quota.update(db, tool, current, value if quota.day(now)==quota.day(current) else "DAY_CHANGED")
            return execute(db, req, current, checked=True)


def main(argv=None):
    cli = argparse.ArgumentParser(description="调研检索调度与诊断，知乎搜索放行前核实官方免费额度")
    cli.add_argument("--db",type=Path,default=DB)
    cli.add_argument("action",choices=["rpc","status","resume","quota","errors"])
    cli.add_argument("provider",nargs="?",choices=sorted(TOOLS))
    cli.add_argument("--confirmed",action="store_true")
    args = cli.parse_args(argv)
    try:
        if args.action == "rpc":
            req = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
            require(isinstance(req,dict) and req.get("op")!="resume", "不能自动解除暂停")
        else:
            req = dict(op=args.action,provider=args.provider,confirmed=args.confirmed)
        result = dispatch(req,args.db)
        print(json.dumps(result,ensure_ascii=False))
        if args.action == "quota" and any(r.get("check_error") for r in result["zhihu_quota"].values()):
            return 1
    except (ValueError,KeyError,TypeError,OverflowError,sqlite3.Error,OSError) as exc:
        print(json.dumps({"error":type(exc).__name__}))
        return 1
    return 0
