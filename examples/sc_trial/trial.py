"""Synthetic SC lifecycle example. Only the offline tests are executable."""
import sys, os, json, sqlite3, hashlib, datetime as dt, re, tempfile
from pathlib import Path
from contextlib import closing, contextmanager
from urllib.parse import urlsplit

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"tools")]
import research
from psm import retrieval, signals, sc_jobs, research_policy
from psm.periodic_run import heartbeat_slot
from psm.evidence_store import clean
from psm.retrieval_safe import clean_url
TASK=sc_jobs.TASK
TZ=signals.CST
HOME=HERE/"mock-host"
HOST=HOME/"sqlite/codex.db"
GATE=HERE/"example-retrieval.sqlite3"
LEDGER=HERE/"example-signals.sqlite3"
MIRROR=HERE/"example-review.json"
ARCHIVE=HERE/"evidence.sqlite3"
STATE=HERE/"state.json"
D=dt.datetime
COUNT=5
CITIES={"成都","绵阳","南充","德阳"}
LEGACY={"web":{"search","open",*research_policy.WEB_FOLLOWUPS},"bailian":{"bailian_web_search"},"firecrawl":{"firecrawl_search","firecrawl_scrape","firecrawl_credit_usage"}}
CRITICAL={"wrong_object","wrong_entry","missing_fact","unverified_claim","duplicate_request","duplicate_alert","lost_review",
          "id_conflict","permission","budget","receipt","coverage_drop","archive","concurrent","write_uncertain","unknown_delivery"}
CHECKS=("original","replay","recovery","repeat","cross_day","expired_cache","correction","attachment","entry","review","notifications")
def sha(b):return hashlib.sha256(b).hexdigest()
def digest(x):return sha(json.dumps(x,ensure_ascii=False,sort_keys=True).encode())
def read(p):return json.loads(p.read_text("utf8"))
def need(ok,why):
    if not ok:raise ValueError(why)
def now():return D.now(TZ)
def atomic(path,s):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(s.encode("utf8")); f.flush(); os.fsync(f.fileno())
    os.replace(f.name,path)
def dump(p,data):atomic(p,json.dumps(data,ensure_ascii=False,indent=2))
@contextmanager
def ro(path):
    need(path.is_file() and not path.is_symlink(),"read_only_missing")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
        c.row_factory=sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        yield c
def stamp(d):return d.isoformat(timespec="seconds")
def following(d):
    if d.hour==9:return d.replace(hour=16)
    return (d+dt.timedelta(days=1)).replace(hour=9)
def scheduled(d):
    if (d.hour,d.minute)<(9,15):d-=dt.timedelta(days=1);hour=16
    else:hour=16 if (d.hour,d.minute)>=(16,15) else 9
    return d.replace(hour=hour,minute=15,second=0,microsecond=0)
def runkey(d):return d.strftime("sc37-%Y%m%d-%H%M")
def missing(start,until):
    # Half-open interval. Even an extended shutdown is represented by one row.
    count=(until.date()-start.date()).days*2+int(until.hour==16)-int(start.hour==16)
    return dict(first=stamp(start),before=stamp(until),count=count) if count>0 else None
def host_slot(moment):
    data=read(HERE/"backup/original.json")["automation"]
    with ro(HOST) as c:
        actual=c.execute("SELECT * FROM automations WHERE id=?",(data["id"],)).fetchone()
    need(actual and all(actual[k]==data[k] for k in ("name","kind","status","target_thread_id","rrule","model","reasoning_effort","notification_policy")),"host_changed")
    need(sha(actual["prompt"].encode())==read(HERE/"baseline.json")["prompt_hash"],"prompt_changed")
    last=D.fromtimestamp(actual["last_run_at"]/1000,TZ)
    # Use the same nominal slot before and after the scheduled minute, even on early wakeups.
    slot=heartbeat_slot(last,moment,(9,16),15)
    need(slot>=D.fromtimestamp(data["next_run_nominal_at"]/1000,TZ),"before_first_trigger")
    return slot

