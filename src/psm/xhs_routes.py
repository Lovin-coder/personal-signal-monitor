"""XHS routing metadata. One ledger, one shared quota, no session material."""
import datetime as dt

from .signals import require
from . import research_policy as policy

READS = frozenset({"search_feeds", "get_feed_detail"})
NAMES = {"A": "xhs", "B": "xhs_b"}  # Existing circuit rows belong to A.
HOLDS = {"verification", "restricted", "quota"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS xhs_routes(
 call_id TEXT PRIMARY KEY REFERENCES calls(id), instance TEXT NOT NULL,
 preferred TEXT NOT NULL, route TEXT NOT NULL, parent_id TEXT UNIQUE REFERENCES calls(id),
 search_id TEXT REFERENCES calls(id), cache_cause TEXT, deep INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS xhs_route_time ON xhs_routes(instance,route);
CREATE TABLE IF NOT EXISTS xhs_contacts(
 approval TEXT PRIMARY KEY, request_hash TEXT NOT NULL, task TEXT NOT NULL,
 instance TEXT NOT NULL, action TEXT NOT NULL, started TEXT NOT NULL,
 expires REAL NOT NULL, state TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS xhs_contact_time ON xhs_contacts(started);
"""


def default(task):
    return policy.TASKS[task].xhs_primary


def peer(slot):
    return "B" if slot == "A" else "A"


def scope(db, row):
    if row["provider"] != "xhs":
        return row["provider"]
    stored = db.execute("SELECT instance FROM xhs_routes WHERE call_id=?", (row["id"],)).fetchone()
    return NAMES[stored[0]] if stored else "xhs"


def paused(gate, now):
    return gate is not None and (gate["until_ts"] is None or gate["until_ts"] > now)


def gates(db):
    return {row["provider"]: row for row in db.execute(
        "SELECT * FROM circuits WHERE provider IN ('xhs','xhs_b')")}


def choose(db, req, key, now):
    """Called under the same write lock as the service-wide in-flight and quota checks."""
    task, tool = req["task"], req["tool"]
    primary = default(task)
    slot, via = primary, "primary"
    available = req.get("xhs_instances", [primary])
    require(isinstance(available, list) and all(isinstance(x, str) and x in NAMES for x in available),
            "无效的小红书实例")
    states = gates(db)
    own, other = states.get(NAMES[primary]), states.get(NAMES[peer(primary)])
    parent, source = req.get("retry_of"), req.get("search_id")
    fresh_lookup = False
    if parent is not None:
        require(isinstance(parent, str) and tool in READS and not source, "接替参数无效")
        failed = db.execute("""SELECT c.*,r.instance,r.parent_id,r.search_id,r.route
            FROM calls c JOIN xhs_routes r ON r.call_id=c.id
            LEFT JOIN call_diagnostics d ON d.call_id=c.id
            WHERE c.id=? AND c.task=? AND (c.status='timeout' OR
              (c.status='error' AND d.error_code='CONNECT_FAILED')) AND c.expires>?
            AND NOT EXISTS (SELECT 1 FROM xhs_routes WHERE parent_id=c.id)""",
            (parent, task, now)).fetchone()
        require(failed and not failed["parent_id"] and failed["instance"] == primary
                and failed["route"] in ("primary", "affinity") and own and own["reason"] == failed["status"],
                "仅本任务的首次明确超时或连接失败可接替一次")
        if failed["tool"] == "get_feed_detail":
            # Never reuse a handle on the other instance. Re-run exactly the originating search.
            origin = db.execute("SELECT cache_key FROM calls WHERE id=? AND tool='search_feeds'",
                                (failed["search_id"],)).fetchone()
            require(tool == "search_feeds" and origin and origin[0] == key, "仅可重新定位原搜索")
            fresh_lookup = True
        else:
            require(tool == failed["tool"] == "search_feeds" and key == failed["cache_key"],
                    "接替请求不匹配")
        slot, via = peer(primary), "retry"
    elif source is not None:
        require(isinstance(source, str) and tool in ("get_feed_detail", "user_profile"), "详情须绑定搜索")
        row = db.execute("""SELECT r.instance FROM calls c JOIN xhs_routes r ON r.call_id=c.id
            WHERE c.id=? AND c.task=? AND c.tool='search_feeds' AND c.status IN ('success','partial')""",
            (source, task)).fetchone()
        require(row, "没有本任务的实时搜索")
        slot, via = row[0], "affinity"
    elif tool == "search_feeds" and peer(primary) in available and not paused(other, now):
        if own and own["reason"] == "timeout" and paused(own, now):
            slot, via = peer(primary), "timeout_standby"
        elif own and own["reason"] in ("verification", "restricted") and not paused(own, now):
            # Only a later normal request, once the full shared hold has elapsed.
            since = dt.datetime.fromtimestamp(own["until_ts"], dt.timezone.utc).isoformat()
            used = db.execute("""SELECT 1 FROM xhs_routes r JOIN calls c ON c.id=r.call_id
                WHERE r.preferred=? AND r.route='after_cooldown' AND julianday(c.started)>=julianday(?)
                AND c.status NOT IN ('cache','blocked','busy','stale') LIMIT 1""", (primary, since)).fetchone()
            if not used:
                slot, via = peer(primary), "after_cooldown"
        elif primary not in available and own is None:
            slot, via = peer(primary), "unavailable"
    gate = states.get(NAMES[slot])
    # Verification / rate / quota holds apply across both transport paths.
    for state in states.values():
        if state["reason"] in HOLDS and paused(state, now):
            gate = state
            break
    cause = req.get("cache_cause")
    require(cause in (None, "cache_only", "needs_live_search", "tool_unavailable"), "未知缓存原因")
    route = dict(instance=slot, preferred=primary, route=via, parent_id=parent, search_id=source,
                 cache_cause=cause, deep=int(bool(req.get("params", {}).get("load_all_comments"))))
    return route, gate, slot not in available, fresh_lookup


def record(db, call_id, route):
    db.execute("""INSERT INTO xhs_routes(call_id,instance,preferred,route,parent_id,search_id,cache_cause,deep)
                  VALUES(:id,:instance,:preferred,:route,:parent_id,:search_id,:cache_cause,:deep)""",
               dict(route, id=call_id))


def status(db, now, circuit_status):
    states = gates(db)
    results = {}
    for slot, name in NAMES.items():
        recent = db.execute("""SELECT c.tool,c.status,c.finished FROM calls c LEFT JOIN xhs_routes r ON c.id=r.call_id
            WHERE c.provider='xhs' AND coalesce(r.instance,'A')=? AND c.finished IS NOT NULL
            ORDER BY c.finished DESC LIMIT 1""", (slot,)).fetchone()
        results[slot] = dict(circuit=circuit_status(states[name], now) if name in states else None,
                             last_attempt=dict(recent) if recent else None)
    return results


def budget(db, clock, window, per_task, shared):
    since = (clock - dt.timedelta(seconds=window)).isoformat()
    counts = {"A": 0, "B": 0}
    tasks = {}
    for slot, task, count in db.execute("""SELECT coalesce(r.instance,'A'),c.task,count(*)
            FROM calls c LEFT JOIN xhs_routes r ON r.call_id=c.id
            WHERE c.provider='xhs' AND c.started>? AND c.status NOT IN ('cache','busy','blocked','stale')
            GROUP BY 1,2
            UNION ALL SELECT instance,task,count(*) FROM xhs_contacts
            WHERE started>? GROUP BY 1,2""", (since,since)):
        counts[slot] += count
        tasks[task] = tasks.get(task, 0) + count
    return dict(window_seconds=window, task_limit=per_task, shared_limit=shared,
                used_by_instance=counts, used_by_task=tasks, remaining=max(0, shared-sum(counts.values())))


def task_budget(db, clock, task):
    cap = policy.TASKS[task].budget.xhs_limit
    usage = budget(db, clock, policy.XHS_WINDOW, cap, policy.XHS_SHARED_LIMIT)
    used = usage["used_by_task"].get(task, 0)
    return max(0, min(usage["remaining"], cap - used)), used


def contact_busy(db, now):
    return db.execute("SELECT 1 FROM xhs_contacts WHERE state='running' AND expires>? LIMIT 1",
                      (now,)).fetchone() is not None


def contact(db, req, clock, lease):
    """The host verifies consent. Only digests cross the RPC boundary."""
    import re
    task, approval = req["task"], req["approval"]
    p = policy.TASKS.get(task)
    if not p or p.mode != "manual" or not p.review_actions:
        return {"status":"skipped", "reason":"action_disabled"}
    require(isinstance(approval,str) and re.fullmatch("[a-f0-9]{64}", approval), "无效授权编号")
    if req["op"] == "contact_end":
        state = req["state"]
        require(state in ("accepted","unknown","verification","restricted","login","quota"), "无效回执")
        updated = db.execute("""UPDATE xhs_contacts SET state=?
            WHERE approval=? AND task=? AND state='running'""",(state,approval,task))
        require(updated.rowcount == 1, "授权已用或不存在")
        return {"status":state}

    slot, action, fingerprint = req["instance"], req["action"], req["request_hash"]
    require(action in ("comment","reply","dm") and slot in NAMES, "无效互动请求")
    require(isinstance(fingerprint,str) and re.fullmatch("[a-f0-9]{64}", fingerprint), "无效请求摘要")
    # A write cannot move to a standby account, including after a read failover.
    if slot != p.xhs_primary:
        return {"status":"blocked","reason":"account_mismatch"}
    if db.execute("SELECT 1 FROM xhs_contacts WHERE approval=?",(approval,)).fetchone():
        return {"status":"blocked","reason":"approval_used"}
    now = clock.timestamp()
    for name, gate in gates(db).items():
        if name == NAMES[slot] or (gate["reason"] in HOLDS and paused(gate,now)):
            return {"status":"blocked","reason":"read_recovery_required"}
    if contact_busy(db,now) or db.execute("""SELECT 1 FROM calls WHERE provider='xhs'
            AND status='running' AND expires>? LIMIT 1""",(now,)).fetchone():
        return {"status":"busy","reason":"in_flight"}
    if not task_budget(db,clock,task)[0]:
        return {"status":"blocked","reason":"local_budget"}
    db.execute("INSERT INTO xhs_contacts VALUES(?,?,?,?,?,?,?,'running')",
               (approval,fingerprint,task,slot,action,clock.isoformat(),now+lease))
    return {"status":"running"}


def pending(db, task):
    # A fresh full read at equal or greater depth resolves a missing detail.
    return [dict(r) for r in db.execute("""WITH gaps AS (
            SELECT c.note,r.deep,c.started AS last_attempt,r.instance,
                coalesce(d.reason,r.cache_cause,c.status) AS reason,
                count(*) OVER (PARTITION BY c.note,r.deep) AS attempts,
                row_number() OVER (PARTITION BY c.note,r.deep ORDER BY c.started DESC,c.rowid DESC) AS pos
            FROM xhs_routes r JOIN calls c ON c.id=r.call_id LEFT JOIN call_diagnostics d ON d.call_id=c.id
            WHERE c.task=? AND c.tool='get_feed_detail'
              AND c.status IN ('blocked','stale','busy','timeout','error','verification','unknown','restricted','login')
              AND coalesce(r.cache_cause,'')!='cache_only'
              AND NOT EXISTS (SELECT 1 FROM calls newer JOIN xhs_routes n ON n.call_id=newer.id
                  WHERE newer.note=c.note AND newer.task=c.task AND newer.status='success'
                    AND newer.finished>c.started AND n.deep>=r.deep))
            SELECT note,deep,last_attempt,instance,reason,attempts FROM gaps WHERE pos=1 ORDER BY last_attempt""",
            (task,))]
