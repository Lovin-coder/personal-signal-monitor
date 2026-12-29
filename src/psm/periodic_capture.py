"""Validate public transport fragments. Only the original gateway may issue a ticket."""
from contextlib import closing
from pathlib import Path
import json
import re
import time
import unicodedata

from . import research_policy, research_scope, search_budget
from .evidence_store import EvidenceStore, encoded, clean
from .retrieval_safe import clean_url, candidate_url
from .receipt_counts import put_observed


def search_scope(run,req):
    """Conservative per-query object for the existing m.call path. Never expose the term."""
    from .retrieval import key_for
    key=key_for(req["provider"],req["tool"],req.get("params",{}))
    return dict(run=run,subject="search-"+key[:40])


def automatic(path,req):
    task=req["task"]
    if task not in research_policy.PERIODIC_TASKS:
        return None  # SC's private heartbeat binds its own planned slot.
    state_path=Path(path).parent/"periodic"/task/"state.json"
    if not state_path.is_file():
        return None
    state=json.loads(state_path.read_text("utf8"))
    current=state.get("current") or {}
    if (state.get("task")==task and state.get("mode") in ("trial","accepted")
            and current.get("phase")=="collect"):
        return search_scope(current["run"],req)
    return None


def public_args(params):
    """Additional rejection filter for the public portion of interview preparation."""
    def check(x):
        if isinstance(x,dict):
            return all(check(k) and check(v) for k,v in x.items())
        if isinstance(x,list):
            return all(map(check,x))
        if not isinstance(x,str):
            return True
        from urllib.parse import unquote
        value=unicodedata.normalize("NFKC",unquote(x))
        return not re.search(r"@|(?<!\d)1[3-9]\d{9}(?!\d)|(?:(?<!\w)[A-Z]:[\\/]|file:|收件箱|个人简历|验证码|"
                             r"私人邮件|考生号|准考证号|候选人编号|身份证号|登录口令|面试链接|"
                             r"(?:cookie|authorization|password|sessionid|api_key|token)\s*[=:])",value,re.I)
    return check(params)


def public_fragment(chunk,task,index):
    """Only allowlisted and cleaned strings enter the temporary fragment table."""
    from .retrieval_safe import _search_date
    data=json.loads(chunk)
    rows=[]
    for pos,x in enumerate(data["items"]):
        if not isinstance(x,dict):
            raise ValueError("bad search row")
        url=candidate_url(x.get("url"),task)
        rejected=bool((x.get("url") not in (None,"") and not url) or
                      re.search(r"/(?:people|profile|users?)/",url,re.I))
        ordinal=x.get("ordinal",pos if index==0 else None)
        if type(ordinal)!=int or not 0<=ordinal<10000:
            raise ValueError("bad result position")
        row=dict(ordinal=ordinal,url=url if not rejected else "",summary_truncated=bool(x.get("summary_truncated")),
                 rejected=rejected,position=x.get("position",ordinal))
        if type(row["position"])!=int or not 0<=row["position"]<1000000:raise ValueError("bad source position")
        for k in ("title","summary","body"):
            text="" if rejected else x.get(k,"")
            if not isinstance(text,str):
                raise ValueError("bad field")
            # Preserve spacing at a transport boundary. Re-normalize the joined version once.
            row[k]=(" " if text[:1].isspace() else "")+clean(text)+(" " if text[-1:].isspace() else "")
        for k in ("published_at","created_at","edited_at","date"):
            if k in x:
                row[k]=_search_date(x[k])
        rows.append(row)
    size=data.get("tool_bytes")
    return encoded(dict(items=rows,partial=bool(data.get("partial")),tool_bytes=size if type(size)==int else None))


def join_search(pieces):
    rows=[]
    partial=False
    size=None
    for raw in pieces:
        packet=json.loads(raw)
        partial |= packet["partial"]
        if packet["tool_bytes"] is not None:
            size=packet["tool_bytes"]
        for row in packet["items"]:
            n=row.pop("ordinal")
            if n==len(rows):
                rows.append(row)
            elif n==len(rows)-1 and n>=0:
                rows[n]["rejected"] |= row["rejected"]
                for field in ("title","summary","body"):
                    rows[n][field]+=row[field]
            else:
                raise ValueError("out of sequence")
    return dict(items=rows,partial=partial,tool_bytes=size)