def snapshot():
    """No review fields or messages. Compare an opaque file digest and hashes of public job keys."""
    with ro(GATE) as db:
        high=db.execute("SELECT coalesce(max(rowid),0) FROM calls WHERE task=?",(TASK,)).fetchone()[0]
        ambiguous={r["id"]:r["cache_key"] for r in db.execute(
            "SELECT id,cache_key FROM calls WHERE task=? AND status IN ('running','unknown')",(TASK,))}
        live=db.execute("SELECT count(*) FROM calls WHERE task=? AND status='running'",(TASK,)).fetchone()[0]
        gate=retrieval.execute(db,{"op":"status"},now())
        budgets={p:dict(day=r["day"],left=r.get("daily_available"),month_left=r.get("monthly_available"))
                 for p,r in gate["search_budgets"].items() if p in ("baidu","baidu_fetch","tavily")}
        disabled=[p for p in ("xhs","zhihu") if p not in research_policy.TASKS[TASK].access.providers]
        active=[r["provider"] for r in gate["circuits"] if r["active"] and r["provider"] in (*LEGACY,"baidu","baidu_fetch","tavily")]
    with ro(LEDGER) as c:
        highrun=c.execute("SELECT coalesce(max(id),0) FROM runs WHERE task=?",(TASK,)).fetchone()[0]
        deliveries=list(c.execute("""SELECT a.id,a.state,a.receipt,a.evidence_id FROM alerts a JOIN evidence e ON a.evidence_id=e.id
                   JOIN runs r ON e.first_run=r.id WHERE r.task=? ORDER BY a.id""",(TASK,)))
        outstanding=sum(d["state"] in ("claimed","uncertain") for d in deliveries)
        signed={str(d["id"]):digest(list(d)) for d in deliveries if d["state"] in ("acknowledged","suppressed")}
        pending=sum(d["state"]=="pending" for d in deliveries)
        jobs={"JOB"+str(r[0]):digest(r[1]) for r in c.execute("""
          SELECT min(e.id),e.key FROM hits h JOIN runs r ON h.run_id=r.id JOIN evidence e ON e.id=h.evidence_id
          WHERE e.kind='job' AND r.task IN (?,?,?) GROUP BY e.object_id""",
          (TASK,"high_match_job_scan","state_owned_recruitment"))}
    # Deliberately do not decode the mirror. A change needs review, not automatic attribution.
    return dict(at=stamp(now()),high=high,highrun=highrun,budgets=budgets,circuits=active,disabled=disabled,
          unknown=ambiguous,running=live,uncertain=outstanding,pending=pending,signed=signed,jobs=jobs,
          mirror=sha(MIRROR.read_bytes()) if MIRROR.is_file() and not MIRROR.is_symlink() else None)
def problems(base,x):
    reasons=[]
    if x["running"] or any(base["unknown"].get(k)!=v for k,v in x["unknown"].items()):reasons.append("receipt")
    if x["uncertain"]:reasons.append("unknown_delivery")
    if set(x["disabled"])!={"xhs","zhihu"}:reasons.append("permission")
    if any(x["signed"].get(k)!=v for k,v in base["signed"].items()):reasons.append("receipt")
    if any(x["jobs"].get(k)!=v for k,v in base["jobs"].items()):reasons.append("id_conflict")
    if not x["mirror"] or x["mirror"]!=base["mirror"]:reasons.append("lost_review")
    return sorted(set(reasons))
def metrics(start):
    with ro(GATE) as c:
        rows=c.execute("""SELECT c.provider,c.status,c.cache_key,r.claimed,r.units,c.id,c.started
         FROM calls c LEFT JOIN search_reservations r ON c.id=r.call_id
         WHERE c.task=? AND c.rowid>? ORDER BY c.rowid""",(TASK,start["high"])).fetchall()
    live=[r for r in rows if r["status"] not in ("busy","blocked","cache","stale")]
    states={s:sum(r["status"]==s for r in rows) for s in sorted({r["status"] for r in rows})}
    providers={p:sum(r["provider"]==p for r in live) for p in sorted({r["provider"] for r in rows})}
    with ro(LEDGER) as c:
        runs=[dict(r) for r in c.execute("SELECT id,status,new_items,alerts FROM runs WHERE task=? AND id>? ORDER BY id",(TASK,start["highrun"]))]
        dups=c.execute("""SELECT count(*) FROM alerts a JOIN evidence e ON a.evidence_id=e.id JOIN runs r ON e.first_run=r.id
              WHERE r.task=? AND e.first_run>? AND EXISTS(SELECT 1 FROM alerts b WHERE b.evidence_id=a.evidence_id AND b.id<a.id)""",(TASK,start["highrun"])).fetchone()[0]
    limits=sum(r["provider"] in ("baidu","baidu_fetch","tavily") and r["claimed"] is None for r in live)
    return dict(calls=len(rows),attempts=len(live),by_provider=providers,statuses=states,
        reservations=sum(r["units"] or 0 for r in rows),claims=sum(r["claimed"] or 0 for r in rows),
        orphan_budget=limits,duplicate_requests=len(live)-len({r["cache_key"] for r in live}),
        forbidden=sum(r["provider"] not in (*LEGACY,"baidu","baidu_fetch","tavily") for r in rows),
        duplicate_alerts=dups,runs=runs)
