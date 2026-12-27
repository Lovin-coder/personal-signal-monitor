"""Separate the first-pass search ledger from mentor-level evidence review."""
from collections import Counter
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

FINAL = ("direct", "limited")
FIELDS = ("identity", "training", "graduation", "industry", "outcome", "gap")


def followup(item, person, plan):
    """Bind corrections to a specific adjudication. Never reopen a later conclusion."""
    original=(plan or {}).get("followups",{}).get(person)
    review=item.get("review2",{})
    if original and (review.get("state")=="retry" or
                     (review.get("state")=="limited" and review.get("last")==original["last"])):
        return original
    return None


def pending(item,person=None,plan=None):
    return item.get("review2", {}).get("state") not in FINAL or bool(followup(item,person,plan))


def summary(items,plan=None):
    counts = Counter("retry" if followup(x,p,plan) else x.get("review2", {}).get("state", "new")
                     for p,x in items.items())
    return {k:counts[k] for k in ("new","retry","direct","limited")}


def priority(person, item, plan):
    task=followup(item,person,plan)
    if task and item["review2"]["state"]=="limited":
        return (-1,task.get("rank",1))
    # After the first corrective attempt, rotate normally instead of starving the queue.
    return (item.get("review2",{}).get("last",0), plan["priority"].get(person,2))


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def term_key(term):
    return tuple(sorted(set(re.findall(r"\w+",unicodedata.normalize("NFKC",term).casefold()))))


def search_keys(records):
    return {term_key(r["value"]) for r in records if r["op"]=="search" and
            r["status"] in ("success","cache") and r.get("ids")} - {()}


def public_key(url):
    parts=urlsplit(url)
    return urlunsplit(("",parts.netloc.lower(),parts.path.rstrip("/"),parts.query,""))


def correction_status(records,task,urls):
    """A rescan must address the bound gap, even on a later retry."""
    if not task:
        return {}
    cutoff=task["last"]
    before=[r for r in records if r["slot"]<=cutoff]
    after=[r for r in records if r["slot"]>cutoff]
    old={public_key(u) for u in task.get("previous_web",())}
    result={}
    for kind in task.get("required",[task["kind"]]):
        if kind=="search":
            result[kind]=bool(search_keys(after)-search_keys(before))
        elif kind=="detail":
            result[kind]=any(r["op"]=="detail" and r.get("value")==task["note"]
                and r["status"] in ("success","cache","partial") and r.get("ids")
                and ((r.get("coverage") or {}).get("complete") or
                     ((r.get("coverage") or {}).get("total") or 0)>task["visible"]) for r in after)
        elif kind=="source":
            result[kind]=any(public_key(u) not in old for u in urls)
        else:
            raise ValueError("unknown correction kind")
    return result


def check_limited(item, facts, public, records, name, policy):
    read={eid for r in records if r["op"]=="detail" and r["status"] in ("success","cache","partial")
          for eid in r.get("ids",[])}
    named=any(p["coverage"]["kind"]=="detail" and p["evidence_id"] in read
              and name and name in p["quote"] for p in facts)
    if not named:
        require(len(search_keys(records))>=2,"need two distinct search angles or retry")
        require(len({public_key(u) for u in public})>=2,"need two distinct public texts or retry")
        if policy.get("material") is not None:
            mat=policy["material"]
            require(mat["bodies"]>=2,"need distinct web bodies, duplicate URLs or mirrors cannot corroborate")
            if mat["bodies"]==2 and any(x["kind"]=="overlap" for x in mat["pairs"]):
                require(False,"same-host near copies: cite another source, named detail or retry")
    # A full result for someone else never substitutes for an outstanding search.
    task=policy.get("followup")
    if task:
        before=[r for r in records if r["slot"]<=task["last"]]
        after=[r for r in records if r["slot"]>task["last"]]
        successful={eid for r in after if r["status"] in ("success","cache","partial")
                    and r["op"] in ("detail","open","extract") for eid in r.get("ids",[])}
        targeted=any(p["coverage"]["kind"]=="detail" and p["evidence_id"] in successful
                     and name in p["quote"] and not p["coverage"]["partial"] for p in facts)
        if task.get("origin")=="quality_v1":
            done=correction_status(records,task,public)
            if "detail" in done:
                valid={eid for r in after if r["op"]=="detail" and r.get("value")==task["note"]
                       and r["status"] in ("success","partial","cache") and
                       ((r.get("coverage") or {}).get("complete") or
                        ((r.get("coverage") or {}).get("total") or 0)>task["visible"]) for eid in r["ids"]}
                done["detail"]=done["detail"] and any(p["evidence_id"] in valid and
                    p["coverage"]["kind"]=="detail" and name in p["quote"] for p in facts)
            require(targeted or all(done.values()),"incomplete evidence followup: retry")
        elif task["kind"]=="search":
            require(targeted or search_keys(after)-search_keys(before),"new targeted query or retry")
        else:
            require(targeted or any(p["coverage"]["kind"]=="web" and p["field"]=="text" and
                    p["url"] in public and (p["evidence_id"] in successful or
                    public_key(p["url"]) not in {public_key(url) for url in task["previous_web"]})
                    for p in facts),"need source followup or retry")
    if re.search(r"未继续发出|未继续站内|暂无法补新词|需下轮补查|待重取核实|需重取原文|需冷却后补查|需等验证冷却|额度已用完.{0,8}未新增",
                 item["review2"]["gap"]):
        raise ValueError("pending evidence must remain retry")


