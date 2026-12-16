"""Exercise disclosure decisions and delivery bookkeeping with temporary ledgers only."""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from psm import retrieval


CLI = Path(__file__).resolve().parents[1] / "run_psm.py"
WINTER = "winter_internship"
BANK = "bank_and_cmb_internship"
SEARCH = {"xhs": "search_feeds", "zhihu": "zhihu_search", "web": "search",
          "firecrawl": "firecrawl_search", "bailian": "bailian_web_search"}
PUBLIC = {"items": [{"title": "示例岗位", "url": "https://example.org/jobs"}]}


class OutageTests(unittest.TestCase):
    def setUp(self):
        api = patch("psm.zhihu_quota.fetch", side_effect=lambda names: {
            k: {"total": 1000, "used": 0, "remaining": 1000} for k in names})
        api.start()
        self.addCleanup(api.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "临时 调度.sqlite3"
        self.now = dt.datetime(2026, 1, 1, 10, tzinfo=retrieval.CST)

    def advance(self, seconds=1):
        self.now += dt.timedelta(seconds=seconds)

    def request(self, op, **fields):
        return retrieval.dispatch({"op": op, **fields}, self.db, self.now)

    def begin(self, query="demo", *, provider="xhs", task=WINTER, tool=None, **fields):
        return self.request("begin", task=task, provider=provider, tool=tool or SEARCH[provider],
                            params={"keyword": query} if not tool else {}, **fields)

    def end(self, ticket, status="success", payload=None):
        self.assertEqual(ticket["status"], "running")
        req = {"id": ticket["id"], "status": status}
        if status in ("success", "partial"):
            req["payload"] = PUBLIC if payload is None else payload
        return self.request("end", **req)

    def outages(self):
        return self.request("status")["outages"]

    def single(self, state="pending"):
        events = self.outages()
        self.assertEqual(len(events), 1, events)
        row = events[0]
        self.assertIsInstance(row["id"], str)
        self.assertTrue(row["id"])
        self.assertEqual(row["state"], state)
        self.assertIsInstance(row["tasks"], list)
        return row

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(CLI), "outages", "--db", str(self.db), *args],
            capture_output=True, encoding="utf8", timeout=30,
        )

    def command(self, *args, expected=0):
        result = self.cli(*args)
        self.assertEqual(result.returncode, expected, (args, result.stdout, result.stderr))
        return result.stdout

    def pending(self):
        rows = json.loads(self.command("pending"))
        self.assertIsInstance(rows, list)
        return [row["id"] for row in rows]

    def test_service_faults_are_immediate_and_independent_without_business_alerts(self):
        reasons = {"xhs": "verification", "zhihu": "login",
                   "firecrawl": "quota", "bailian": "restricted"}
        for provider, reason in reasons.items():
            self.end(self.begin(provider=provider), reason)
        events = self.outages()
        self.assertEqual(len(events), len(reasons))
        self.assertEqual({e["provider"]: e["reason"] for e in events}, reasons)
        self.assertCountEqual(self.pending(), [e["id"] for e in events])
        self.assertCountEqual([e["id"] for e in json.loads(self.command("list"))],
                              [e["id"] for e in events])

    def test_missing_tool_is_visible_despite_fresh_cache_and_cannot_go_live(self):
        self.end(self.begin(provider="zhihu"))
        self.advance()
        hit = self.begin(provider="zhihu", tool_missing=True)
        self.assertEqual(hit["status"], "cache")
        first = self.single()
        self.assertEqual((first["provider"], first["reason"]), ("zhihu", "tool_unavailable"))
        self.advance()
        miss = self.begin("other", provider="zhihu", task=BANK, tool_missing=True)
        self.assertEqual(miss["status"], "blocked")
        row = self.single()
        self.assertEqual(row["id"], first["id"])
        self.assertCountEqual(row["tasks"], [WINTER, BANK])
        self.assertIsNone(row["recovered_at"])
        self.assertEqual(self.request("status")["inflight"], 0)

    def test_upgrade_imports_active_manual_pause_once_and_ignores_resolved_history(self):
        self.end(self.begin(), "login")
        self.end(self.begin(provider="zhihu"), "login")
        self.request("resume", provider="zhihu", confirmed=True)
        # Strip only the new tables in a disposable test database to simulate the old schema.
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("DROP TABLE outage_tools; DROP TABLE outages;")
        uid, = self.pending()
        self.assertEqual(self.pending(), [uid])
        self.assertEqual(self.single()["provider"], "xhs")
        self.assertEqual(self.single()["opened_at"], self.now.isoformat())

    def test_two_missing_capabilities_share_an_episode_and_must_both_recover(self):
        self.begin(provider="zhihu", tool_missing=True)
        self.begin(provider="zhihu", task=BANK, tool="global_search", tool_missing=True)
        row = self.single()
        self.assertCountEqual(row["tools"], ["zhihu_search", "global_search"])
        self.advance()
        self.end(self.begin(provider="zhihu"))
        self.assertIsNone(self.single()["recovered_at"])
        self.advance()
        self.end(self.begin(provider="zhihu", tool="global_search"))
        self.assertTrue(self.single()["recovered_at"])
        self.assertEqual(self.pending(), [row["id"]])

    def test_busy_budget_and_intentional_cache_only_do_not_report_a_failure(self):
        self.assertEqual(self.begin(cache_only=True)["status"], "blocked")
        first = self.begin()
        self.assertEqual(self.begin("other", task=BANK)["status"], "busy")
        self.end(first)
        for i in range(retrieval.XHS_TASK_LIMIT - 1):
            self.end(self.begin(str(i)))
        self.assertEqual(self.begin("over")["reason"], "local_budget")
        self.assertEqual(self.outages(), [])

    def test_transient_failures_must_be_consecutive_across_tasks(self):
        for provider, reason in (("xhs", "timeout"), ("zhihu", "error"), ("web", "unknown")):
            with self.subTest(provider=provider):
                self.end(self.begin(provider=provider), reason)
                self.advance(61)
                self.end(self.begin("healthy", provider=provider))
                self.advance()
                self.end(self.begin(provider=provider), reason)
                self.assertNotIn(provider, {e["provider"] for e in self.outages()})
                self.assertEqual(self.begin(provider=provider, task=BANK)["status"], "blocked")
                self.assertNotIn(provider, {e["provider"] for e in self.outages()})
                self.advance(61)
                self.end(self.begin(provider=provider, task=BANK), reason)
                self.assertEqual([e["reason"] for e in self.outages() if e["provider"] == provider],
                                 [reason])

    def test_crashed_workers_are_counted_only_when_their_leases_expire(self):
        for attempt in range(2):
            self.assertEqual(self.begin()["status"], "running")
            self.assertEqual(self.outages(), [])
            self.advance(retrieval.LEASE + 1)
            self.assertEqual(self.begin()["status"], "blocked")
            if not attempt:
                self.assertEqual(self.outages(), [])
                self.advance(61)
        self.assertEqual(self.single()["reason"], "unknown")

    def test_claim_is_atomic_and_ambiguous_delivery_is_not_retried(self):
        self.end(self.begin(), "login")
        uid = self.single()["id"]
        barrier = threading.Barrier(2)

        def claim():
            barrier.wait(timeout=10)
            return self.cli("claim", uid)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(claim) for _ in range(2)]
            self.assertCountEqual([future.result().returncode for future in results], [0, 1])
        self.assertEqual(self.single("claimed")["id"], uid)
        self.command("uncertain", uid)
        self.advance(2 * 86400)
        self.assertEqual(self.begin(task=BANK)["status"], "blocked")
        self.assertEqual(self.single("uncertain")["id"], uid)
        self.assertEqual(self.pending(), [])
        self.command("claim", uid, expected=1)
        for _ in range(2):
            self.command("ack", uid, "--receipt", "demo-1")
        self.command("ack", uid, "--receipt", "demo-2", expected=1)
        self.assertEqual(self.single("acknowledged")["id"], uid)
        self.assertEqual(self.pending(), [])

    def test_only_live_usable_search_recovers_and_rearms_the_next_notification(self):
        self.end(self.begin("cached"))
        self.advance()
        self.end(self.begin(), "login")
        uid = self.single()["id"]
        self.command("claim", uid)
        self.command("ack", uid, "--receipt", "demo-first")
        self.advance()
        self.request("resume", provider="xhs", confirmed=True)
        self.assertEqual(self.begin("cached")["status"], "cache")
        self.end(self.begin(provider="web"))
        self.end(self.begin(tool="check_login_status"), payload={})
        self.end(self.begin("empty"), payload={"items": []})
        self.end(self.begin("incomplete"), "partial")
        self.assertIsNone(self.single("acknowledged")["recovered_at"])
        self.advance()
        self.end(self.begin("still-down", task=BANK), "verification")
        self.assertEqual(self.single("acknowledged")["id"], uid)
        self.assertEqual(self.pending(), [])
        self.advance(1800)
        self.end(self.begin("restored", task=BANK))
        self.assertEqual(self.outages(), [])
        self.advance()
        self.end(self.begin("new", task=BANK), "verification")
        new = self.single()
        self.assertNotEqual(new["id"], uid)
        self.assertEqual(self.pending(), [new["id"]])

    def test_restricted_retries_share_one_receipt_until_confirmed_recovery(self):
        self.end(self.begin(), "verification")
        uid = self.single()["id"]
        self.command("claim", uid)
        self.command("ack", uid, "--receipt", "demo-cooldown")
        self.advance(1799)
        self.assertEqual(self.begin(task=BANK)["status"], "blocked")
        self.advance()
        self.assertEqual(self.begin(tool="check_login_status")["status"], "blocked")
        self.assertIsNone(self.single("acknowledged")["recovered_at"])
        self.end(self.begin(task=BANK), "restricted")
        event = self.single("acknowledged")
        self.assertEqual(event["id"], uid)
        self.assertCountEqual(event["tasks"], [BANK, WINTER])
        self.assertEqual(self.pending(), [])
        self.advance(3599)
        self.assertEqual(self.begin()["status"], "blocked")
        self.advance()
        self.end(self.begin("valid"))
        self.assertEqual(self.outages(), [])
        self.advance()
        self.end(self.begin("another", task=BANK), "restricted")
        new = self.single()
        self.assertNotEqual(new["id"], uid)
        self.assertEqual(self.pending(), [new["id"]])
        self.assertEqual(self.request("status")["circuits"][0]["until_ts"], self.now.timestamp() + 1800)

    def test_late_success_and_another_tool_do_not_close_an_outage(self):
        old = self.begin("old", provider="zhihu")
        self.advance()
        self.end(self.begin(provider="zhihu"), "restricted")
        uid = self.single()["id"]
        self.advance()
        self.end(old)
        self.assertIsNone(self.single()["recovered_at"])
        self.assertEqual(self.begin("during-cooldown", provider="zhihu")["status"], "blocked")
        self.advance(1799)
        self.end(self.begin(provider="zhihu", tool="global_search"))
        self.assertIsNone(self.single()["recovered_at"])
        self.assertEqual(self.request("status")["circuits"][0]["reason"], "restricted")
        self.end(self.begin("no-items", provider="zhihu"), payload={"items":[]})
        self.end(self.begin("incomplete", provider="zhihu"), "partial")
        self.assertFalse(self.request("status")["circuits"][0]["active"])
        self.assertIsNone(self.single()["recovered_at"])
        self.advance()
        self.end(self.begin("new", provider="zhihu"))
        self.assertEqual(self.request("status")["circuits"], [])
        # A recovery that preceded delivery must not erase the pending disclosure.
        row = self.single()
        self.assertEqual(row["id"], uid)
        self.assertTrue(row["recovered_at"])
        self.assertEqual(self.pending(), [uid])
        self.command("claim", uid)
        self.command("ack", uid, "--receipt", "demo-recovered")
        self.assertEqual(self.outages(), [])


if __name__ == "__main__":
    unittest.main()