def measure(r):
    x=snapshot();m=metrics(r["before"])
    crit=problems(r["before"],x)
    if m["duplicate_requests"]:crit.append("duplicate_request")
    if m["duplicate_alerts"]:crit.append("duplicate_alert")
    if m["orphan_budget"] or m["reservations"]!=m["claims"]:crit.append("budget")
    if m["forbidden"]:crit.append("permission")
    if len(m["runs"])>1:crit.append("concurrent")
    m.update(identities=len(r["before"]["jobs"]),same_mirror=x["mirror"]==r["before"]["mirror"],
             pending=x["pending"],uncertain=x["uncertain"],budgets_after=x["budgets"],
             seconds=max(0,int((now()-D.fromisoformat(r["started"])).total_seconds())))
    r["metrics"]=m
    return crit
def row_view(r):
    return {k:v for k,v in r.items() if k not in ("before","requests","pending")}
def last(s):
    return s.get("current") or (s["rounds"][-1] if s["rounds"] else None)

def assess(s,record):
    # Exactly five complete scheduled records. A sixth observation may supply missing evidence only.
    if record["state"]=="done":
        seen=set(s.get("passed",[]))
        for k,v in record["checks"].items():
            if v!="pass":continue
            if k in ("original","entry") and not (record["matched"] and record["verified"] and record["observations"]["cited"]):
                continue
            if k in ("repeat","replay") and (record["number"] or COUNT)<2:continue
            if k=="cross_day" and (record["number"] or COUNT)<4:continue
            seen.add(k)
        s["passed"]=sorted(seen)
    required={"original","review","entry","repeat","replay","cross_day"}
    s["missing"]=sorted(required-set(s.get("passed",[])))
    if view(s)["qualified"]==COUNT:
        s["mode"]="assessing" if s["missing"] else "accepted"
        if s["mode"]=="accepted":s["accepted_at"]=record["ended"]

def view(s):
    rows=s["rounds"]
    skipped=sum(g["count"] for g in s["missed"])
    return dict(mode=s["mode"],planned=len(rows)+skipped,triggered=len(rows),unrecorded=skipped,
      risks=s.get("risks",[]),missing=s.get("missing",[]),accepted_at=s.get("accepted_at"),
      current=row_view(s["current"]) if s.get("current") else None,
      qualified=sum(r["state"]=="done" for r in rows),partial=sum(r["state"]=="partial" for r in rows),
      failed=sum(r["state"]=="failed" for r in rows),stopped=sum(r["state"]=="stopped" for r in rows),
      missed=s["missed"],stop=s.get("stop"),
      last=row_view(s["rounds"][-1]) if s["rounds"] else None)
def summary(s):
    v=view(s)
    lines=["# SC 五轮试运行验收","",f"状态 {s['mode']}，计划时段 {v['planned']}，触发 {v['triggered']}，合格 {v['qualified']}/5，部分 {v['partial']}，失败 {v['failed']}，中止 {v['stopped']}，缺记录 {v['unrecorded']}。","风险 "+str(v["risks"])]
    for r in s["rounds"]:
        lines+=["","## "+r["run"],json.dumps(row_view(r),ensure_ascii=False,sort_keys=True)]
    lines+=["","漏触发或缺失记录 "+str(s["missed"]),"停止原因 "+str(s.get("stop",[]))]
    if s.get("current"):lines.append(json.dumps(row_view(s["current"]),ensure_ascii=False))
    gaps=sorted(set(CHECKS)-{k for r in s["rounds"] for k,v in r.get("checks",{}).items() if v=="pass"})
    lines+=["未观察项（自然情景不补跑） "+str(sorted(set(gaps)-set(s.get("passed",[])))),
            "网关计数不代表账单。意见只比较文件摘要，内容须由本人核实。",
            "核心核验缺口 "+str(s.get("missing",[]))]
    if s["mode"]=="stopped":
        lines.append("发生关键异常，先对账，下一安全时段回原业务路径。")
    elif s.get("accepted_at"):
        lines.append("已验收 "+s["accepted_at"]+"，继续新版，停止计数和额外对照。")
    else:
        lines.append("证据不足，继续新版自然补证，保持五轮计数冻结，不额外检索。")
    return "\n".join(lines)+"\n"
