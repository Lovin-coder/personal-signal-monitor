"""Read-only scheduling for leased admissions work. All live calls still use the gateway."""
import datetime as dt
from contextlib import closing
import sqlite3

from . import phd_depth, phd_routing, research_lane, retrieval, search_budget, phd_quality
from .retrieval_safe import clean_url
from .phd_actions import public_link

CST = retrieval.CST
COMMUNITY = ("search", "brief", "detail")


def iso(epoch):
    return dt.datetime.fromtimestamp(epoch, CST).isoformat(timespec="microseconds")


def snapshot(path, now):
    """No schema changes, remote checks or reservations during planning."""
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory=sqlite3.Row
        db.execute("BEGIN")
        clock=dt.datetime.fromtimestamp(now,CST)
        status=retrieval.execute(db,dict(op="status"),clock)
        status["spacing"]={k:search_budget.check(db,k,1,clock)
                           for k in status["search_budgets"] if k in search_budget.TOOLS}
        # Use only settled local timestamps. Never probe to learn an interval.
        if "tavily" in status["search_budgets"]:
            since=iso(now-7200)
            limited=db.execute("SELECT COUNT(*) FROM calls WHERE provider='tavily' AND status='restricted' AND finished>=?",(since,)).fetchone()[0]
            recent=db.execute("SELECT MAX(finished) FROM calls WHERE provider='tavily' AND status IN ('success','partial') AND finished>=?",(since,)).fetchone()[0]
            if limited and recent:
                # Conservative local pacing after a service incident, no change to quota.
                status["pace_until"]=dt.datetime.fromisoformat(recent).timestamp()+min(20,5*limited)
        return status


def deadline(lease):
    return dt.datetime.fromisoformat(lease["start"]).timestamp()+2700


def window(now, end, constraints=(), blocked=None):
    """Earliest possible new attempt, not an authorization or a guarantee."""
    if blocked:
        return dict(status="hold",reason=blocked,not_before=None)
    reason,at=max([("available",now),*constraints],key=lambda x:x[1])
    state="expired" if at>=end else "wait" if at>now else "ready"
    return dict(status=state,reason=reason,not_before=iso(at))


def web_windows(status, now, end):
    sources={}
    circuits={c["provider"]:c for c in status["circuits"] if c["active"]}
    for op,(provider,_) in research_lane.WEB.items():
        limits=status["search_budgets"].get(provider)
        periods=[]
        blocked=None
        if not limits:
            blocked="unknown_budget"
        else:
            check=status.get("spacing",{}).get(provider)
            if check:
                periods.append((check[0],dt.datetime.fromisoformat(check[1]).timestamp()))
            elif min(limits.get("daily_available",1),limits.get("monthly_available",1))<=0:
                blocked="exhausted"
            if (limits.get("last_account_check") or {}).get("available")==0:
                blocked="account_quota"
        if provider=="tavily" and status.get("pace_until"):
            periods.append(("recent_restrictions",status["pace_until"]))
        gate=circuits.get(provider)
        if gate:
            if gate.get("retry_at") and not gate.get("manual"):
                periods.append((gate["reason"],dt.datetime.fromisoformat(gate["retry_at"]).timestamp()))
            else:
                blocked=gate["reason"]
        sources[op]=window(now,end,periods,blocked)
    return sources


