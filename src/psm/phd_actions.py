"""Bounded local views and an explicit, lease-bound one-step web plan."""
import datetime as dt
import ipaddress
import re
from urllib.parse import urlsplit

from . import phd_quality as quality, phd_depth, search_budget
from .evidence_store import digest, encoded
from .retrieval_safe import clean_url


def require(condition,why):
    if not condition:
        raise ValueError(why)


def public_link(url):
    if not isinstance(url,str) or not 1<=len(url)<=2048:
        return False
    try:
        u=urlsplit(url)
        host=u.hostname or ""
        if (u.scheme not in ("https","http") or not host or "." not in host
                or u.username or u.password or u.port not in (None,443,80)
                or host.endswith((".local",".internal",".localhost")) or "\\" in url
                or clean_url(url)!=url or search_budget.community_url(url)):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return not re.fullmatch(r"[\d.]+",host)
    except ValueError:
        return False


def excerpt_page(cm,state,lease,request):
    """Cursor binds to the exact list of evidence versions, order and terms."""
    budget=request.get("bytes",6500)
    require(type(budget)==int and 1600<=budget<=24000,"invalid byte budget")
    targets=request["targets"]
    require(isinstance(targets,list) and 1<=len(targets)<=64,"invalid target count")
    hint=request.get("hint","")
    require(isinstance(hint,str) and len(hint)<=200,"invalid local hint")
    scope={r[0] for r in lease["batch"]}
    data=[]
    for entry in targets:
        p,key=entry["person"],entry["key"]
        require(p in scope,"outside batch")
        idx=cm.index(state["journal"],p)
        eid=cm.resolve(idx,key)
        data.append((p,eid,idx))
    signature=digest(encoded([state["run"],lease["slot"],hint,[(p,k) for p,k,_ in data]]))[:20]
    cursor=request.get("cursor")
    if cursor is not None:
        pieces=cursor.split(".")
        require(len(pieces)==3 and pieces[0]==signature,"stale excerpt cursor")
        i,page=map(int,pieces[1:])
        require(0<=i<len(data) and page>0,"invalid cursor")
    else:
        i,page=0,1
    result=dict(action="EXCERPTS",rows=[],cursor=None)
    while i<len(data):
        p,eid,idx=data[i]
        key=cm.short_keys(idx)[eid]
        view=cm.excerpt(idx,key,match=hint,page=page,size=1)
        row=dict(person=p,key=key,page=page,match=bool(view["excerpts"]))
        if row["match"]:
            entry=view["excerpts"][0]
            row.update(ref=entry["ref"],quote=entry["quote"])
            if "id" in entry:
                row.update(comment_id=entry["id"],parent_id=entry["parent"])
        here=f"{signature}.{i}.{page}"
        if view["next_page"]:
            page=view["next_page"]
        else:
            i+=1
            page=1
        result["rows"].append(row)
        result["cursor"]=f"{signature}.{i}.{page}" if i<len(data) else None
        if len(encoded(result).encode("utf8"))+2>budget:
            result["rows"].pop()
            require(result["rows"],"increase byte budget")
            result["cursor"]=here
            break
    require(len(encoded(result).encode("utf8"))+2<=budget,"increase byte budget")
    return result


def make_plan(state,lease,plan,selected):
    require(lease.get("quality_policy")==1,"web plans require upgraded lease")
    require(isinstance(selected,list) and 1<=len(selected)<=32,"select 1-32 reviewed URLs")
    tasks={t["person"]:t for t in plan["tasks"]}
    rows=[]
    seen=set()
    for rec in selected:
        p,op,url=rec["person"],rec["op"],rec["url"]
        require(op in ("open","extract") and public_link(url),"public fetch only")
        key=(p,phd_depth.public_key(url))
        require(key not in seen,"duplicate planned URL")
        seen.add(key)
        require(p in tasks and url in tasks[p].get("web_candidates",[]),"choose an offered URL")
        t=tasks[p]
        require(t["evidence"]["needs_web"] and not t["evidence"]["blocked_review"],"no actionable web gap")
        rows.append(dict(person=p,op=op,url=url))
    value=dict(run=state["run"],slot=lease["slot"],actions=rows)
    value.update(id=digest(encoded(value)),index=0)
    return value


def check_plan(data,state,lease,token):
    expected=digest(encoded({k:data[k] for k in ("run","slot","actions")}))
    require(data["run"]==state["run"] and data["slot"]==lease["slot"]
            and token==data["id"]==expected,"stale plan")
    require(0<=data["index"]<=len(data["actions"]),"bad plan position")
    require(not state.get("pending"),"request requires reconciliation")


