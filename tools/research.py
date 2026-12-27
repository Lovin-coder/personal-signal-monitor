"""Opt-in local research entry. Only WEB operations may invoke a registered provider."""
from pathlib import Path
from contextlib import closing
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent/"src"), str(HERE)]
from psm import research_lane as lane, research_policy, research_scope, retrieval
from psm.evidence_store import EvidenceStore, encoded


def handle(req, db, fetch=None, *, trial_store=None):
    task, op = req["task"], req["op"]
    trial=None
    if trial_store is not None:
        from psm.sc_capture import Trial
        trial=Trial(db,trial_store,req)
    local_db=trial.path if trial else db
    if task not in research_policy.TASKS or task == "phd_admissions":
        raise ValueError("use the registered task runner")
    if op in ("brief","page","excerpt","verify","read","context","image"):
        return lane.local(local_db,task,req)
    scope=research_scope.resolve(task,req.get("scope"),req.get("announcement_gap"))
    if op=="_public_part":
        from psm.periodic_capture import stage
        return stage(db,task,scope,req)
    if op in ("_capture","_project"):
        reason=research_policy.skip_reason(task,"xhs","search_feeds",{},req.get("announcement_gap"))
        if reason:
            raise ValueError("not admitted")
        if op=="_capture":
            with closing(EvidenceStore(db,task).connect()) as conn:
                if not research_scope.owns(conn,scope,req["id"]) or not conn.execute(
                        "SELECT 1 FROM calls WHERE id=? AND task=? AND provider='xhs'",
                        (req["id"],task)).fetchone():
                    raise ValueError("wrong capture ticket")
            return {"stored":len(lane.archive(db,task,req))}
        return lane.project(db,task,req["result"],req)
    if op not in lane.WEB:
        raise ValueError("unknown public operation")
    if fetch is None:
        # Import connectors only for an explicit public lookup in the registered venv.
        from search_mcp_call import available
        from search_mcp import live
        source="baidu" if op in ("open","find") else "tavily"
        if not available(source):
            return {"status":"tool_unavailable"}
        def fetch(provider,tool,params):
            return live(provider,tool,params,task,preserve=True)
    result=lane.public(db,task,op,req["value"],fetch,scope=req.get("scope"),
                       gap=req.get("announcement_gap"),trial=trial)
    return lane.project(local_db,task,result,req)


if __name__=="__main__":
    try:
        request=json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        print(encoded(handle(request,retrieval.DB)))
    except Exception as exc:
        # Never echo arguments, source responses or credentials.
        print(encoded({"action":"RECONCILE","error":type(exc).__name__}))
        sys.exit(1)