def schedule(lease, state, status, earliest, now, by_side=None):
    end=deadline(lease)
    sources=web_windows(status,now,end)
    live=[r for r in lease["requests"] if r.get("status") not in ("cache","needs_live_search")]
    mode=state.get("account_mode","primary")
    route_holds=phd_routing.eligibility(status,mode)
    owners={p:lease.get("routes",{}).get(p,"A" if mode=="a-only" else "B")
            for p in lease["community"]}
    for side in sorted(set(owners.values())):
        sources[side]={}
        for op in COMMUNITY:
            clock=(by_side or {}).get(side,earliest) if mode=="alternate" else earliest
            periods=[("interval",clock[op])]
            blocked=None
            hold=route_holds[side]
            if hold:
                if hold[1]:
                    periods.append((hold[0],dt.datetime.fromisoformat(hold[1]).timestamp()))
                else:
                    blocked=hold[0]
            # A challenge can hide a later independent budget reset in eligibility().
            cap=phd_routing.limits(status,mode)[side]
            if cap["remaining"]<=0 and not blocked:
                if cap.get("retry_at"):
                    periods.append(("local_budget",dt.datetime.fromisoformat(cap["retry_at"]).timestamp()))
                else:
                    blocked="local_budget"
            if state.get("public_only") or state.get("blocked") or lease.get("halt"):
                blocked="stopped"
            elif (len(live)>=lease["limit"] or
                  sum(r["op"]==op for r in live)>=lease["caps"][op]):
                blocked="batch_cap"
            elif (op=="search" and lease.get("search_per_side") and
                  sum(r["op"]==op and r.get("side") in (side,None) for r in live)>=lease["search_per_side"]):
                blocked="account_batch_cap"
            sources[side][op]=window(now,end,periods,blocked)
    return dict(as_of=iso(now),expires_at=iso(end),sources=sources,owners=owners)


def evidence_state(cm,records,name,slot,follow):
    pages=[]
    facts=cm.material(records,name,public_key=phd_depth.public_key,web_bodies=pages)
    material=phd_quality.compare(pages)
    keys=facts["keys"]
    docs=list(facts["web"].values())
    details=list(facts["details"].values())
    named=[key for key,hit,full,n in details if hit and full and n==slot]
    angles=phd_depth.search_keys(records)
    sufficient_search=len(angles)>=2
    mirrors=any(p["kind"]=="overlap" for p in material["pairs"])
    sufficient_web=material["bodies"]>=2 and not (material["bodies"]==2 and mirrors)
    progress=phd_depth.correction_status(records,follow,[d[1] for d in docs])
    if follow and follow["kind"]=="source" and follow.get("origin")!="quality_v1":
        progress["source"] |= any(d[3]>follow["last"] for d in docs)
    fresh=all(progress.values())
    need_web=not docs or (not named and (not sufficient_web or not progress.get("source",True)))
    need_search=not named and (not sufficient_search or not progress.get("search",True))
    blocked=phd_depth.blocked_review(records,slot)
    ready=not blocked and bool(docs and (named or (sufficient_web and sufficient_search and fresh)))
    grouped=[dict(kind=p["kind"],keys=[keys[p["left"]],keys[p["right"]]]) for p in material["pairs"]]
    return dict(web_urls=len(docs),web_texts=material["bodies"],duplicates=grouped,
                correction=progress,needs_detail=not progress.get("detail",True) and not named,
                partial_web=sum(int(x[2]) for x in docs),
                angles=len(angles),current_named_details=len(named),
                incomplete_details=sum(not x[2] for x in details),
                missing=facts["missing"],unread_named_candidates=len(facts["leads"]),
                web_keys=[keys[d[0]] for d in docs[-3:]],
                detail_keys=[keys[eid] for eid in named[:2]],lead_keys=facts["leads"][:2],
                followup_met=bool(fresh or named),needs_web=need_web,needs_search=need_search,
                blocked_review=blocked,review_candidate=ready),set(facts["web"])


