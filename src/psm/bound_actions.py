"""Read-only periodic follow-ups. A parent is a scoped receipt, never a free-form browser reference."""
from hashlib import sha256
from urllib.parse import urlsplit
import base64
import io
import re
from . import research_scope, search_budget
from .retrieval_safe import clean_url

WEB={"find","click","screenshot"}
SC="sichuan_talent_introduction"

def require(ok):
    if not ok:
        raise ValueError("invalid bound public operation")

def allowed_url(url,official):
    return (isinstance(url,str) and bool(url) and clean_url(url)==url and
            not (official and search_budget.community_url(url)))

def links(rows,official):
    """Keep only unambiguous numeric IDs with explicit, public destinations."""
    out={}
    for x in rows if isinstance(rows,list) else []:
        if not isinstance(x,dict):continue
        n=x.get("id")
        if type(n)!=int or not 0<=n<=999999:continue
        u=x.get("url")
        if not allowed_url(u,official) or (n in out and out[n]!=u):u=None
        out[n]=u
    return [dict(id=i,url=u) for i,u in out.items() if u][:80]

def parent(db,task,scope,tool,p,*,mirror=False):
    from .evidence_store import EvidenceStore,clean
    from . import research_policy as policy
    official=not policy.allowed(task,"xhs","search_feeds")
    cid=p.get("parent")
    fields={"find":{"pattern"},"click":{"target","link"},"screenshot":{"page","public"}}
    require(scope and isinstance(cid,str) and re.fullmatch("[a-f0-9]{32}",cid)
            and set(p)==({"url","parent"}|fields[tool]) and allowed_url(p["url"],official))
    if tool=="find":
        require(isinstance(p["pattern"],str) and 0<len(p["pattern"])<=120 and clean(p["pattern"])==p["pattern"])
    elif tool=="click":
        require(type(p["link"])==int and allowed_url(p["target"],official))
    else:
        require(type(p["page"])==int and 0<=p["page"]<10000 and p["public"] is True
                and urlsplit(p["url"]).path.lower().endswith(".pdf"))
    require(research_scope.owns(db,scope,cid))
    row=db.execute("""SELECT tool,status FROM calls WHERE id=? AND task=? AND provider='web'""",(cid,task)).fetchone()
    require(row and row[0] in ("open","click") and row[1] in ("success","partial"))
    # SC checks the document in its separate evidence database before admission.
    if task==SC and not mirror:return
    docs=db.execute("""SELECT v.* FROM ev_calls e JOIN ev_versions v ON e.scope=v.scope AND e.eid=v.eid
        WHERE e.scope=? AND e.call_id=?""",(task,cid)).fetchall()
    require(len(docs)==1)
    doc=EvidenceStore._decode(docs[0])
    require(doc["url"]==p["url"])
    if tool=="click":
        require(dict(id=p["link"],url=p["target"]) in doc.get("links",[]))

def authorize(db,req,scope):
    from . import research_policy as policy
    provider,tool,task,p=req["provider"],req["tool"],req["task"],req.get("params",{})
    if provider=="web" and tool in ("open","search") and task in policy.SEARCH_TASKS:
        require(not WEB.intersection(p))
    if provider=="web" and tool in WEB:
        require(task in policy.SEARCH_TASKS and scope)
        parent(db,task,scope,tool,p)
        if tool=="screenshot":
            from PIL import Image  # Check the local decoder before admission.
    if provider=="firecrawl" and "document" in p:
        require(scope and task in policy.SEARCH_TASKS and tool=="firecrawl_scrape" and p["document"] is True
                and set(p)=={"url","document","pages"} and type(p["pages"])==int
                and 1<=p["pages"]<=policy.TASKS[task].budget.firecrawl_pages
                and allowed_url(p["url"],not policy.allowed(task,"xhs","search_feeds")))
    if scope and provider=="xhs" and tool=="user_profile":
        require(task in policy.PERIODIC_TASKS and set(p)=={"user_id","tab"} and p["tab"]=="note"
                and isinstance(p["user_id"],str) and re.fullmatch("[a-fA-F0-9]{24}",p["user_id"])
                and req.get("search_id") and research_scope.owns(db,scope,req["search_id"]))

