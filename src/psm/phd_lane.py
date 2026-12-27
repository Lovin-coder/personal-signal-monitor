"""PhD ownership and account bindings over the common evidence pipeline."""
from contextlib import closing

from . import retrieval, research_lane, xhs_routes
from .evidence_store import EvidenceStore
from .research_lane import WEB, receipt

TASK = "phd_admissions"
ACCOUNT_MODES = ("primary", "a-only", "b-only", "alternate")


def archive(db, req):
    return research_lane.archive(db, TASK, req)


def gateway(db, req, *, account_mode="primary", preferred=None):
    op=req["op"]
    if op=="owner":
        return {"ok":True}
    if op=="capture":
        return {"stored":len(archive(db,req))}
    if op=="begin":
        if req.get("task")!=TASK or req.get("provider")!="xhs" or req.get("tool") not in (
                "search_feeds","get_feed_detail") or req.get("retry_of"):
            raise ValueError("unauthorized")
        # Preserve the actual registered transports. The shared gateway still
        # enforces the global/task/instance quotas and source affinity.
        available=req.get("xhs_instances",["B"])
        if not isinstance(available,list) or any(x not in ("A","B") for x in available):
            raise ValueError("invalid PhD transport selection")
        available=list(dict.fromkeys(available))
        if account_mode not in ACCOUNT_MODES:
            raise ValueError("invalid PhD account mode")
        selected = None
        if account_mode in ("a-only", "b-only"):
            selected = account_mode[0].upper()
        elif account_mode=="alternate":
            if preferred not in ("A","B"):
                raise ValueError("missing PhD account assignment")
            # The gateway still checks the note's originating search. A handle
            # on the opposite side cannot authorize a live detail call here.
            selected = preferred
        if selected:
            if selected not in available:
                return {"status":"blocked","reason":"unavailable","instance":selected}
            available=[selected]
        req=dict(req,xhs_instances=available,wait=False,xhs_account_isolation=bool(selected))
        req.pop("_phd_route",None)
        if account_mode=="alternate":
            req["_phd_route"]=xhs_routes.PHD_ALTERNATE
    elif op in ("end","xhs_chunk"):
        with closing(EvidenceStore(db,TASK).connect()) as conn:
            row=conn.execute("SELECT task,provider FROM calls WHERE id=?",(req["id"],)).fetchone()
            if not row or tuple(row)!=(TASK,"xhs"):
                raise ValueError("wrong ticket")
    elif op not in ("policy","xhs_note_source"):
        raise ValueError("unsupported gate")
    return retrieval.dispatch(req,db)


def public(db, op, value, fetch):
    return research_lane.public(db, TASK, op, value, fetch)


def view(db, result, hint=""):
    return research_lane.view(db, TASK, result, hint)