@contextmanager
def edit():
    with closing(sqlite3.connect(HERE/"serial.sqlite3",timeout=10)) as c:
        c.execute("BEGIN IMMEDIATE")
        s=read(STATE)
        prior=s["mode"]
        yield s
        dump(STATE,s)
        if s["mode"]!=prior:
            if s["mode"]=="stopped":atomic(HERE/"异常回退.md",summary(s))
            elif s["mode"]=="accepted":atomic(HERE/"验收汇总.md",summary(s))
            elif s["mode"]=="assessing":atomic(HERE/"待补证.md",summary(s))
def stop(s,r,why):
    r.update(state="stopped",critical=sorted(set(why)),ended=stamp(now()))
    s.update(mode="stopped",stop=r["critical"])
    return dict(action="STOP_RECONCILE",run=r["run"],reasons=r["critical"])
def begin(s,slot):
    run=runkey(slot)
    records=s["rounds"]
    recent=last(s)
    if recent and recent["run"]==run:
        r=recent
        if r["state"] in ("done","partial","failed","stopped"):return dict(action="SKIP",run=run)
        if r.get("pending"):return stop(s,r,["receipt"])
        crit=measure(r)
        if crit:return stop(s,r,crit)
        return dict(action="RESUME",run=run,number=r["number"],phase=r["state"],runs=r["metrics"]["runs"])
    if s["mode"]=="stopped":
        x=snapshot()
        prior=read(HERE/"baseline.json")["snapshot"]["unknown"]
        if x["running"] or x["uncertain"] or any(prior.get(k)!=v for k,v in x["unknown"].items()):
            return dict(action="STOP_RECONCILE",reason="still_unresolved")
        if s.get("last_legacy")==run:return dict(action="RECONCILE_LEGACY",run=run)
        s["last_legacy"]=run
        return dict(action="LEGACY",run=run,reason=s["mode"])
    need(s["mode"] in ("trial","accepted","assessing"),"check_mode")
    trial=s["mode"]=="trial"
    expected=following(D.fromisoformat(recent["slot"])) if recent else D.fromisoformat(s["first"])
    need(slot>=expected,"past_slot")
    gap=missing(expected,slot)
    if trial and gap:s["missed"].append(gap)
    if recent and recent["state"] not in ("done","partial","failed"):
        stop(s,recent,["write_uncertain"])
        return dict(action="STOP_RECONCILE",reason="previous_unfinished",next="legacy_after_reconciliation")
    number=view(s)["qualified"]+1 if trial else None
    need(not trial or number<=COUNT,"limit")
    x=snapshot()
    r=dict(slot=stamp(slot),run=run,number=number,started=stamp(now()),before=x,requests={},pending=None,bound_results=0,usable=0,
           state="collecting",local_reads=0,verified=0,matched=0,replays=0,comparisons={},checks={k:"unknown" for k in CHECKS})
    if trial:records.append(r)
    else:s["current"]=r
    baseline=read(HERE/"baseline.json")["snapshot"]
    bad=problems(dict(x,unknown=baseline["unknown"]),x)
    if any(x["jobs"].get(k)!=v for k,v in baseline["jobs"].items()):bad.append("id_conflict")
    if any(x["signed"].get(k)!=v for k,v in baseline["signed"].items()):bad.append("receipt")
    if bad:return stop(s,r,bad)
    return dict(action={"trial":"TRIAL","accepted":"LONG_TERM","assessing":"ASSESS"}[s["mode"]],run=run,number=number,missing=s.get("missing",[]),phase=r["state"],legacy_unknown=len(x["unknown"]),
                budgets=x["budgets"],holds=x["circuits"],pending=x["pending"])

def current(s,run):
    need(s["mode"] in ("trial","assessing","accepted") and last(s) and last(s)["run"]==run,"not_current")
    r=last(s)
    need(r["state"] in ("collecting","cleared","recorded"),"closed_round")
    return r
