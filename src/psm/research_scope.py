"""Optional receipt ownership. No provider requests, independent scheduler or business writes."""
from contextlib import closing
from dataclasses import dataclass
import re

from . import research_policy as policy
from .evidence_store import digest, encoded


@dataclass(frozen=True)
class Scope:
    mode: str
    subject: str
    run: str


def resolve(task, scope, gap=None):
    if scope is None:
        return None
    if task not in policy.TASKS or task=="phd_admissions":
        raise ValueError("use the task runner")
    if (type(scope) is not dict or set(scope)!={"run","subject"} or not all(
            isinstance(v,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}",v)
            for v in scope.values())):
        raise ValueError("opaque run and subject required")
    mode=policy.execution_mode(task)
    gaps=policy.TASKS[task].access.xhs_gaps
    if gap and gap not in gaps:
        raise ValueError("invalid gap")
    subject=digest(encoded([task,scope["subject"],gap or ""]))
    return Scope(mode,subject,digest(encoded([subject,scope["run"]])))


def exists(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_receipts'").fetchone())


def owns(db, scope, cid, *, cache_source=False):
    row=None
    if exists(db):
        row=db.execute("SELECT subject_key,run_key FROM research_receipts WHERE call_id=?", (cid,)).fetchone()
    if scope is None:
        return row is None
    return bool(row and row[0]==scope.subject and
                (row[1]==scope.run or (cache_source and scope.mode=="periodic")))


def previous_attempt(db, scope, req, key):
    """Called inside the gateway's write transaction. Never fabricate a fresh success."""
    if req.get("retry_of"):
        if not owns(db,scope,req["retry_of"]):
            raise ValueError("unrelated handoff")
        # Only the existing router may authorize a timeout handoff.
        return None
    if not exists(db):
        return None
    row=db.execute("""SELECT c.id,c.status,r.run_key FROM research_receipts r
        JOIN calls c ON c.id=r.call_id WHERE r.subject_key=? AND c.task=? AND c.cache_key=?
        AND (r.run_key=? OR c.status IN ('running','unknown'))
        AND c.status IN ('running','unknown','success','partial','cache')
        ORDER BY c.status IN ('running','unknown') DESC,c.rowid DESC LIMIT 1""",
        (scope.subject,req["task"],key,scope.run)).fetchone()
    if not row:
        return None
    if row["status"] in ("running","unknown"):
        result=dict(status="blocked",reason="unresolved_request")
        if row["run_key"]==scope.run:
            result["id"]=row["id"]
        return result
    return dict(status="recorded",id=row["id"],reason="same_run",next="page")


def attach(db, scope, cid):
    # execute, not executescript: the call, its scope and reservation commit together.
    db.execute("""CREATE TABLE IF NOT EXISTS research_receipts(
        call_id TEXT PRIMARY KEY REFERENCES calls(id), subject_key TEXT NOT NULL,run_key TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS research_by_subject ON research_receipts(subject_key,run_key)")
    db.execute("INSERT INTO research_receipts VALUES(?,?,?)",(cid,scope.subject,scope.run))


def context(store, scope, page):
    """Reconstruct a bounded, read-only work list without exposing search terms or prior subjects."""
    if scope is None or type(page) is not int or page<1:
        raise ValueError("scope and positive page required")
    result=dict(mode=scope.mode,step="NO_RECEIPTS",total=0,page=page,next_page=None,
                unresolved=[],receipts=[])
    if not store.path.exists():
        return result
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        if not exists(db):
            return result
        rows=db.execute("""SELECT c.id,c.provider,c.tool,c.status,c.finished,d.reason
            FROM research_receipts r JOIN calls c ON c.id=r.call_id
            LEFT JOIN call_diagnostics d ON d.call_id=c.id
            WHERE r.subject_key=? AND r.run_key=? AND c.task=? ORDER BY c.rowid DESC""",
            (scope.subject,scope.run,store.scope)).fetchall()
    if any(not policy.allowed(store.scope,r["provider"],r["tool"]) for r in rows):
        raise ValueError("no longer admitted")
    offset=(page-1)*6
    if offset and offset>=len(rows):
        raise ValueError("outside receipt page")
    if rows:
        unresolved=[r["id"] for r in rows if r["status"] in ("running","unknown")]
        result.update(step="RECONCILE" if unresolved else "REVIEW_RECEIPTS",total=len(rows),
                      next_page=page+1 if offset+6<len(rows) else None,unresolved=unresolved,
                      receipts=[dict(row) for row in rows[offset:offset+6]])
    return result


def comparison(store, scope, cid, state, tool):
    """Compare snapshots, not conclusions. Never use a later observation or a different read depth."""
    if state in ("cache","stale"):
        return {"state":state}
    if tool in ("find","screenshot"):return {"state":"incomplete" if state!="success" else "visual_only" if tool=="screenshot" else "fragment"}
    if tool in ("user_profile","search_feeds","baidu_web_search","tavily_search","search","firecrawl_search",
                "bailian_web_search","zhihu_search","global_search"):
        return {"state":"discovery" if state=="success" else "incomplete"}
    if state!="success":
        return {"state":"incomplete"}
    docs=store.observation(cid)
    if not docs or len(docs)!=1:
        return {"state":"incomplete"}
    doc=docs[0][1]
    def usable(d):
        return not d["coverage"]["partial"] and bool(d["text"] or d["comments"])
    if not usable(doc):
        return {"state":"incomplete"}
    with closing(store.connect()) as db:
        earlier=db.execute("""SELECT c.id FROM calls current JOIN calls c
            ON c.task=current.task AND c.tool=current.tool AND c.cache_key=current.cache_key
            JOIN research_receipts r ON r.call_id=c.id
            WHERE current.id=? AND c.rowid<current.rowid AND c.finished<=current.started
              AND r.subject_key=? AND r.run_key<>? AND c.status='success'
            ORDER BY c.finished DESC,c.rowid DESC""",(cid,scope.subject,scope.run)).fetchall()
    for (old_id,) in earlier:
        old=store.observation(old_id)
        if not old:
            return {"state":"missing_baseline"}
        if len(old)!=1 or not usable(old[0][1]):
            continue
        prior=old[0][1]
        if prior["source"]!=doc["source"]:
            return {"state":"different_source"}
        fields=[key for key in ("title","text","comments","author","date","coverage") if doc[key]!=prior[key]]
        return dict(state="changed" if fields else "unchanged",fields=fields,previous=old_id,
                    previous_version=prior["version"],version=doc["version"])
    return {"state":"first"}
