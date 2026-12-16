"""Task routing never consumes community budget or merges policy skips with outages."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from psm import retrieval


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
            providers = set(retrieval.TOOLS) - (COMMUNITY if task in OFFICIAL else set())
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

    def test_air_community_use_requires_an_explicit_announcement_gap(self):
        for gap in (None, "", "routine"):
            for provider in COMMUNITY:
                result = self.begin("hainan666", provider, next(iter(retrieval.TOOLS[provider])),
                                    announcement_gap=gap, tool_missing=True)
                self.assertEqual(result, {"status":"skipped", "reason":"announcement_gap_required"})
        self.assertFalse(self.db.exists())
        for gap in ("availability", "rules", "window"):
            ticket = self.begin("hainan666", "xhs", "search_feeds", announcement_gap=gap,
                                params={"keyword":gap})
            self.assertEqual(ticket["status"], "running")
            retrieval.dispatch({"op":"end", "id":ticket["id"], "status":"success",
                                "payload":{"items":[{"title":"Demo"}]}}, self.db)