def prewrite(s,run,report):
    r=current(s,run)
    if r["state"]!="collecting":return dict(action="RECONCILE",phase=r["state"])
    need(set(report)=={"observations","checks","critical","gaps","coverage"},"report_shape")
    need(isinstance(report["coverage"],list) and set(report["coverage"])<=CITIES,"cities")
    obs=report["observations"]
    need(set(obs)=={"jobs","checked","fields","cited","omitted","incorrect","misattributed","wrong_entry","repeated_alerts"}
         and all(v is None or type(v)==int and 0<=v<=100000 for v in obs.values()),"metrics_required")
    need(set(report["checks"])<=set(CHECKS) and all(v in ("pass","unknown","gap","fail") for v in report["checks"].values()),"check_required")
    need(isinstance(report["critical"],list) and set(report["critical"])<=CRITICAL,"unknown_critical")
    need(isinstance(report["gaps"],list) and set(report["gaps"])<=set("成都 绵阳 南充 德阳 附件 入口 资格 原文 缓存 云端 受限 其他".split()),"use_gap_categories")
    r.update(observations=obs,gaps=report["gaps"],coverage=sorted(set(report["coverage"])))
    r["checks"].update(report["checks"])
    crit=report["critical"]+measure(r)
    if r.get("pending") or r["metrics"]["runs"]:crit.append("write_uncertain")
    for field,code in (("omitted","missing_fact"),("incorrect","unverified_claim"),("misattributed","wrong_object"),
                       ("wrong_entry","wrong_entry"),("repeated_alerts","duplicate_alert")):
        if obs[field]:crit.append(code)
    if "fail" in r["checks"].values():crit.append("coverage_drop")
    if obs["jobs"] and (obs["checked"] is None or obs["checked"]!=obs["jobs"]):crit.append("missing_fact")
    if obs["fields"] and obs["cited"]!=obs["fields"]:crit.append("unverified_claim")
    if crit:return stop(s,r,crit)
    r["state"]="cleared"
    return dict(action="ONE_SCAN",run=run,
                next_command=f"python -B -X utf8 personal-signal-monitor/run_psm.py signals ingest runtime/<scan>.json --run {run}")
def postwrite(s,run):
    r=current(s,run)
    if r["state"]!="cleared":return dict(action="RECONCILE",phase=r["state"])
    crit=measure(r)
    if len(r["metrics"]["runs"])!=1:crit.append("write_uncertain")
    elif not crit:
        from psm.scan_guard import receipt_matches
        with ro(LEDGER) as db:
            if not receipt_matches(db,TASK,run=run,run_id=r["metrics"]["runs"][0]["id"]):
                crit.append("write_uncertain")
    if crit:return stop(s,r,crit)
    r["state"]="recorded"
    return dict(action="CHECK_DELIVERY_ONCE",runs=r["metrics"]["runs"])
def finish(s,run,outcome):
    r=current(s,run)
    need(outcome in ("ok","partial","failed"),"bad_outcome")
    crit=measure(r)
    results=r["metrics"]["runs"]
    if r["state"]!="recorded" or len(results)!=1:crit.append("write_uncertain")
    elif results[0]["status"]!=outcome:crit.append("receipt")
    if r.get("pending"):crit.append("receipt")
    if crit:return stop(s,r,crit)
    from contextlib import nullcontext
    from psm.periodic_coverage import summarize,assess as assess_coverage
    with ro(GATE) as gate, (ro(ARCHIVE) if ARCHIVE.is_file() else nullcontext()) as archive:
        r["metrics"].update(summarize(gate,archive,TASK,r["before"]["high"],run))
    facts=r["metrics"]["coverage_facts"]
    incomplete=assess_coverage(r["metrics"],r["checks"],set(),
        has_output=bool(results[0]["new_items"] or results[0]["alerts"] or r["observations"]["jobs"]))
    if outcome!="ok":incomplete.append("scan_"+outcome)
    if set(r["coverage"])!=CITIES:incomplete.append("coverage")
    if r["gaps"] or "gap" in r["checks"].values():incomplete.append("open_gaps")
    if any(v is None for v in r["observations"].values()):incomplete.append("unknown_metrics")
    if s["mode"]!="accepted" and (not r["bound_results"] or not facts["fresh_required"]):
        incomplete.append("no_trial_sample")
    if not r["metrics"]["attempts"] and not r["metrics"]["statuses"].get("cache"):incomplete.append("no_observation")
    state="failed" if outcome=="failed" else ("partial" if incomplete else "done")
    r.update(state=state,incomplete=incomplete,reported_outcome=outcome,
             outcome="partial" if state=="partial" else outcome,ended=stamp(now()))
    r["no_progress"]=bool(outcome=="failed" and not r["usable"] and not results[0]["new_items"]
                and not results[0]["alerts"] and not r["observations"]["checked"] and not r["observations"]["cited"])
    s["fault_streak"]=s.get("fault_streak",0)+1 if r["no_progress"] else 0
    if s["fault_streak"]>=3:
        s.update(mode="stopped",stop=["no_progress"])
        return view(s)
    if s["mode"]=="accepted":return view(s)
    if s["mode"]=="assessing":
        assess(s,r)
        return view(s)
    risks=s.setdefault("risks",[])
    recent=s["rounds"][-3:]
    if len(recent)==3 and all(x["state"]=="partial" for x in recent) and "repeated_partial" not in risks:
        risks.append("repeated_partial")
    assess(s,r)
    if view(s)["planned"]>=8 and view(s)["qualified"]<COUNT and "extended" not in risks:risks.append("extended")
    return view(s)
