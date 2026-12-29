"""Shared, opt-in capture through existing retrieval tickets. No scheduler of its own."""
from contextlib import closing
import re

from . import retrieval, research_policy, research_scope
from .context_manager import ContextManager, search_candidate
from .evidence_store import EvidenceStore, clean, encoded
from .retrieval_safe import clean_url

WEB = research_policy.EVIDENCE_WEB


def archive(db, task, req):
    if task not in research_policy.TASKS:
        raise ValueError("unregistered task")
    store=EvidenceStore(db,task)
    from .receipt_counts import put_observed
    scope=research_scope.resolve(task,req.get("scope"),req.get("announcement_gap"))
    return put_observed(store,scope,req["id"],req["items"],req.get("comments",[]),kind=req["kind"],
                     partial=req.get("partial",False),tool_bytes=req.get("tool_bytes"),ticket=True,source_note=req.get("source_note"))


def public(db, task, op, value, fetch, *, scope=None, gap=None, trial=None):
    provider,tool=WEB[op]
    params={"query":value} if op in ("find","tavily") else (
        {"urls":[value]} if op=="extract" else {"url":value})
    if op in ("open","extract") and (not clean_url(value) or clean_url(value)!=value):
        raise ValueError("invalid public URL")
    if op in ("find","tavily") and (not isinstance(value,str) or not value or clean(value)!=value):
        raise ValueError("public search terms only")
    ticket=retrieval.dispatch(dict(op="begin",task=task,provider=provider,tool=tool,params=params,
                                   research_scope=scope,announcement_gap=gap),db)
    if ticket["status"]!="running":
        if trial and ticket.get("id") and ticket["status"] in ("cache","stale","recorded"):
            trial.sync(ticket["id"])
        return ticket
    cid=ticket["id"]
    end=dict(op="end",id=cid,status="unknown")
    try:
        claim=retrieval.dispatch(dict(op="search_claim",id=cid,provider=provider,tool=tool,params=params),db)
        if claim["task"]!=task:
            raise ValueError("invalid claim")
        if trial:
            trial.sync(cid,claimed=True)
        original=fetch(provider,tool,params)
        data=retrieval.scoped_payload(task,original)
        if op in ("find","tavily"):
            from .retrieval_safe import filter_candidates
            data,_=filter_candidates(task,provider,tool,data)
            end["candidates"]=dict(received=original.get("candidates",{}).get("received",len(original["items"])),
                                   accepted=len(data["items"]))
        if type(data.get("creditsUsed")) is int:
            end.update(unit="credits",units=data["creditsUsed"])
        from .receipt_counts import LOCAL_WRITE
        end["_write_witness"]=LOCAL_WRITE
        archive(trial.path if trial else db,task,dict(id=cid,items=data["items"],kind="web" if op in ("open","extract") else "search",
                        partial=data.get("partial",False),tool_bytes=data.get("tool_bytes",len(encoded(data).encode()))))
        end.pop("_write_witness")
        end.update(status="partial" if data.get("partial") else "success",payload=data)
    except Exception as exc:
        if getattr(exc,"kind",None) in retrieval.FAIL:
            end.update(status=exc.kind,error_code=getattr(exc,"code",None))
        else:
            retrieval.dispatch(end,db)
            if trial:
                trial.sync(cid)
            raise RuntimeError("unconfirmed public read") from None
    settled=retrieval.dispatch(end,db)
    if trial:
        trial.sync(cid)
    return settled


def receipt(result):
    keep=("id","status","origin","reason","retry_at","seconds","cacheRef","coverage","instance")
    return {**{k:result[k] for k in keep if result.get(k) is not None},
            "legacy_bytes":result.get("legacy_bytes",len(encoded(result).encode()))}


