"""Task routing never consumes community budget or merges policy skips with outages."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from dataclasses import replace
from psm import retrieval, research_policy as policy, search_budget


OFFICIAL = {"sichuan_talent_introduction", "state_owned_recruitment", "high_match_job_scan"}
COMMUNITY = {"xhs", "zhihu"}
WINTER = "winter_internship"


class ToolPolicyTests(unittest.TestCase):
    def setUp(self):
        api = patch("psm.zhihu_quota.fetch", side_effect=lambda names: {
            k: {"total": 1000, "used": 0, "remaining": 1000} for k in names})
        api.start()
        self.addCleanup(api.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.sqlite3"

    def begin(self, task, provider, tool, **options):
        req = dict(op="begin", task=task, provider=provider, tool=tool, **options)
        return retrieval.dispatch(req, self.db)

    def test_all_community_operations_skipped_without_creating_storage(self):
        for task in OFFICIAL:
            for provider in COMMUNITY:
                for tool in retrieval.TOOLS[provider]:
                    with self.subTest(task=task, provider=provider, tool=tool):
                        result = self.begin(task, provider, tool, tool_missing=True)
                        self.assertEqual(result, {"status":"skipped", "reason":"provider_disabled"})
        self.assertFalse(self.db.exists())

    def test_both_manual_tasks_share_all_public_reads_and_no_write_tools(self):
        for name in ("public_search_manual","phd_admissions"):
            view = retrieval.dispatch(dict(op="policy",task=name),self.db)
            self.assertEqual(view["mode"],"manual")
            self.assertEqual(set(view["tools"]),set(retrieval.TOOLS))
            for provider, tools in retrieval.TOOLS.items():
                for tool in tools:
                    expected=not (provider=="web" and tool in {"screenshot","find","click"})
                    self.assertEqual(retrieval.allowed(name, provider, tool),expected)
                    self.assertEqual(tool in view["tools"][provider],expected)
            for tool in ("post_comment_to_feed","reply_comment_in_feed","list_notifications",
                         "send_message","publish_content","get_my_profile","delete_cookies"):
                self.assertFalse(retrieval.allowed(name,"xhs",tool))
            with self.assertRaises(ValueError):
                self.begin(name,"xhs","user_profile",params={"tab":"fav"})
        self.assertFalse(self.db.exists())

    def test_independent_route_budget_and_execution_mode(self):
        original = policy.TASKS[WINTER]
        custom = replace(original, purpose="test",mode="manual",xhs_primary="A",
                         budget=replace(original.budget,xhs_limit=1))
        with patch.dict(policy.TASKS, {WINTER:custom}):
            ticket = self.begin(WINTER,"xhs","search_feeds",params={"keyword":"one"})
            self.assertEqual(ticket["instance"],"A")
            retrieval.dispatch(dict(op="end",id=ticket["id"],status="success",
                                    payload={"items":[{"title":"ok"}]}),self.db)
            self.assertEqual(self.begin(WINTER,"xhs","search_feeds",params={"keyword":"two"})["reason"],"local_budget")
            self.assertEqual(retrieval.dispatch(dict(op="watch_plan",task=WINTER),self.db)["xhs_remaining"],0)
            self.assertFalse(policy.describe(WINTER)["review_actions"])
        with patch.dict(policy.TASKS,{WINTER:replace(original,xhs_primary="B")}):
            self.assertEqual(self.begin(WINTER,"xhs","search_feeds",params={"keyword":"two"})["instance"],"B")
        self.assertTrue(retrieval.allowed(WINTER,"web","search"))

    def test_announcement_tasks_cannot_override_policy_or_direct_web_at_blocked_sites(self):
        for name in OFFICIAL:
            for tool, params in (("search",{"search_query":[{"q":"site:zhihu.com 通知"}]}),
                                 ("open",{"open":[{"ref_id":"https://www.xiaohongshu.com/explore/a"}]})):
                result = self.begin(name,"web",tool,params=params,mode="manual",access="all")
                self.assertEqual(result,{"status":"skipped","reason":"provider_disabled"})
        self.assertFalse(self.db.exists())

    def test_no_cache_delta_accounting_or_outage_participation(self):
        params = {"feed_id": "a"*24}
        ticket = self.begin(WINTER, "xhs", "get_feed_detail", params=params)
        retrieval.dispatch({"op":"end", "id":ticket["id"], "status":"success",
                            "payload":{"items":[{"title":"Demo"}],
                                       "comments":[{"id":"demo", "text":"Updated"}]}}, self.db)
        self.begin(WINTER, "zhihu", "zhihu_search", tool_missing=True)
        before = self.db.read_bytes()
        for task in OFFICIAL:
            result = self.begin(task, "xhs", "get_feed_detail", params=params, cache_only=True)
            self.assertEqual(result, {"status":"skipped","reason":"provider_disabled"})
            self.assertEqual(self.begin(task, "zhihu", "zhihu_search", tool_missing=True)["status"],
                             "skipped")
        self.assertEqual(self.db.read_bytes(), before)
        outage, = retrieval.dispatch({"op":"status"}, self.db)["outages"]
        self.assertEqual(outage["tasks"], [WINTER])

    def test_noncommunity_search_and_eligible_tasks_still_work(self):
        for task in sorted(retrieval.SCOPES):
            # New providers have query-specific validation and rate limits;
            # their task routing is exercised with a controlled clock separately.
            providers = set(retrieval.TOOLS) - set(search_budget.TOOLS) - (COMMUNITY if task in OFFICIAL else set())
            for provider in providers:
                with self.subTest(task=task, provider=provider):
                    tool = next(iter(retrieval.TOOLS[provider]))
                    gap = {"announcement_gap":"window"} if task == "hainan666" else {}
                    result = self.begin(task, provider, tool, params={"keyword":task}, **gap)
                    self.assertEqual(result["status"], "running")
                    retrieval.dispatch({"op":"end","id":result["id"],"status":"success",
                                        "payload":{"items":[{"title":"Demo"}]}}, self.db)
        with self.assertRaises(ValueError):
            self.begin("unknown", "zhihu", "zhihu_search")
        with self.assertRaises(ValueError):
            self.begin("state_owned_recruitment", "xhs", "unsupported")

    def test_manual_zhihu_cannot_spend_a_depleted_quota(self):
        with patch("psm.zhihu_quota.fetch", side_effect=lambda names: {
                k: {"total":10,"used":10,"remaining":0} for k in names}):
            for name in ("public_search_manual","phd_admissions"):
                for tool in ("zhihu_search","global_search"):
                    result=self.begin(name,"zhihu",tool,params={"query":"样例"})
                    self.assertEqual(result["reason"],"daily_quota")

    def test_air_xhs_requires_an_explicit_announcement_gap(self):
        for gap in (None, "", "routine"):
            result = self.begin("hainan666", "xhs", "search_feeds",
                                announcement_gap=gap, tool_missing=True)
            self.assertEqual(result, {"status":"skipped", "reason":"announcement_gap_required"})
        self.assertFalse(self.db.exists())
        for gap in ("availability", "rules", "window"):
            ticket = self.begin("hainan666", "xhs", "search_feeds", announcement_gap=gap,
                                params={"keyword":gap})
            self.assertEqual(ticket["status"], "running")
            retrieval.dispatch({"op":"end", "id":ticket["id"], "status":"success",
                                "payload":{"items":[{"title":"Demo"}]}}, self.db)

    def test_air_zhihu_search_works_without_an_announcement_gap(self):
        for tool in ("zhihu_search", "global_search"):
            with self.subTest(tool=tool):
                ticket = self.begin("hainan666", "zhihu", tool, params={"query":tool})
                self.assertEqual(ticket["status"], "running")
                retrieval.dispatch({"op":"end", "id":ticket["id"], "status":"success",
                                    "payload":{"items":[{"title":"Demo"}]}}, self.db)