def stage(path,task,scope,req,*,observe=None):
    """A partial transport never becomes a readable observation, even after a restart."""
    cid,index,total,chunk=req["id"],req["part"],req["total"],req["chunk"]
    if not (scope and type(index)==type(total)==int and 0<=index<total<=512 and
            type(chunk)==str and 0<len(chunk.encode())<=9000):
        raise ValueError("invalid capture fragment")
    store=EvidenceStore(path,task)
    with closing(store.connect()) as src:
        row=src.execute("SELECT provider,tool FROM calls WHERE task=? AND id=?",(task,cid)).fetchone()
        if not row or not research_scope.owns(src,scope,cid):
            raise ValueError("foreign capture")
        kind=research_policy.periodic_source(task,*row)
        if not kind:
            raise ValueError("ineligible source")
        search=research_policy.bound_search(task,*row)
        if search:
            chunk=public_fragment(chunk,task,index)
    with closing(store.connect(True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        key=db.execute("SELECT cache_key FROM calls WHERE id=? AND task=?",(cid,task)).fetchone()[0]
        if not db.execute("SELECT 1 FROM calls WHERE task=? AND id=? AND status='running' AND expires>?",
                          (task,cid,time.time())).fetchone():
            raise ValueError("unconfirmed capture")
        db.execute("""CREATE TABLE IF NOT EXISTS periodic_parts(
            id TEXT, part INTEGER, total INTEGER, body TEXT, PRIMARY KEY(id,part))""")
        db.execute("""DELETE FROM periodic_parts WHERE id IN
            (SELECT id FROM calls WHERE status!='running' OR expires<=?)""",(time.time(),))
        count,expected=db.execute("SELECT count(*),max(total) FROM periodic_parts WHERE id=?",(cid,)).fetchone()
        if count!=index or (count and expected!=total):
            raise ValueError("fragment order")
        db.execute("INSERT INTO periodic_parts VALUES(?,?,?,?)",(cid,index,total,chunk))
        if index+1<total:
            return {"next":index+1}
        pieces=[r[0] for r in db.execute("SELECT body FROM periodic_parts WHERE id=? ORDER BY part",(cid,))]
        db.execute("DELETE FROM periodic_parts WHERE id=?",(cid,))
    payload=join_search(pieces) if search else json.loads("".join(pieces))
    rows=payload["items"]
    if search:
        excluded=[n for n,r in enumerate(rows) if r["rejected"] or not (r["url"] or r["summary"] or r["body"])]
        kept=[r for i,r in enumerate(rows) if i not in excluded]
        partial=bool(payload["partial"] or excluded or any(not r["url"] for r in kept))
        stored=put_observed(store,scope,cid,kept,kind="search",partial=partial,ticket=True,
                         tool_bytes=payload["tool_bytes"],search_origin=tuple(row))
        result={"stored":len(stored)}
        if excluded:result["excluded_indices"]=excluded
        return result
    if (not isinstance(rows,list) or len(rows)>80 or
            any(not isinstance(r,dict) or not isinstance(r.get("url"),str) for r in rows)):
        raise ValueError("invalid public result")
    discovery=kind=="search" and task in research_policy.SEARCH_TASKS and tuple(row) in (
        ("web","search"),("firecrawl","firecrawl_search"))
    if discovery:
        for n,item in enumerate(rows):
            item.setdefault("position",n)
            item["url"]=candidate_url(item["url"],task)
    excluded=[i for i,item in enumerate(rows) if not clean_url(item["url"])]
    if excluded:
        if not discovery:
            raise ValueError("invalid public result")
        payload["items"]=rows=[item for i,item in enumerate(rows) if i not in excluded]
        payload["partial"]=True
    if task in ("sichuan_talent_introduction","state_owned_recruitment","high_match_job_scan") and any(
            search_budget.community_url(r["url"]) for r in rows):
        raise ValueError("invalid public result")
    from .bound_actions import prepare
    pixels=prepare(task,row[1],key,payload)
    ids=put_observed(store,scope,cid,rows,kind=kind,partial=bool(payload.get("partial")),ticket=True,pixels=pixels,parent=(payload.get("action") or {}).get("parent"),
                  tool_bytes=payload.get("tool_bytes"))
    if observe and not pixels and kind=="web" and len(rows)==1 and not payload.get("partial"):
        observe(rows[0])
    if excluded:
        return {"stored":len(ids),"excluded_indices":excluded}
    return {"stored":len(ids)}