def signature(provider,tool,params):
    # Deduplicate requested URLs across the supported live and compatibility paths.
    keys=[retrieval.key_for(provider,tool,params)]
    urls=[]
    if provider=="web":urls=[params["target"]] if tool=="click" else [a.get("ref_id") for a in params.get("open",[])]
    elif params.get("url"):urls=[params["url"]]
    elif params.get("urls"):urls=params["urls"]
    for url in urls:
        if url and url.startswith(("http://","https://")):
            keys.append(digest(["url",signals.public_url(url).split("#")[0]]))
    return keys
def reserve(run,provider,tool,params,subject):
    with edit() as s:
        r=current(s,run)
        need(r["state"]=="collecting" and not r["pending"],"reconcile_before_lookup")
        if research_policy.skip_reason(TASK,provider,tool,params,None):return dict(status="skipped",reason="provider_disabled")
        keys=signature(provider,tool,params)
        if keys[0] in r["before"]["unknown"].values():return dict(status="blocked",reason="historical_unknown")
        already=next((r["requests"][k] for k in keys if k in r["requests"]),None)
        if already:
            r["replays"]+=1
            if (subject and subject==already["subject"] and keys[0]==already["key"]
                    and already.get("id") and already.get("status") in ("success","partial","cache","recorded")):
                return dict(status="recorded",id=already["id"],reason="same_run",next="page")
            return dict(status="blocked",reason="already_attempted")
        r["pending"]=dict(keys=keys,subject=subject,started=stamp(now()))
    return None
def settle(run,result,extra=None):
    with edit() as s:
        r=current(s,run)
        p=r["pending"]
        need(p,"no_admission")
        info=dict(id=result.get("id"),subject=p["subject"],key=p["keys"][0],status=result["status"])
        for k in p["keys"]:r["requests"][k]=info
        r["pending"]=None
        if p["subject"] and result["status"] in ("success","cache") and not result.get("gap"):
            r["bound_results"]+=1
        if result.get("candidates") or result.get("documents") or (result.get("payload") or {}).get("items"):
            r["usable"]+=1
        if extra:
            r["local_reads"]+=extra.get("reads",0)
            r["verified"]+=extra.get("verified",0)
            r["matched"]+=int(extra.get("matched",False))
        state=result.get("comparison",{}).get("state") or result.get("gap") or result["status"]
        r["comparisons"][state]=r["comparisons"].get(state,0)+1
        if result["status"] in ("unknown","running") or result.get("reason")=="unresolved_request":
            return stop(s,r,["receipt"])
    return result
def source_mirror(scope,pair):
    from psm.sc_capture import Trial
    return Trial(GATE,ARCHIVE,dict(task=TASK,scope=scope,op="_source" if pair else "_bailian",
                                   provider=pair[0] if pair else None,tool=pair[1] if pair else None))

def local_reader(scope,extra):
    def local(**req):
        extra["reads"]+=1
        extra["verified"]+=int(req["op"]=="verify")
        return research.handle(dict(task=TASK,scope=scope,**req),GATE,trial_store=ARCHIVE)
    return local

def archive_failed(run,q):
    # Close only the exact admission. A failed mirror must not hold the shared
    # gateway open. Preserve the stop and the original request key for reconciliation.
    from psm.research_scope import resolve,owns
    with edit() as s:
        r=current(s,run)
        pending=r.get("pending") or {}
        cid=pending.get("id")
        scope=pending.get("capture_scope")
        if not (cid and scope and q.get("task")==TASK and q.get("id")==cid
                and q.get("scope")==scope and scope.get("run")==run):
            stop(s,r,["archive"])
            return
        with ro(GATE) as db:
            ticket=db.execute("SELECT id,task,provider,tool,status,cache_key FROM calls WHERE id=?",(cid,)).fetchone()
            bound=(ticket and ticket["task"]==TASK and ticket["cache_key"]==pending["keys"][0]
                   and ticket["status"]=="running" and owns(db,resolve(TASK,scope),cid))
        if not bound:
            stop(s,r,["archive","receipt"])
            return
        end=dict(op="end",id=cid,status="unknown",capture_failure="archive_error")
        from psm.receipt_counts import witnessed,LOCAL_WRITE
        try:
            with ro(ARCHIVE) as mirror:
                if witnessed(mirror,ticket):end["_write_witness"]=LOCAL_WRITE
        except (OSError,sqlite3.Error,ValueError):
            pass  # Still settle unknown. No local exemption without exact evidence.
        if q.get("unit") in ("credits","requests","tokens","points") and type(q.get("units")) in (int,float) and 0<=q["units"]<1e15:
            end.update(unit=q["unit"],units=q["units"])
        retrieval.dispatch(end,GATE)
        r["failed_capture"]=dict(id=cid,scope=scope)
        for k in pending["keys"]:
            r["requests"][k]=dict(id=cid,subject=pending["subject"],key=pending["keys"][0],status="unknown")
        r["pending"]=None
        try:source_mirror(scope,pending.get("source_pair")).sync(cid)
        except Exception:stop(s,r,["archive","receipt"])
        else:stop(s,r,["archive"])

