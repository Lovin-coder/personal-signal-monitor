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
# Only explicitly reported event checks may be unknown on a verified empty round.
EMPTY_CHECKS={SOE:{"review"},FIT:{"review"},BANK:{"watch"},WINTER:{"watch","review"},
              PREP:{"public_only","uncertainty"}}
FAILURES={"privacy","wrong_object","wrong_entry","wrong_fact","critical_gap","duplicate",
          "permission","budget","receipt","lost_review","availability","write_uncertain"}

def heartbeat_slot(last,now,hours,minute):
    """The host can jitter the actual trigger to either side of the nominal time."""
    early=timedelta(minutes=10)
    at=last.astimezone(CST)+early
    slots=[(at+timedelta(days=day)).replace(hour=h,minute=minute,second=0,microsecond=0)
           for day in (-1,0,1) for h in hours]
    slot=max(x for x in slots if x<=at)
    following=min(x for x in slots if x>slot)
    require(last<=now<following-early,"not the current heartbeat")
    return slot

def planned(last,now,hours,minute):
    return heartbeat_slot(last,now,hours,minute).strftime("cycle-%Y%m%d-%H%M")

def start(s,run,baseline):
    require(s["task"] in PERIODIC_TASKS,"invalid task")
    old=s.get("current")
    # An unresolved write cannot become safe merely because a later slot arrived.
    if s["mode"]=="stopped" and s.get("reason")=="write_uncertain":
        return "RECONCILE"
    if old and old["phase"]=="failed":
        # A reviewed pre-write interruption is terminal, including the slot used to reconcile it.
        through=old.get("reconciled_through")
        if (not through or through<old["run"] or s["mode"]=="stopped" or
                old.get("incomplete")!=["interrupted_before_write"]):
            return "RECONCILE"
        if run<=through:return "SKIP"
    if old and old["run"]==run:
        if old["phase"]=="finished":return "SKIP"
        if old["phase"] in ("legacy","stopped"):return "RECONCILE"
        return "RESUME"
    if old:
        require(run>old["run"],"older window")
        if old["phase"] not in ("finished","legacy","stopped","failed"):
            return stop(s,"write_uncertain")
    phase="legacy" if s["mode"]=="stopped" else "collect"
    s["current"]=dict(run=run,phase=phase,before=baseline)
    if phase=="legacy":return "LEGACY"
    return "LONG_TERM" if s["mode"]=="accepted" else "TRIAL"

def stop(s,reason):
    require(reason in FAILURES,"invalid stop")
    s.update(mode="stopped",reason=reason)
    s["current"].update(phase_before_stop=s["current"]["phase"],phase="stopped")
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
    # The single real ledger row and the operator can each disclose a coverage gap.
    # A more optimistic report must not advance the verified-window counter.
    outcome=report["outcome"]
    recorded=metrics.get("scan_status")
    if task!=PREP and recorded is not None and recorded!=outcome:
        outcome="failed" if "failed" in (outcome,recorded) else "partial"
    from .periodic_coverage import assess
    facts=metrics.get("coverage_facts")
    if facts is not None:
        incomplete=assess(metrics,checks,allowed,has_output=bool(metrics["new_items"] or metrics.get("has_hits")),
                          empty_checks=EMPTY_CHECKS[task])
        if facts["empty"] and not incomplete:
            r["not_applicable"]=sorted(k for k in allowed if checks[k]=="unknown")
    else:
        incomplete=["check_gap"] if "gap" in checks.values() else []
        if "pass" not in checks.values():incomplete.append("unchecked")
        if not metrics.get("captured"):incomplete.append("no_observation")
        if task in (BANK,WINTER) and not metrics.get("details"):incomplete.append("missing_detail")
        if task in (SOE,FIT) and not metrics.get("web_bodies"):incomplete.append("missing_original")
        if task==PREP and not (metrics.get("web_bodies") or metrics.get("details")):
            incomplete.append("missing_original")
    if outcome=="ok" and incomplete:outcome="partial"
    r.update(phase="finished",reported_outcome=report["outcome"],outcome=outcome,
             metrics=metrics,checks=checks,incomplete=incomplete)
    if "fail" in checks.values():return stop(s,"critical_gap")
    if metrics["duplicates"]:return stop(s,"duplicate")
    if metrics["unresolved"]:return stop(s,"receipt")
    if metrics["violations"]:return stop(s,"permission")
    if metrics["scans"]!=(0 if task==PREP else 1):return stop(s,"write_uncertain")
    zero=outcome=="failed" and not metrics["usable"] and not metrics["new_items"]
    s["failures"]=s.get("failures",0)+1 if zero else 0
    if s["failures"]>=3:return stop(s,"availability")
    if s["mode"]=="accepted":return "LONG_TERM"
    if facts is not None and not facts["fresh_required"]:return "INSUFFICIENT"
    if outcome!="ok" or "gap" in checks.values() or not metrics["captured"]:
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
