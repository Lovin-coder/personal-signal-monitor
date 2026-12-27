"""Validate public transport fragments. Only the original gateway may issue a ticket."""
from contextlib import closing
import json
import re
import time
import unicodedata

from . import research_policy, research_scope, search_budget
from .evidence_store import EvidenceStore
from .retrieval_safe import clean_url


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


def stage(path,task,scope,req):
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
    with closing(store.connect(True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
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
        data="".join(r[0] for r in db.execute("SELECT body FROM periodic_parts WHERE id=? ORDER BY part",(cid,)))
        db.execute("DELETE FROM periodic_parts WHERE id=?",(cid,))
    payload=json.loads(data)
    rows=payload["items"]
    if not isinstance(rows,list) or len(rows)>80 or any(
            not clean_url(r.get("url")) or (task in ("state_owned_recruitment","high_match_job_scan")
                and search_budget.community_url(r["url"])) for r in rows):
        raise ValueError("invalid public result")
    ids=store.put(cid,rows,kind=kind,partial=bool(payload.get("partial")),ticket=True,
                  tool_bytes=payload.get("tool_bytes"))
    return {"stored":len(ids)}
