"""Local coverage of one admitted public window. No scans, dispatches or state writes."""
from .evidence_store import EvidenceStore, digest, encoded
from . import receipt_counts, research_policy

COMMUNITY_TASKS={"bank_and_cmb_internship","winter_internship"}
PREP="interview_inbox"
BODIES={"baidu_web_fetch","tavily_extract","open","click","firecrawl_scrape"}
IGNORED={"check_login_status","firecrawl_credit_usage","tavily_usage","zhihu_connection_status",
         "baidu_connection_status","bailian_websearch_connection_status"}


def _tables(db):
    if db is None:return set()
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _receipt(db,cid,task):
    return db.execute("""SELECT c.id,c.status,c.tool,c.provider,c.cache_key,c.note,p.subject_key,p.run_key
        FROM calls c JOIN research_receipts p ON c.id=p.call_id WHERE c.task=? AND c.id=?""",
        (task,cid)).fetchone()


def _docs(store,task,cid):
    """Only inspect the exact version of this observation. Never use a later version."""
    count=store.execute("""SELECT json_extract(metrics,'$.item_count') FROM ev_usage
        WHERE scope=? AND call_id=? AND kind='capture'""",(task,cid)).fetchall()
    if len(count)!=1:return None
    items=[]
    for row in store.execute("""SELECT e.ordinal,v.* FROM ev_calls e JOIN ev_versions v
        ON e.scope=v.scope AND e.eid=v.eid WHERE e.scope=? AND e.call_id=? ORDER BY e.ordinal""",(task,cid)):
        if row["ordinal"]!=len(items):return None
        try:
            doc=EvidenceStore._decode(row)
            items.append((row["eid"],doc["coverage"]))
        except (TypeError,ValueError,KeyError):
            return None
    return items if len(items)==count[0][0] else None


def summarize(db,store,task,after,run):
    """Task-local evidence only. A cache hit must own a usable original for this subject."""
    tables=_tables(db)
    material={"research_receipts","ev_usage","ev_calls","ev_versions"}<=_tables(store)
    seen=set()
    web=set()
    detail=set()
    fresh=set()
    gaps=set()
    received=accepted=searches=empty=business=partial=usable_partial=cached=0
    known=True
    eligible_empty=False
    for c in db.execute("""SELECT id,tool,provider,status,origin FROM calls
                         WHERE task=? AND rowid>? ORDER BY rowid""",(task,after)):
        tool,status=c["tool"],c["status"]
        if status in ("unknown","running"):
            gaps.add("unsettled")
            continue
        if status in ("login","verification","restricted","quota"):
            gaps.add("source_restricted")
            continue
        if tool in IGNORED:continue
        business+=1
        if status not in ("success","partial","cache"):
            gaps.add("stale" if status=="stale" else "source_unavailable")
            continue
        hit=status=="cache"
        search=tool in receipt_counts.TOOLS
        if search and not hit:searches+=1
        if status=="partial":partial+=1
        bound=_receipt(db,c["id"],task) if "research_receipts" in tables else None
        if (not bound or (run and bound["run_key"]!=digest(encoded([bound["subject_key"],run])))
                or not research_policy.allowed(task,c["provider"],tool)):
            gaps.add("unbound")
            if search and not hit:known=False
            continue
        src=_receipt(db,c["origin"],task) if hit else bound
        if (not src or src["subject_key"]!=bound["subject_key"] or src["tool"]!=tool
                or (tool=="get_feed_detail" and (not src["note"] or src["note"]!=bound["note"]))
                or (tool!="get_feed_detail" and src["cache_key"]!=bound["cache_key"])
                or src["provider"]!=bound["provider"] or src["status"] not in ("success","partial")):
            gaps.add("unverified_cache")
            continue
        original=src["id"]
        docs=None
        if material and (db is store or (_receipt(store,original,task)==src and _receipt(store,c["id"],task)==bound)):
            docs=_docs(store,task,original)
        if docs is None:
            gaps.add("missing_evidence")
            if search and not hit:known=False
            continue
        seen.update(eid for eid,_ in docs)
        if docs and status=='partial':usable_partial+=1
        if hit:cached+=1
        if search:
            if hit:continue
            counts=db.execute("SELECT received,accepted FROM receipt_counts WHERE call_id=?",
                              (original,)).fetchone() if "receipt_counts" in tables else None
            if (not counts or any(type(v)!=int for v in counts) or
                    not 0<=counts[1]<=counts[0] or counts[1]!=len(docs)):
                known=False
                if counts and counts[1] is not None:gaps.add("counter_mismatch")
            else:
                received+=counts[0]
                accepted+=counts[1]
                if status=="success" and counts[0]==0 and tool!="user_profile":
                    empty+=1
                    if task not in COMMUNITY_TASKS or tool=="search_feeds":eligible_empty=True
            continue
        if tool not in BODIES and tool!="get_feed_detail":continue
        if src["status"]!="success" or len(docs)!=1:
            gaps.add("partial_original")
            continue
        eid,cov=docs[0]
        kind="detail" if tool=="get_feed_detail" else "web"
        if (cov.get("kind")!=kind or cov.get("partial") is not False or cov.get("body_available") is not True
                or cov.get("visual_only") or cov.get("fragment")):
            gaps.add("partial_original")
            continue
        (detail if kind=="detail" else web).add(eid)
        if not hit:fresh.add(eid)
    required=detail if task in COMMUNITY_TASKS else web|detail if task==PREP else web
    counted=known and searches>0
    zero=counted and eligible_empty and empty==business and not gaps and not received
    if not required and not zero:
        gaps.add("missing_detail" if task in COMMUNITY_TASKS else "missing_original")
    if not business:gaps.add("no_observation")
    if counted and received and not accepted:gaps.add("all_filtered")
    return dict(captured=len(seen),details=len(detail),web_bodies=len(web),
                coverage_facts=dict(searches=searches,received=received if counted else None,
                    accepted=accepted if counted else None,rejected=received-accepted if counted else None,
                    partial_calls=partial,cache_reads=cached,usable_partial=usable_partial,
                    empty=bool(zero),fresh_required=bool(required & fresh),gaps=sorted(gaps)))


def assess(metrics,checks,required,*,has_output=False,empty_checks=()):
    facts=metrics["coverage_facts"]
    gaps=set(facts["gaps"])
    if any(v=="gap" for v in checks.values()):gaps.add("check_gap")
    if required and not any(checks.get(k)=="pass" for k in required):gaps.add("unchecked")
    if facts["empty"] and (required-set(checks) or any(checks.get(k)!="pass" for k in empty_checks)):
        gaps.add("unchecked")
    if facts["empty"] and has_output:gaps.add("output_without_material")
    return sorted(gaps)