def next_web(session,lease,data,token,save,wait=False):
    """One invocation can issue at most one explicit, not-yet-sent web operation."""
    state=session.state
    check_plan(data,state,lease,token)
    if session.wait_info():
        return dict(action="RESUME_WAIT",waiting=session.wait_info())
    if state.get("blocked") or lease.get("halt"):
        return dict(action="HOLD",reason="existing_stop")
    while data["index"]<len(data["actions"]):
        a=session.ready()
        require(a and a["slot"]==lease["slot"],"lease changed")
        if session.left(a)<1:
            return dict(action="FINISH_REQUIRED")
        row=data["actions"][data["index"]]
        p,op,url=row["person"],row["op"],row["url"]
        prior=[r for r in state["journal"] if r["slot"]==a["slot"] and r["op"] in ("open","extract")
               and r["person"]==p and phd_depth.public_key(r["value"])==phd_depth.public_key(url)]
        if prior and prior[-1]["status"] not in ("success","cache","partial"):
            return dict(action="RECONCILE",person=p,reason="prior_non_success")
        plan=session.plan(a)
        t=next((x for x in plan["tasks"] if x["person"]==p),None)
        if prior or not t or not t["evidence"]["needs_web"]:
            data["index"]+=1
            save(data)
            continue
        if t["evidence"]["blocked_review"] or url not in t.get("web_candidates",[]) or not public_link(url):
            return dict(action="REPLAN",person=p)
        gate=plan["calendar"]["sources"][op]
        if gate["status"]!="ready":
            if wait and gate["status"]=="wait":
                info=session.await_source(op)
                if info["action"]!="SOURCE_READY":
                    return info
                continue
            return dict(action="SOURCE_HELD",person=p,source=op,gate=gate)
        out=session.work(p,op,url,"",None)
        if out.get("status") in ("success","cache","partial"):
            data["index"]+=1
            save(data)
        return dict(action="PLAN_STEP",result=out,index=data["index"],total=len(data["actions"]))
    return dict(action="PLAN_COMPLETE",total=len(data["actions"]))


def saved_review(items, citations, *, detail=False, mode="review-flags"):
    """Report saved findings without putting saved people back on the work queue."""
    rows=[]
    accounted=0
    totals={"unlocated":0, "absence":0, "needs_context":0, "supplements":0, "flagged":0}
    for person,item in sorted(items.items()):
        entry=citations.get(person)
        require(entry and entry.get("item_hash")==digest(encoded(item)), "draft and references out of sync")
        qc=entry.get("quality")
        if qc is None:
            require("quality_hash" not in entry,"missing quality record")
            continue
        require(entry.get("quality_hash")==digest(encoded([item,entry["refs"],qc])),
                "claim evidence changed")
        accounted+=1
        unresolved=[]
        fragments={(f,digest(c)):c for f,c in quality._facts(item["review2"])}
        for claim in qc["claims"]:
            if claim["refs"]:
                continue
            field=claim["field"]
            phrase=fragments.get((field,claim["claim"]))
            # These are reading hints, never a new verdict or grounds to remove flags.
            absence=bool(phrase and re.search(r"未写|未列|未给|没有披露|未披露|暂不清楚",phrase))
            kind="absence" if absence else "needs_context"
            totals[kind]+=1
            missing=dict(field=field,kind=kind)
            if detail:
                missing.update(key=claim["claim"][:12],fragment=phrase[:88] if phrase else None)
            unresolved.append(missing)
        require(len(unresolved)==qc["unresolved"],"inconsistent claim count")
        totals["unlocated"]+=len(unresolved)
        totals["supplements"]+=len(qc["supplemental"])
        totals["flagged"]+=bool(qc["flags"] or unresolved)
        if mode=="review-flags" and not (qc["flags"] or unresolved):
            continue
        if mode=="review-duplicates" and not qc["pairs"]:
            continue
        rows.append(dict(person=person,flags=qc["flags"],unresolved=unresolved,
                         state=item["review2"]["state"],web_urls=qc["urls"],web_texts=qc["bodies"],
                         supplements=len(qc["supplemental"]),duplicates=len(qc["pairs"])))
    return dict(saved=len(items),with_quality=accounted,without_quality=len(items)-accounted,
                rows=rows,**totals)


def report(plan,mode):
    rows=[]
    for t in plan["tasks"]:
        e=t["evidence"]
        if mode=="review-duplicates" and not e.get("duplicates"):
            continue
        if mode=="review-flags" and not t["review_reasons"]:
            continue
        rows.append(dict(person=t["person"],flags=t["review_reasons"],web_urls=e["web_urls"],
                         web_texts=e["web_texts"],angles=e["angles"],missing=e["missing"],
                         duplicates=e["duplicates"],followup=e["correction"],needs_detail=e["needs_detail"],
                         keys=e["web_keys"],unread=e["unread_named_candidates"]))
    return dict(action=mode,slot=plan["slot"],rows=rows)
