"""Read-only task and connector diagnostics. Never acquires, retries or notifies."""
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3

from . import research_policy, retrieval, xhs_routes
from .signals import CST


def event_advice(event, now):
    """A local observation, not authority to wake or stop an execution owner."""
    if event.get("manual_stop") is True:
        return "HOLD_MANUAL"
    if event.get("pending") is True or event.get("unmerged") is True:
        return "RECONCILE"
    if event.get("owner") == "running":
        return "OBSERVE_OWNER"
    if (event.get("owner") != "idle" or any(event.get(k) is not False for k in
            ("manual_stop","pending","unmerged"))):
        return "UNKNOWN"
    if event.get("retry_at"):
        retry = datetime.fromisoformat(event["retry_at"])
        if not retry.tzinfo:
            return "UNKNOWN"
        if retry > now:
            return "WAIT"
    if event.get("phase") == "claimed":
        return "CHECK_EMPTY_LEASE"
    if event.get("phase") == "progress":
        return "CHECK_CHECKPOINT"
    if event.get("phase") == "closed":
        return "CHECK_NEXT_OR_DONE"
    return "UNKNOWN"


def tools_report(db, now, hours, task=None):
    since = (now - timedelta(hours=hours)).isoformat()
    tools = {}
    for provider, tool, side, status, reason, count in db.execute("""
        SELECT c.provider,c.tool,case when c.provider='xhs' then coalesce(r.instance,'A')
            else '' end,c.status,coalesce(d.reason,''),count(*)
        FROM calls c LEFT JOIN call_diagnostics d ON d.call_id=c.id
        LEFT JOIN xhs_routes r ON r.call_id=c.id WHERE c.started>=? AND c.started<=?
          AND (? IS NULL OR c.task=?)
        GROUP BY 1,2,3,4,5 ORDER BY 1,2,3,4,5""", (since, now.isoformat(), task, task)):
        key = '/'.join(filter(None, (provider, side, tool)))
        label = status + '/' + reason if reason and reason != status else status
        summary = tools.setdefault(key, {})
        summary[label] = summary.get(label,0) + count
    return tools


def inspect(path, *, task=None, hours=24, now=None, event=None):
    if task is not None and task not in research_policy.TASKS:
        raise ValueError("unknown task")
    if type(hours) is not int or not 1 <= hours <= 168:
        raise ValueError("invalid window")
    now = (now or datetime.now(CST)).astimezone(CST)
    since = (now - timedelta(hours=hours)).isoformat()
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        # dispatch() would create tables and perform migrations. Read the existing snapshot only.
        status = retrieval.execute(db, {"op":"status"}, now)
        tools = tools_report(db,now,hours,task)
        tickets = dict(db.execute("""SELECT CASE WHEN expires<=? THEN 'expired' ELSE 'active' END,
            count(*) FROM calls WHERE status='running' AND (? IS NULL OR task=?) GROUP BY 1""",
            (now.timestamp(),task,task)))
        observed = {}
        for name, state, count in db.execute("""SELECT task,status,count(*) FROM calls
                WHERE started>=? AND started<=? AND (? IS NULL OR task=?) GROUP BY task,status""",
                (since,now.isoformat(),task,task)):
            observed.setdefault(name,{})[state]=count
        captured = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='ev_usage'").fetchone():
            for name, state, count in db.execute("""SELECT c.task,c.status,count(*) FROM calls c
                    WHERE c.started>=? AND c.started<=? AND (? IS NULL OR c.task=?)
                    AND EXISTS(SELECT 1 FROM ev_usage e WHERE e.scope=c.task AND e.call_id=c.id
                               AND e.kind='capture') GROUP BY c.task,c.status""",
                    (since,now.isoformat(),task,task)):
                captured.setdefault(name,{})[state]=count
        by_task = {}
        for name, policy in research_policy.TASKS.items():
            if task and name!=task:
                continue
            row = dict(outcomes=observed.get(name,{}),captures=captured.get(name,{}))
            if policy.access.permits("xhs","search_feeds"):
                row["xhs_holds"]=xhs_routes.eligibility(status,name)
                row["requires_gap"]=bool(policy.access.xhs_gaps)
            by_task[name]=row
        breakers = [dict(provider=g["provider"],reason=g["reason"],retry_at=g["retry_at"],
                         scope=("provider" if g["provider"] not in xhs_routes.NAMES.values()
                                else "both" if g["reason"] in xhs_routes.SHARED else "account"),
                         state="held" if g["active"] else "unconfirmed")
                    for g in status["circuits"]]
        notes = []
        if tickets.get("expired"):
            notes.append("RECONCILE_EXPIRED")
        if any("unknown" in o for o in observed.values()):
            notes.append("CHECK_UNKNOWN_RECEIPTS")
        if tickets.get("active"):
            notes.append("OBSERVE_INFLIGHT")
        if not observed:
            notes.append("NO_LEDGER_ACTIVITY")
        if breakers:
            notes.append("CHECK_RESOURCE_SCOPE")
        if event is not None:
            notes.append(event_advice(event,now))
        return dict(at=now.isoformat(),hours=hours,read_only=True,advice=notes,tools=tools,
                    tasks=by_task,tickets=tickets,circuits=breakers,
                    local_reservations={p:{k:v for k,v in values.items() if k in
                        ("daily_available","monthly_available")} for p,values in status["search_budgets"].items()},
                    open_incidents=sum(1 for item in status["outages"] if not item["recovered_at"]))
