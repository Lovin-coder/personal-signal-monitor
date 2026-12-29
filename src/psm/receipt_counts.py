"""Small bounded, receipt-local facts. Never copy queries, URLs, payloads or comments."""
TOOLS = frozenset({"search","firecrawl_search","baidu_web_search","tavily_search",
                   "zhihu_search","global_search","bailian_web_search","search_feeds","user_profile"})
SCHEMA = """CREATE TABLE IF NOT EXISTS receipt_counts(
    call_id TEXT PRIMARY KEY REFERENCES calls(id), received INTEGER, accepted INTEGER,
    stage TEXT NOT NULL, reason TEXT NOT NULL)"""


def record(db,row,request,status,local):
    # Only entered inside the transaction that actually closes the original call.
    counts=request.get("candidates")
    if local:
        received=accepted=None
        stage,reason="capture","archive_error"
    elif counts is not None and row["tool"] in TOOLS and status in ("success","partial"):
        received,accepted=counts["received"],counts["accepted"]
        if (set(counts)!={"received","accepted"} or type(received)!=int or type(accepted)!=int or
                not 0<=accepted<=received<=1000000 or
                (received!=accepted and status!="partial")):
            raise ValueError("invalid candidate totals")
        stage,reason=("none","none") if received==accepted else ("parse","filtered" if accepted else "all_filtered")
    elif request.get("parse_gap") is True and status=="partial":
        received=accepted=None
        stage,reason="parse","invalid_response"
    else:
        return
    db.execute(SCHEMA)
    db.execute("INSERT INTO receipt_counts VALUES(?,?,?,?,?)",(row["id"],received,accepted,stage,reason))


# An object identity never crosses JSON. Used by the in-process Python
# connector after fetch returned and by the checked SC mirror only.
LOCAL_WRITE = object()


def put_observed(store,scope,cid,*args,**kwargs):
    """Only a failed local write of an assembled, authorized result leaves a witness."""
    from contextlib import closing
    from . import research_scope
    try:
        return store.put(cid,*args,**kwargs)
    except Exception:
        if scope:
            with closing(store.connect(True)) as db,db:
                db.execute("BEGIN IMMEDIATE")
                if research_scope.owns(db,scope,cid):
                    db.execute("""CREATE TABLE IF NOT EXISTS capture_fault(
                        id TEXT PRIMARY KEY, task TEXT, provider TEXT, tool TEXT, cache_key TEXT)""")
                    db.execute("""INSERT OR IGNORE INTO capture_fault
                        SELECT id,task,provider,tool,cache_key FROM calls
                        WHERE id=? AND task=? AND status='running'""",(cid,store.scope))
        raise


def witnessed(db,row):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='capture_fault'").fetchone():
        return False
    return bool(db.execute("""SELECT 1 FROM capture_fault WHERE id=? AND task=? AND
        provider=? AND tool=? AND cache_key=?""",tuple(row[k] for k in
        ("id","task","provider","tool","cache_key"))).fetchone())


def proven(db,row,req):
    from . import research_scope,research_policy
    if row["task"] not in research_policy.SEARCH_TASKS or req.get("error_code") or req.get("status")!="unknown":
        return False
    if req.get("_write_witness") is LOCAL_WRITE:return True
    if req.get("capture_failure")!="archive_error" or not witnessed(db,row):return False
    try:scope=research_scope.resolve(row["task"],req.get("capture_scope"))
    except (ValueError,KeyError,TypeError):return False
    return bool(scope and research_scope.owns(db,scope,row["id"]))