def view(db, task, result, hint=""):
    out=receipt(result)
    if out.get("status") not in ("success","partial","cache","stale"):
        return out
    origin=out.get("origin") or out["id"]
    store=EvidenceStore(db,task)
    out["evidence"]=ContextManager(store).project_result(
        origin, hint=hint, cache_hit=bool(out.get("origin")), policy=search_candidate)
    if not out["evidence"]:
        out["gap"]="no_saved_text"
    store.usage(out["id"],"project",legacy_bytes=out["legacy_bytes"],view_bytes=len(encoded(out).encode()),
                cache_hit=int(bool(out.get("origin"))))
    return out


def _binding(store, call_id, gap, scope):
    """Resolve authorization and origin from the ledger, never from a supplied cache key."""
    if not isinstance(call_id, str) or not re.fullmatch("[0-9a-f]{32}", call_id):
        raise ValueError("invalid receipt")
    with closing(store.connect()) as conn:
        conn.execute("BEGIN")
        if not research_scope.owns(conn,scope,call_id):
            raise ValueError("foreign research receipt")
        row = conn.execute("""SELECT c.status, c.provider, c.tool, s.id AS source_id,
                    s.status AS source_status, s.finished
            FROM calls c LEFT JOIN calls s ON s.id=coalesce(c.origin,c.id)
              AND s.task=c.task AND s.tool=c.tool AND s.provider=c.provider
              AND s.status IN ('partial','success')
              AND (s.cache_key=c.cache_key OR
                   (c.status='cache' AND c.tool='get_feed_detail' AND c.note=s.note
                    AND EXISTS(SELECT 1 FROM xhs_reads hit JOIN xhs_reads src
                               ON src.call_id=s.id AND src.family=hit.family
                               WHERE hit.call_id=c.id AND hit.reused=1)))
            WHERE c.id=? AND c.task=?""", (call_id,store.scope)).fetchone()
        if row and row["source_id"] and not research_scope.owns(conn,scope,row["source_id"],cache_source=True):
            row=dict(row,source_id=None,source_status=None,finished=None)
    if not row or row["status"] not in ("success","partial","cache","stale"):
        raise ValueError("unconfirmed or foreign receipt")
    if not research_policy.allowed(store.scope,row["provider"],row["tool"]):
        raise ValueError("provider disabled")
    access = research_policy.TASKS[store.scope].access
    if row["provider"] == "xhs" and access.xhs_gaps and gap not in access.xhs_gaps:
        raise ValueError("announcement gap required")
    return row


def brief(db, task, req):
    """Resume from the caller's ordered receipt set, never a task-wide 'most recent' guess."""
    ids = req["ids"]
    if (not isinstance(ids,list) or not 1 <= len(ids) <= 100 or
            not all(isinstance(v,str) and re.fullmatch("[0-9a-f]{32}",v) for v in ids)):
        raise ValueError("provide explicit receipt ids")
    ids = list(dict.fromkeys(ids))
    page = req.get("page",1)
    if type(page) is not int or page < 1 or (page-1)*6 >= len(ids):
        raise ValueError("outside receipt page")
    placeholders = ",".join("?" for _ in ids)
    scope=research_scope.resolve(task,req.get("scope"),req.get("announcement_gap"))
    with closing(EvidenceStore(db,task).connect()) as conn:
        conn.execute("BEGIN")
        if any(not research_scope.owns(conn,scope,cid) for cid in ids):
            raise ValueError("foreign research receipt")
        rows = {r["id"]:r for r in conn.execute(f"""SELECT id,tool,provider,status,finished
            FROM calls WHERE task=? AND id IN ({placeholders})""", (task,*ids))}
    if len(rows)!=len(ids):
        raise ValueError("unrelated or missing receipt")
    for row in rows.values():
        access=research_policy.TASKS[task].access
        if not access.permits(row["provider"],row["tool"]) or (row["provider"]=="xhs"
                and access.xhs_gaps and req.get("announcement_gap") not in access.xhs_gaps):
            raise ValueError("not admitted")
    unresolved=[cid for cid in ids if rows[cid]["status"] in ("running","unknown")]
    selected=ids[::-1][(page-1)*6:page*6]
    return dict(receipts=[dict(rows[cid]) for cid in selected], total=len(ids), page=page,
                next_page=page+1 if 6*page<len(ids) else None, unresolved=unresolved,
                step="RECONCILE" if unresolved else "REVIEW_RECEIPTS")