def compat(run,q):
    if q["op"]=="begin":
        from psm.periodic_capture import search_scope
        from psm.research_scope import resolve
        provider,tool=q["provider"],q["tool"]
        need(q["task"]==TASK and tool in LEGACY.get(provider,()) and not q.get("announcement_gap"),"not_compatible")
        pair=(provider,tool) if (provider,tool) in research_policy.PERIODIC_SOURCES else None
        scope=q.get("research_scope")
        if scope is not None:
            need(pair and resolve(TASK,scope) and scope["run"]==run,"wrong source slot")
        elif q.get("capture_periodic") and (pair or research_policy.bound_search(TASK,provider,tool)):
            scope=search_scope(run,q)
            q=dict(q,research_scope=scope)
        if provider=="web" and tool in research_policy.WEB_FOLLOWUPS:
            from psm.bound_actions import parent
            need(scope,"missing_parent")
            with ro(ARCHIVE) as db:
                parent(db,TASK,resolve(TASK,scope),tool,q["params"],mirror=True)
        duplicate=reserve(run,provider,tool,q["params"],scope["subject"] if scope and pair else None)
        if duplicate:return duplicate
        mirror=source_mirror(scope,pair) if scope else None
        ticket=retrieval.dispatch(q,GATE)
        if mirror and ticket.get("id"):
            try:mirror.sync(ticket["id"])
            except Exception:
                if ticket["status"]=="running":
                    retrieval.dispatch(dict(op="end",id=ticket["id"],status="unknown",capture_failure="archive_error"),GATE)
                raise
            if q.get("capture_periodic"):ticket["capture_scope"]=scope
        if ticket["status"]!="running":return settle(run,ticket)
        with edit() as s:
            pending=current(s,run)["pending"]
            pending["id"]=ticket["id"]
            if mirror:
                pending.update(capture_scope=scope,source_pair=pair)
        return ticket
    if q["op"]=="end":
        if q.get("capture_failure") and q.get("status")=="unknown":
            s=read(STATE)
            r=last(s)
            if (s.get("mode")=="stopped" and r and r.get("run")==run
                    and r.get("failed_capture")==dict(id=q["id"],scope=q.get("capture_scope"))):
                return dict(id=q["id"],status="unknown",reason="already_settled")
        with edit() as s:
            pending=current(s,run)["pending"]
            need(pending and pending.get("id")==q["id"] and (not q.get("capture_failure") or
                 pending.get("capture_scope")==q.get("capture_scope")),"foreign_ticket")
        result=retrieval.dispatch(q,GATE)
        scope=pending.get("capture_scope")
        pair=pending.get("source_pair")
        extra=dict(reads=0,verified=0)
        if scope:
            source_mirror(scope,pair).sync(q["id"])
        if pair and result["status"] in ("success","partial"):
            local=local_reader(scope,extra)
            page=local(op="page",id=q["id"])
            result.update({k:page[k] for k in ("comparison","gap") if k in page})
            if (pending.get("original_hash") and result["status"]=="success" and
                    page.get("comparison",{}).get("state") in ("first","changed","unchanged")):
                doc=sc_jobs.verified_body(local,q["id"],page["documents"][0]["url"])
                need(digest([doc.url,doc.title,doc.text])==pending["original_hash"],"comparison_mismatch")
                extra["matched"]=True
                result["same_response"]=dict(matched=True,verified_slices=extra["verified"],chars=len(doc.text))
        return settle(run,result,extra)
    need(q["op"] in ("credit","policy","status") and q.get("task",TASK)==TASK,"not_compatible")
    return retrieval.dispatch(q,GATE)
