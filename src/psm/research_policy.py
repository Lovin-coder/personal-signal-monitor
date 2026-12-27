"""Trusted local bindings. A request selects a task, never its grants or account."""
from dataclasses import dataclass

from . import search_budget, xhs_config

XHS = xhs_config.CONFIG
CACHE = XHS['cache_seconds']


# TTL in seconds. Only public reads and diagnostics belong in this registry.
READ_TOOLS = {
    "xhs": {"search_feeds": CACHE["search"], "get_feed_detail": CACHE["detail"], "check_login_status": 180, "user_profile": CACHE["profile"]},
    "zhihu": {"zhihu_search": 3600, "global_search": 3600, "zhihu_connection_status": 900},
    "bailian": {"bailian_web_search": 3600, "bailian_websearch_connection_status": 900},
    "firecrawl": {"firecrawl_search": 3600, "firecrawl_scrape": 3600, "firecrawl_credit_usage": 300},
    "web": {"search": 1200, "open": 1800, "find": 1800, "click": 1800, "screenshot": 1800},
} | search_budget.TOOLS
COMMUNITY = frozenset({"xhs", "zhihu"})
AIR_GAPS = frozenset({"window", "availability", "rules"})
MANUAL_SEARCH_TASK = "public_search_manual"
EVIDENCE_WEB = {"find": ("baidu", "baidu_web_search"), "open": ("baidu_fetch", "baidu_web_fetch"),
                "tavily": ("tavily", "tavily_search"), "extract": ("tavily", "tavily_extract")}
EVIDENCE_OPS = {**EVIDENCE_WEB, "search": ("xhs", "search_feeds"), "detail": ("xhs", "get_feed_detail")}

# Binding support does not grant a provider or change a budget.
PERIODIC_TASKS = frozenset({"state_owned_recruitment", "high_match_job_scan",
    "bank_and_cmb_internship", "winter_internship", "interview_inbox"})
WEB_FOLLOWUPS = {"find","click","screenshot"}
PERIODIC_SOURCES = {**{("web",t):"web" for t in sorted(WEB_FOLLOWUPS)},("web","search"):"search", ("web","open"):"web",
                    ("firecrawl","firecrawl_search"):"search", ("firecrawl","firecrawl_scrape"):"web"}


SEARCH_PAIRS = frozenset({("bailian","bailian_web_search"),("zhihu","zhihu_search"),("zhihu","global_search")})
SEARCH_TASKS = PERIODIC_TASKS | {"sichuan_talent_introduction"}

def bound_search(task,provider,tool):
    return task in SEARCH_TASKS and (provider,tool) in SEARCH_PAIRS and allowed(task,provider,tool)

def periodic_source(task,provider,tool):
    if bound_search(task,provider,tool):
        return "search"
    return PERIODIC_SOURCES.get((provider,tool)) if task in SEARCH_TASKS and allowed(task,provider,tool) else None


@dataclass(frozen=True)
class Access:
    providers: frozenset[str]
    xhs_gaps: frozenset[str] = frozenset()

    def permits(self, provider, tool):
        return provider in self.providers and tool in READ_TOOLS.get(provider, {})


@dataclass(frozen=True)
class Budget:
    # Task limits can be tightened without changing the shared account limits.
    xhs_limit: int
    firecrawl_searches: int = 1
    firecrawl_pages: int = 2


@dataclass(frozen=True)
class Task:
    purpose: str
    mode: str
    access: Access
    budget: Budget
    xhs_primary: str
    review_actions: bool = False


PUBLIC = Access(frozenset(READ_TOOLS))
OFFICIAL = Access(PUBLIC.providers - COMMUNITY)
FLIGHT = Access(PUBLIC.providers, AIR_GAPS)
SHARED = Budget(0)
XHS_WINDOW = XHS["window_seconds"]
XHS_SHARED_LIMIT = XHS["global_limit"]
XHS_INSTANCE_LIMIT = XHS["instance_limit"]

