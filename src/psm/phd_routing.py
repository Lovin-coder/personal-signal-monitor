"""Plan independent PhD cases. Only retrieval can actually admit a request."""
from datetime import datetime
from . import xhs_routes

SIDES = ("A", "B")
LOCAL_HOLDS = {"verification", "login"}
SHARED_HOLDS = xhs_routes.SHARED


def limits(status, mode="primary"):
    budget=status["xhs_budget"]
    normal=budget["task_by_instance"]["phd_admissions"]
    return budget.get("phd_alternate",normal) if mode=="alternate" else normal


def eligibility(status, mode="alternate"):
    """The dedicated alternate relay calls this directly. State-based callers pass their mode."""
    budget=status["xhs_budget"]
    caps={**budget["task_by_instance"],"phd_admissions":limits(status,mode)}
    return xhs_routes.eligibility(dict(status,xhs_budget=dict(budget,task_by_instance=caps)), "phd_admissions")


def owners(state):
    """Preserve partial work and challenged cases, including older single-mode batches."""
    result = dict(state.get("account_assignments", {}))
    for row in state.get("journal", []):
        if row["op"] not in ("search", "brief", "detail"):
            continue
        side = row.get("instance") or row.get("assigned_account")
        if side not in SIDES:
            continue
        if row.get("status") in LOCAL_HOLDS or row.get("reason") in LOCAL_HOLDS:
            result[row["person"]] = side
        elif row.get("status") in ("success", "partial"):
            result.setdefault(row["person"], side)
    return result


def partition(state, people, status):
    """Do not transfer assigned cases. Unstarted cases bind on their first attempt."""
    holds, bound = eligibility(status,state.get("account_mode","primary")), owners(state)
    first = state.get("next_account", "A")
    routes, deferred = {}, {}
    for person in people:
        fixed = bound.get(person)
        choices = (fixed,) if fixed else (first, "B" if first == "A" else "A")
        chosen = next((s for s in choices if holds[s] is None), None)
        if chosen:
            routes[person] = chosen
            first = "A" if chosen == "B" else "B"
        else:
            deferred.update({s: holds[s] for s in choices})
    times = [retry for reason, retry in deferred.values() if retry]
    retry = min(times, key=lambda x: datetime.fromisoformat(x).timestamp()) if times else None
    return routes, deferred, retry