def bound(run,q,connector=None):
    op=q["op"]
    need(q["task"]==TASK and q.get("scope") and not q.get("announcement_gap"),"bad_task")
    scope=q["scope"]
    if op=="_public_part":
        from psm.periodic_capture import stage
        from psm.research_scope import resolve
        with edit() as s:
            p=current(s,run)["pending"]
            need(p and p.get("id")==q["id"] and p.get("capture_scope")==scope,"wrong search ticket")
        def observe(row):
            # Compare only a complete live body. Do not put its contents in the slot state.
            with edit() as s:
                pending=current(s,run)["pending"]
                need(pending and pending.get("id")==q["id"] and (not q.get("capture_failure") or
                 pending.get("capture_scope")==q.get("capture_scope")),"foreign_ticket")
                if s["mode"]!="accepted" and not row.get("summary_truncated") and row.get("summary"):
                    pending["original_hash"]=digest([clean_url(row["url"]),clean(row.get("title")),clean(row["summary"])])
        return stage(ARCHIVE,TASK,resolve(TASK,scope),q,observe=observe)
    if op in ("context","page","excerpt","verify","read","brief","image"):
        with edit() as s:
            r=current(s,run)
            need(re.fullmatch(r"sc37-\d{8}-(0915|1615)",scope["run"]) and scope["run"]<=run,"unknown_round")
            r["local_reads"]+=1
        return research.handle(q,GATE,trial_store=ARCHIVE)
    need(op in research_policy.EVIDENCE_WEB and scope["run"]==run,"not_sc_web")
    need(callable(connector),"offline example requires a mock connector")
    provider,tool=research_policy.EVIDENCE_WEB[op]
    args={"urls":[q["value"]]} if op=="extract" else {"url" if op=="open" else "query":q["value"]}
    duplicate=reserve(run,provider,tool,args,scope["subject"])
    if duplicate:return duplicate
    live=[]
    def once(p,t,v):
        need(not live and (p,t,v)==(provider,tool,args),"unexpected_replay")
        data=connector(p,t,v)
        live.append(data)
        return data
    result=research.handle(q,GATE,once,trial_store=ARCHIVE)
    extra=dict(reads=0,verified=0)
    local=local_reader(scope,extra)
    if op in ("open","extract") and result.get("comparison",{}).get("state") in ("first","changed","unchanged"):
        original,=live[0]["items"]
        if read(STATE)["mode"]!="accepted":
            doc=sc_jobs.verified_body(local,result["id"],q["value"])
            need(doc.text==clean(original.get("summary")) and doc.title==clean(original.get("title"))
                 and doc.url==original["url"],"comparison_mismatch")
            extra["matched"]=True
            result["same_response"]=dict(matched=True,verified_slices=extra["verified"],chars=len(doc.text))
        links=[]
        for url in re.findall(r'https?://[^\s<>"()（）【】，。；]+',original.get("summary","")):
            ref=clean_url(url)
            if ref and not retrieval.search_budget.community_url(ref) and ref not in links:
                links.append(ref)
        result["public_links"]=links[:12]
    return settle(run,result,extra)
def main(args):
    op=args[0]
    if op=="status":
        s=read(STATE)
        report=view(s)
        report["next_action"]={"stopped":"LEGACY","trial":"TRIAL","assessing":"ASSESS","accepted":"LONG_TERM"}[s["mode"]]
        report["unsettled"]=bool(last(s) and last(s).get("pending"))
        report["unrecorded_due"]=[]
        check=following(D.fromisoformat(s["rounds"][-1]["slot"])) if s["rounds"] else D.fromisoformat(s["first"])
        if s["mode"]=="trial":
            gap=missing(check,following(scheduled(now()-dt.timedelta(minutes=20))))
            if gap:report["unrecorded_due"].append(gap)
        return report
    slot=host_slot(now())
    run=runkey(slot)
    if op=="begin":
        with edit() as s:return begin(s,slot)
    need(args[1]==run,"wrong_slot")
    if op in ("research","compat"):
        q=json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        try:return (bound if op=="research" else compat)(run,q)
        except Exception:
            if op=="research" and q.get("op")=="_public_part":
                try:archive_failed(run,q)
                except Exception:
                    with edit() as s:stop(s,current(s,run),["archive","receipt"])
            else:
                with edit() as s:
                    if s["mode"]!="stopped":stop(s,current(s,run),["archive" if op=="research" else "receipt"])
            raise
    with edit() as s:
        if op=="prewrite":return prewrite(s,run,json.loads(sys.stdin.buffer.read().decode("utf-8-sig")))
        if op=="postwrite":return postwrite(s,run)
        if op=="finish":return finish(s,run,args[2])
        if op=="stop":
            need(args[2] in CRITICAL,"invalid_reason")
            return stop(s,current(s,run),[args[2]])
        raise ValueError("invalid_command")
if __name__=="__main__":
    sys.exit("Offline template. Run test_trial.py with its isolated host and connector instead.")