def options(cm,state,lease,saved,calendar,profiles):
    """Rank one next action per unsaved person. Keep complete diagnostics available."""
    people=list(dict.fromkeys(lease["web"]+lease["community"]+lease.get("review_web",[])))
    names={r[0]:r[1] for r in lease["batch"]}
    source=calendar["sources"]
    expired=dt.datetime.fromisoformat(calendar["as_of"])>=dt.datetime.fromisoformat(calendar["expires_at"])
    tasks=[]
    for i,person in enumerate(people):
        if person in saved:
            continue
        records=[r for r in state["journal"] if r["person"]==person]
        follow=lease.get("followups",{}).get(person)
        evidence,used=evidence_state(cm,records,names[person],lease["slot"],follow)
        touched=[r for r in records if r["slot"]==lease["slot"]]
        side=calendar["owners"].get(person)
        candidate=dict(person=person,side=side,evidence=evidence)
        choices=[]
        if expired:
            tasks.append(dict(candidate,actions=[],rank=[6,1,1,i]))
            continue
        if evidence["review_candidate"]:
            choices.append(dict(kind="review",op="brief"))
        if evidence["unread_named_candidates"]:
            choices.append(dict(kind="local",op="candidates"))
        web_allowed=person in lease["web"] or person in lease.get("review2",{})
        if web_allowed and (evidence["needs_web"] or person in lease["web"]):
            attempted={phd_depth.public_key(r["value"]) for r in touched
                       if r["op"] in ("open","extract")}
            links=[]
            for url in profiles.get(person,()):
                if (not isinstance(url,str) or not url.startswith(("https://","http://"))
                        or clean_url(url)!=url or search_budget.community_url(url)):
                    continue
                key=phd_depth.public_key(url)
                if key not in used|attempted and url not in links:
                    links.append(url)
            candidate["web_candidates"]=[u for u in links if public_link(u)][:6]
            links=candidate["web_candidates"]
            fetch=[op for op in ("open","extract") if source[op]["status"]=="ready"]
            discover=[op for op in ("find","tavily") if source[op]["status"]=="ready"
                      and not any(r["op"]==op for r in touched)]
            if links and fetch:
                choices.append(dict(kind="web",op=fetch[0],url=links[0],other=fetch[1:]))
            elif not links and discover and fetch:
                choices.append(dict(kind="discovery",op=discover[0],other=discover[1:]))
            elif not fetch:
                candidate["web_blocked"]={op:source[op] for op in ("open","extract")}
        if side and (evidence["unread_named_candidates"] or evidence["needs_detail"]) and source[side]["detail"]["status"]=="ready":
            choices.append(dict(kind="community",op="detail",targeted=evidence["needs_detail"]))
        if side and evidence["needs_search"] and source[side]["search"]["status"]=="ready":
            choices.append(dict(kind="community",op="search"))
        if not choices and (touched or evidence["web_texts"] or evidence["angles"]):
            choices.append(dict(kind="inspect",op="brief"))
        # Do not use future or unavailable source capacity to rank an action as ready.
        order={"review":0,"local":1,"web":2,"community":3,"discovery":4,"inspect":5}
        choices.sort(key=lambda c:order[c["kind"]])
        expected=sum([evidence["needs_web"],evidence["needs_search"],evidence["needs_detail"]])
        candidate["remaining_gaps"]=expected
        candidate["review_reasons"]=[label for label,condition in (
            ("compare_sources",evidence["duplicates"]),("unread",evidence["unread_named_candidates"]),
            ("partial_details",evidence["incomplete_details"]),("missing_archive",evidence["missing"]),
            ("followup",not evidence["followup_met"])) if condition]
        candidate.update(actions=choices,rank=[order[choices[0]["kind"]] if choices else 6,expected,
                         0 if touched else 1,0 if follow else 1,i])
        tasks.append(candidate)
    return sorted(tasks,key=lambda row:row["rank"])


def alternative(tasks, person):
    # Only bounded local work and non-XHS sources are independent of this rate gate.
    for row in tasks:
        if row["person"]==person:
            continue
        for choice in row["actions"]:
            if choice["kind"] in ("review","local","web","discovery"):
                return dict(person=row["person"],action=choice,evidence=row["evidence"])
    return None


def backfill(cm, state, ordered, items, plan, status, slot, now):
    """Consider web-only work without transferring any community requests."""
    web=web_windows(status,now,now+2700)
    if not any(web[op]["status"]=="ready" for op in ("open","extract")):
        return []
    by_person={}
    for row in state["journal"]:
        by_person.setdefault(row["person"],[]).append(row)
    selected=[]
    for row in ordered:
        person,name=row[:2]
        item=items[person]
        task=phd_depth.followup(item,person,plan)
        if item.get("review2") and not (task and task["kind"]=="source"
                                        and item["review2"]["state"]=="limited"):
            continue
        ev,_=evidence_state(cm,by_person.get(person,[]),name,slot,task)
        if ev["needs_web"]:
            selected.append(row)
        if len(selected)==3:
            break
    return selected
