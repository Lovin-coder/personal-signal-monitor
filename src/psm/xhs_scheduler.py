"""Cross-process XHS admission. Only local waits; never hold SQLite locks while sleeping."""
from dataclasses import dataclass
import datetime as dt
from uuid import uuid4

from . import research_policy as policy, xhs_routes

SCHEMA = """
CREATE TABLE IF NOT EXISTS xhs_waiters(
 id TEXT PRIMARY KEY, instance TEXT NOT NULL, task TEXT NOT NULL, queued REAL NOT NULL,
 ready REAL NOT NULL, alive REAL NOT NULL);
CREATE INDEX IF NOT EXISTS xhs_note_time ON calls(note,finished) WHERE provider='xhs' AND note!='';
CREATE TABLE IF NOT EXISTS xhs_reads(
 call_id TEXT PRIMARY KEY REFERENCES calls(id), wait_ms INTEGER, profile TEXT,
 roots INTEGER, replies INTEGER, depth_limit INTEGER, reply_limit INTEGER,
 reported INTEGER, reused INTEGER, family TEXT);
CREATE INDEX IF NOT EXISTS xhs_family ON xhs_reads(family);
CREATE TABLE IF NOT EXISTS xhs_comment_parts(
 call_id TEXT REFERENCES calls(id), part INTEGER, data TEXT, PRIMARY KEY(call_id,part));
"""


@dataclass
class Wait:
    id: str
    start: float
    busy_since: float | None = None
    following: str | None = None

    @classmethod
    def create(cls, now):
        return cls(uuid4().hex, now)

    def elapsed_ms(self, now):
        return max(0, round((now-self.start)*1000))


def contention(db, slot, key, note, now, wait):
    """Reserve a single writer per note, even for different read depths."""
    if wait and wait.following:
        row = db.execute("SELECT status FROM calls WHERE id=?", (wait.following,)).fetchone()
        if not row or row[0] not in ("running","success","partial"):
            # Only the original caller may request a qualifying handoff.
            return "leader_failed"
    if xhs_routes.contact_busy(db,now):
        return "in_flight"
    active = db.execute("""SELECT coalesce(r.instance,'A'),c.cache_key,c.note,c.id
        FROM calls c LEFT JOIN xhs_routes r ON r.call_id=c.id
        WHERE c.provider='xhs' AND c.status='running' AND c.expires>?""", (now,)).fetchall()
    if not active:
        return None
    for _,k,n,cid in active:
        if k == key or (note and n == note):
            if wait:
                wait.following = cid
            return "same_request"
    # During shared restriction recovery admit only one live request across both accounts.
    if any(g["reason"] in xhs_routes.SHARED for g in xhs_routes.gates(db).values()):
        return "in_flight"
    if len(active) >= policy.XHS["global_concurrency"] or any(s==slot for s,_,_,_ in active):
        return "in_flight"
    return None


def turn(db, wait, task, slot, now, rows):
    """Aged task rotation, FIFO within a task. Budget sleepers never pin a lane."""
    cfg = policy.XHS["queue"]
    if not cfg["enabled"]:
        return True
    waiting = db.execute("""SELECT id,task,queued FROM xhs_waiters
        WHERE instance=? AND alive>? AND ready<=? ORDER BY queued,rowid""",
        (slot,now,now)).fetchall()
    if not waiting:
        return True
    heads = {}
    for ticket, owner, queued in waiting:
        if owner in policy.TASKS and xhs_routes.allowance(rows,owner,slot)["remaining"]:
            heads.setdefault(owner,(ticket,queued))
    if not heads:
        return True
    # New arrivals join behind a runnable queue. A task just served yields to a
    # different owner, unless it has already waited 30s. Priority ages out.
    recent = db.execute("""SELECT task FROM calls c JOIN xhs_routes r ON c.id=r.call_id
        WHERE r.instance=? AND status NOT IN ('blocked','busy','cache','stale')
        ORDER BY started DESC,c.rowid DESC LIMIT 1""",(slot,)).fetchone()
    def rank(owner):
        stamp = heads[owner][1]
        if now-stamp >= 30:
            return (0,0,stamp)
        return (1,int(bool(recent and recent[0]==owner)),stamp-5*cfg["priority"].get(owner,0))
    return wait is not None and heads[min(heads,key=rank)][0]==wait.id


def park(db, wait, task, slot, tool, reason, now, retry_at):
    """Return a local sleep interval or None for immediate, final refusal."""
    if not wait:
        return None
    cfg = policy.XHS["queue"]
    busy = cfg["detail_wait_seconds" if tool=="get_feed_detail" else "busy_wait_seconds"]
    manual = cfg["manual_budget_wait_seconds"] if policy.TASKS[task].mode=="manual" else 0
    if reason == "local_budget" and manual and retry_at:
        ready = dt.datetime.fromisoformat(retry_at).timestamp()
        if ready > wait.start+manual or now >= wait.start+manual:
            return None
        delay = min(5.0,max(0.05,ready-now))
    elif reason in ("in_flight","queued","same_request"):
        if wait.busy_since is None:
            wait.busy_since = now
        left = min(wait.busy_since+busy, wait.start+max(manual,busy))-now
        if left <= 0:
            return None
        delay = min(0.65,left)
        # A follower of another instance's request cannot occupy the free lane.
        ready = now+delay+5 if reason=="same_request" else now
    else:
        return None
    db.execute("""INSERT INTO xhs_waiters VALUES(?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET instance=excluded.instance,
         ready=excluded.ready,alive=excluded.alive""",
        (wait.id,slot,task,wait.start,ready,now+delay+4))
    return delay


def metrics(db, clock):
    now = clock.timestamp()
    queued = db.execute("""SELECT instance,task,count(*) AS waiting,
        round(?-min(queued),1) AS oldest_seconds FROM xhs_waiters
        WHERE alive>? GROUP BY instance,task""",(now,now)).fetchall()
    since = (clock-dt.timedelta(seconds=policy.XHS_WINDOW)).isoformat()
    rows = db.execute("""SELECT coalesce(r.instance,'A') AS instance,c.tool,
        count(*) AS requests, sum(c.status='cache') AS cache_hits,
        sum(c.status='verification') AS verifications,
        sum(d.reason='local_budget') AS budget_denials,
        sum(d.reason IN ('queued','in_flight')) AS busy_denials,
        sum(c.status='partial') AS partial, sum(x.wait_ms>0) AS waited,
        max(x.wait_ms) AS max_wait_ms, sum(x.roots) AS comments,
        sum(c.status IN ('success','partial','unknown','error','timeout','verification',
                         'restricted','login','quota','running')) AS live_requests,
        round(avg((julianday(c.finished)-julianday(c.started))*86400),2) AS avg_seconds,
        sum(x.replies) AS replies, sum(x.reused) AS deeper_cache_hits,
        sum(EXISTS(SELECT 1 FROM findings f WHERE f.call_id=c.id)) AS credited_calls
        FROM calls c LEFT JOIN xhs_routes r ON c.id=r.call_id
        LEFT JOIN xhs_reads x ON c.id=x.call_id
        LEFT JOIN call_diagnostics d ON c.id=d.call_id
        WHERE c.provider='xhs' AND c.started>? GROUP BY 1,2""",(since,))
    return {"queue":[dict(r) for r in queued],
            "window":[{k:(v if v is not None else 0) for k,v in r.items()}
                      for r in map(dict,rows)]}