def blocked_review(records,slot):
    """Keep planning and final adjudication aligned on temporary failures."""
    return any(r.get("status") in ("verification","login","quota","restricted","timeout","unknown","error")
               or r.get("reason") in ("verification","login","quota","restricted")
               for r in records if r["slot"]==slot)


def validate(review, item, proofs, records, slot, name, policy=None):
    require(isinstance(review,dict) and review.get("state") in (*FINAL,"retry"),"missing review2")
    status=review["state"]
    require(set(review)=={"state",*FIELDS},"unexpected review2 fields")
    require(all(isinstance(review[k],str) and 0<len(review[k].strip())<=420 for k in FIELDS),
            "missing review2 rationale")
    require(item["checked"]==(status=="direct"),"review2 verdict mismatch")
    if status=="retry":
        return
    linked={e["url"] for e in item.get("evidence",[])}
    facts=[p for p in proofs if p["url"] in linked and p["field"]!="title" and
           p["coverage"]["kind"] in ("detail","web") and p["quote"].strip()]
    require(facts,"review2 needs cited full-text evidence")
    public={p["url"] for p in facts if p["coverage"]["kind"]=="web" and
            p["field"]=="text" and p["url"] in item["web"]}
    require(public,"review2 needs a public web excerpt")
    current=[r for r in records if r["slot"]==slot]
    require(not blocked_review(current,slot),"blocked work remains retry")
    if status=="direct":
        require(item.get("basis") in ("deep","verified_cache"),"search alone is not mentor depth")
        full={eid for r in current if r.get("op")=="detail" and r.get("coverage",{}).get("complete")
              and r["status"] in ("success","cache") for eid in r["ids"]}
        require(any(p["evidence_id"] in full and p["coverage"]["kind"]=="detail"
                    and not p["coverage"]["partial"] and name in p["quote"] for p in facts),
                "complete detail needs mentor name in original or comment")
    else:
        require(not item.get("score"),"limited evidence cannot change scores")
        if policy is not None:
            check_limited(item,facts,public,records,name,policy)
        else:
            attempts={r["value"] for r in records if r["op"]=="search" and
                      r["status"] in ("success","cache") and r.get("ids")}
            require(any(p["coverage"]["kind"]=="detail" for p in facts) or
                    (len(attempts)>=2 and len(public)>=2),"limited review needs corroboration")


def save(item, submission, slot, policy=None):
    rv=dict(submission["review2"],last=slot)
    if policy is not None:
        if policy.get("followup") and item.get("review2",{}).get("state")=="limited":
            item.setdefault("review2Archive",[]).append(dict(review=item["review2"],xhs=item.get("xhs","")))
        rv["station"]=policy["station"]
    item["review2"]=rv
    if "priorReviewText" not in item:
        item["priorReviewText"]=item.get("xhs","")
    labels={"direct":"具名原帖与网页均有依据","limited":"公开渠道有局限，结论待核","retry":"尚待补查"}
    parts=[item["priorReviewText"],"第二阶段 · "+labels[rv["state"]],submission["xhs"]]
    if "station" in rv:
        parts.insert(2,"站内核验 · "+rv["station"])
    parts += [title+" · "+rv[k] for title,k in zip(
        ("归属","带教","毕业","实习","去向","缺口"),FIELDS)]
    item["xhs"]="\n".join(filter(None,parts))