# Keep the existing identifiers for cache consumers, audits, and subscriptions.
TASKS = {
    MANUAL_SEARCH_TASK: Task("public", "manual", PUBLIC, Budget(XHS["task_limits"]["public_search_manual"]), "B", True),
    "phd_admissions": Task("admissions", "manual", PUBLIC, Budget(XHS["task_limits"]["phd_admissions"]), "B", True),
    "winter_internship": Task("internship", "scheduled", PUBLIC, Budget(XHS["task_limits"]["winter_internship"]), "A"),
    "bank_and_cmb_internship": Task("bank_progress", "scheduled", PUBLIC, Budget(XHS["task_limits"]["bank_and_cmb_internship"]), "A"),
    "interview_inbox": Task("interview_research", "scheduled", PUBLIC, Budget(XHS["task_limits"]["interview_inbox"]), "A"),
    "hainan666": Task("flight", "scheduled", FLIGHT, Budget(XHS["task_limits"]["hainan666"]), "A"),
    "sichuan_talent_introduction": Task("talent", "scheduled", OFFICIAL, SHARED, "A"),
    "state_owned_recruitment": Task("recruitment", "scheduled", OFFICIAL, SHARED, "A"),
    "high_match_job_scan": Task("matching", "scheduled", OFFICIAL, SHARED, "A"),
}


def allowed(task, provider, tool):
    if provider=="web" and tool in WEB_FOLLOWUPS and task not in SEARCH_TASKS:return False
    policy = TASKS.get(task)
    return bool(policy and policy.access.permits(provider, tool))


def skip_reason(task, provider, tool, params, gap):
    access = TASKS[task].access
    if not allowed(task,provider,tool):
        return "provider_disabled"
    if provider == "xhs" and access.xhs_gaps and gap not in access.xhs_gaps:
        return "announcement_gap_required"
    if COMMUNITY.isdisjoint(access.providers):
        if provider in search_budget.TOOLS:
            search_budget.cost(provider, tool, params)
        if search_budget.community_requested(params):
            return "provider_disabled"
        if provider == "web":
            if search_budget.community_url(params.get("target","")):return "provider_disabled"
            for kind in ("search_query", "open", "find"):
                for row in params.get(kind, []) or []:
                    if isinstance(row, dict) and search_budget.community_requested({
                        "query": row.get("q", ""), "url": row.get("ref_id", ""),
                        "include_domains": row.get("domains") or [],
                    }):
                        return "provider_disabled"
    return None


def execution_mode(task):
    """Trigger type and execution strategy are separate. Neither grants additional tools."""
    if task == "phd_admissions":
        return "batch"
    return "periodic" if TASKS[task].mode == "scheduled" else "single"


def describe(task):
    p = TASKS[task]
    mode = execution_mode(task)
    return dict(task=task, purpose=p.purpose, mode=p.mode, xhs_primary=p.xhs_primary,
                research=dict(mode=mode, entry="leased_runner" if mode=="batch" else "researchFor",
                              operations=[] if mode=="batch" else
                              [op for op,pair in EVIDENCE_OPS.items() if p.access.permits(*pair)]
                              + (["web_find","web_click","pdf_page","image","document"] if task in SEARCH_TASKS else [])
                              + (["profile"] if task in PERIODIC_TASKS and allowed(task,"xhs","user_profile") else [])),
                bound_sources=[list(pair) for pair in PERIODIC_SOURCES if periodic_source(task,*pair)],
                bound_search=[list(pair) for pair in sorted(SEARCH_PAIRS) if bound_search(task,*pair)],
                tools={k: [t for t in v if allowed(task,k,t)] for k, v in READ_TOOLS.items() if k in p.access.providers},
                xhs_gaps=sorted(p.access.xhs_gaps), review_actions=p.review_actions,
                budget=dict(xhs_task_limit=p.budget.xhs_limit, xhs_shared_limit=XHS_SHARED_LIMIT,
                            xhs_window=XHS_WINDOW, xhs_instance_limit=XHS_INSTANCE_LIMIT,
                            xhs_config_error=xhs_config.ERROR, xhs_comments=XHS["comments"],
                            xhs_queue=XHS["queue"], xhs_concurrency=XHS["global_concurrency"],
                            daily=search_budget.DAILY, monthly=search_budget.MONTHLY,
                            firecrawl_searches=p.budget.firecrawl_searches, firecrawl_pages=p.budget.firecrawl_pages))