def local(db, task, req):
    """Receipt-bound read API. No dispatch, network, quota, cursor or model calls."""
    if req["op"]=="brief":
        return brief(db, task, req)
    store = EvidenceStore(db,task)
    scope=research_scope.resolve(task,req.get("scope"),req.get("announcement_gap"))
    if req["op"]=="context":
        return research_scope.context(store,scope,req.get("page",1))
    cm = ContextManager(store)
    call_id, op = req["id"], req["op"]
    row = _binding(store,call_id,req.get("announcement_gap"),scope)
    origin = row["source_id"]
    out = dict(id=call_id, status=row["status"], source_status=row["source_status"],
               tool=row["tool"], observed_at=row["finished"], history_only=row["status"]=="stale")
    if not origin:
        return dict(out,gap="no_saved_text")
    page = req.get("page",1)
    if type(page) is not int or page<1:
        raise ValueError("invalid page")
    if op=="page":
        panel=cm.call_page(origin, name=req.get("name",""), hint=req.get("hint",""), page=page)
        if scope and scope.mode=="periodic" and not panel.get("gap"):
            panel["comparison"]=research_scope.comparison(store,scope,call_id,row["status"],row["tool"])
        if panel.get("total")==0:
            panel["gap"]=("empty_search" if row["source_status"]=="success"
                          and row["tool"] in ("search_feeds","tavily_search","baidu_web_search","search","user_profile","firecrawl_search",
                                              "bailian_web_search","zhihu_search","global_search")
                          else "incomplete_result")
        if row["tool"] in ("find","click","screenshot","user_profile"):
            lineage=store.parent(origin)
            if lineage:panel["parent"]=lineage
        return {**out, **panel}
    index={r["evidence_id"]:r for r in store.refs(origin)}
    if op=="image":
        if row["tool"]!="screenshot" or out["history_only"] or row["source_status"]!="success":
            raise ValueError("no confirmed visual")
        return dict(out,**cm.image(index,req["key"],page))
    if row["tool"]=="screenshot" and op in ("verify","excerpt"):
        raise ValueError("visual evidence has no verified text")
    if op=="verify":
        citation=cm.expand_ref(index,req["ref"])
        if citation["evidence_id"] not in index or out["history_only"]:
            raise ValueError("unrelated or stale citation")
        proof=cm.verify(citation)
        if "quote" in req and req["quote"]!=proof["quote"]:
            raise ValueError("citation mismatch")
        return dict(out,proof=proof)
    if op=="excerpt":
        return {**out,**cm.excerpt(index,req["key"],match=req.get("hint",""),page=page)}
    if op=="read":
        eid=cm.resolve(index,req["key"])
        return dict(out,document=cm.read(eid,full=True))
    raise ValueError("unsupported operation")


def project(db, task, result, options):
    """Preserve scheduling and review receipts. Measure the actual first page."""
    out=receipt(result)
    for name in ("delta","post","route","preferred","retry_at","error_code","paused",
                 "limited_by","manual","wait_ms","privateCache","previous","needs_review",
                 "reused_depth","needs_relocation","relocation","relocated_by"):
        if name in result:
            out[name]=result[name]
    if result.get("status") not in ("success","partial","cache","stale"):
        return out
    out.update(local(db,task,dict(op="page",id=out["id"],scope=options.get("scope"),name=options.get("name",""),
                                  hint=options.get("hint",""),announcement_gap=options.get("announcement_gap"))))
    if out.get("gap")=="no_saved_text" and options.get("scope"):
        out.pop("origin",None)
    EvidenceStore(db,task).usage(out["id"],"project",legacy_bytes=out["legacy_bytes"],
        view_bytes=len(encoded(out).encode()),cache_hit=int(bool(result.get("origin"))))
    return out
