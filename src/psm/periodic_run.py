"""Bounded evaluation state for existing periodic public tasks. No launch or delivery APIs."""
from datetime import datetime,timedelta
from .research_policy import PERIODIC_TASKS
from .signals import require,CST

SOE="state_owned_recruitment"
FIT="high_match_job_scan"
BANK="bank_and_cmb_internship"
WINTER="winter_internship"
PREP="interview_inbox"
CRITERIA={
    SOE:{"identity","allocation","channel","review"},
    FIT:{"identity","cross_task","qualification","review"},
    BANK:{"revision","reply","stage","watch"},
    WINTER:{"terms","housing","channel","watch","review"},
    PREP:{"public_only","source","uncertainty"},
}
FAILURES={"privacy","wrong_object","wrong_entry","wrong_fact","critical_gap","duplicate",
          "permission","budget","receipt","lost_review","availability","write_uncertain"}

def planned(last,now,hours,minute):
    """The host can jitter the actual trigger to either side of the nominal time."""
    at=last.astimezone(CST)
    slots=[(at+timedelta(days=day)).replace(hour=h,minute=minute,second=0,microsecond=0)
           for day in (-1,0,1) for h in hours]
    slot=max(x for x in slots if x<=at+timedelta(minutes=10))
    following=min(x for x in slots if x>slot)
    require(last<=now<following-timedelta(minutes=10),"not the current heartbeat")
    return slot.strftime("cycle-%Y%m%d-%H%M")

def start(s,run,baseline):
    require(s["task"] in PERIODIC_TASKS,"invalid task")
    old=s.get("current")
    if old and old["run"]==run:
        if old["phase"]=="finished":return "SKIP"
        if old["phase"] in ("legacy","stopped"):return "RECONCILE"
        return "RESUME"
    if old:
        require(run>old["run"],"older window")
        if old["phase"] not in ("finished","legacy","stopped"):
            return stop(s,"write_uncertain")
    phase="legacy" if s["mode"]=="stopped" else "collect"
    s["current"]=dict(run=run,phase=phase,before=baseline)
    if phase=="legacy":return "LEGACY"
    return "LONG_TERM" if s["mode"]=="accepted" else "TRIAL"

def stop(s,reason):
    require(reason in FAILURES,"invalid stop")
    s.update(mode="stopped",reason=reason)
    s["current"].update(phase="stopped")
    return "STOP_RECONCILE"

def checkpoint(s,run):
    r=s["current"]
    require(r["run"]==run and r["phase"]=="collect","reconcile previous checkpoint")
    r.update(phase="cleared")
    return "ONCE"

def finish(s,run,report,metrics):
    r=s["current"]
    require(r["run"]==run and r["phase"]=="cleared","reconcile previous checkpoint")
    task=s["task"]
    require(set(report)=={"outcome","checks"} and report["outcome"] in ("ok","partial","failed"),"bad outcome")
    allowed=CRITERIA[task]
    checks=report["checks"]
    require(type(checks)==dict and set(checks)<=allowed and all(v in ("pass","unknown","gap","fail")
            for v in checks.values()),"public checks only")
    r.update(phase="finished",outcome=report["outcome"],metrics=metrics,checks=checks)
    if "fail" in checks.values():return stop(s,"critical_gap")
    if metrics["duplicates"]:return stop(s,"duplicate")
    if metrics["unresolved"]:return stop(s,"receipt")
    if metrics["violations"]:return stop(s,"permission")
    if metrics["scans"]!=(0 if task==PREP else 1):return stop(s,"write_uncertain")
    zero=report["outcome"]=="failed" and not metrics["usable"] and not metrics["new_items"]
    s["failures"]=s.get("failures",0)+1 if zero else 0
    if s["failures"]>=3:return stop(s,"availability")
    if s["mode"]=="accepted":return "LONG_TERM"
    if report["outcome"]!="ok" or "gap" in checks.values() or not metrics["captured"]:
        return "INSUFFICIENT"
    if task in (SOE,FIT) and not metrics["web_bodies"]:return "INSUFFICIENT"
    if task in (BANK,WINTER) and not metrics["details"]:return "INSUFFICIENT"
    if task==PREP and not (metrics["web_bodies"] or metrics["details"]):return "INSUFFICIENT"
    s["passed"]=sorted(set(s.get("passed",[]))|{k for k,v in checks.items() if v=="pass"})
    if "first_verified" not in s:s["first_verified"]=run
    if set(s["passed"])!=allowed:return "INSUFFICIENT"
    if task!=PREP and run==s["first_verified"]:return "NEXT_WINDOW"
    s.update(mode="accepted",accepted_run=run)
    return "ACCEPTED"