def reserve_page(db,req,cid):
    """Apply the existing per-run Firecrawl limit across all subjects, including failures."""
    from . import research_policy as policy
    task=req["task"]
    if (task not in policy.SEARCH_TASKS or req["provider"]!="firecrawl" or not req.get("research_scope")
            or req["tool"] not in ("firecrawl_search","firecrawl_scrape")):return True
    tool=req["tool"]
    budget=policy.TASKS[task].budget
    maximum=budget.firecrawl_pages if tool=="firecrawl_scrape" else budget.firecrawl_searches
    run=sha256(req["research_scope"]["run"].encode()).hexdigest()
    args=req.get("params",{})
    pages=args["pages"] if args.get("document") else (args.get("pdfOptions") or {}).get("maxPages",1)
    require(type(pages)==int and pages>=1)
    db.execute("""CREATE TABLE IF NOT EXISTS periodic_firecrawl(
        id TEXT PRIMARY KEY, task TEXT, run TEXT, tool TEXT, pages INTEGER)""")
    used=db.execute("SELECT coalesce(sum(pages),0) FROM periodic_firecrawl WHERE task=? AND run=? AND tool=?",
                    (task,run,tool)).fetchone()[0]
    if used+pages>maximum:return False
    db.execute("INSERT INTO periodic_firecrawl VALUES(?,?,?,?,?)",(cid,task,run,tool,pages))
    return True

def page_pixels(data):
    # Decode only a bounded, single public page. Do not retain EXIF, annotations or ancillary chunks.
    from PIL import Image
    require(type(data)==str and 0<len(data)<=3000000)
    raw=base64.b64decode(data,validate=True)
    with Image.open(io.BytesIO(raw),formats=["PNG","JPEG","WEBP"]) as image:
        require(image.width*image.height<=12000000 and getattr(image,"n_frames",1)==1)
        out=io.BytesIO()
        rgb=image.convert("RGB")
        rgb.info.clear()
        rgb.save(out,format="PNG")
        pixels=out.getvalue()
        require(len(pixels)<=12000000)
        return pixels,dict(width=image.width,height=image.height,sha256=sha256(pixels).hexdigest(),mime="image/png")

def prepare(task,tool,key,payload):
    from . import research_policy as policy,retrieval
    rows=payload["items"]
    for row in rows:
        row.pop("_view",None)
        row.pop("_links",None)
        if tool in ("open","click"):
            row["_links"]=links(row.get("links"),not policy.allowed(task,"xhs","search_feeds"))
    p=payload.get("action")
    if tool not in WEB and not p:return None
    provider="web" if tool in WEB else "firecrawl"
    require(isinstance(p,dict) and (tool in WEB or (tool=="firecrawl_scrape" and p.get("document")))
            and key==retrieval.key_for(provider,tool,p))
    if not rows and payload.get("partial"):return None
    require(len(rows)==1 and rows[0]["url"]==p.get("target",p["url"]))
    row=rows[0]
    meta=row["_view"]=dict(operation=tool if tool in WEB else "document")
    if tool=="screenshot":
        pixels,info=page_pixels(payload.get("pixels"))
        meta.update(info,page=p["page"],visual_only=True)
        row.update(summary="",title="PDF · "+str(p["page"]+1))
        return pixels
    if tool=="find":
        payload["partial"]=True
        meta["fragment"]=True
    if tool=="click":meta["link"]=p["link"]
    if tool=="firecrawl_scrape":
        meta["page_limit"]=p["pages"]
        total=payload.get("total_pages")
        if type(total)==int and total>0:meta["total_pages"]=total
        if urlsplit(p["url"]).path.lower().endswith(".pdf") and (
                not meta.get("total_pages") or total>p["pages"]):
            payload["partial"]=True
    return None
