"""Exercise the research scheduler with disposable ledgers and synthetic data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from psm import retrieval as gate


BANK = "bank_and_cmb_internship"
WINTER = "winter_internship"
NOTE = "ab192487000000000201e400"
SEARCH = {"keyword": "成都  算法", "filters": {"sort": "新", "days": 7}}
DOC = {"id": NOTE, "title": "公开样本"}
PARENT = {"id": "c1", "text": "两个月可以吗"}
CHILD = {"id": "c2", "parent_id": "c1", "text": "可以"}


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        api = patch("psm.zhihu_quota.fetch", side_effect=lambda names: {
            k: {"total": 1000, "used": 0, "remaining": 1000} for k in names})
        api.start()
        self.addCleanup(api.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "临时 检索.sqlite3"
        self.clock = dt.datetime(2026, 12, 16, 10, tzinfo=gate.CST)

    def move(self, seconds):
        self.clock += dt.timedelta(seconds=seconds)

    def request(self, op, **kwargs):
        return gate.dispatch({"op": op, **kwargs}, self.db, self.clock)

    def begin(self, task=BANK, params=None, provider="xhs", tool="search_feeds", **kwargs):
        return self.request("begin", task=task, provider=provider, tool=tool,
                            params=SEARCH if params is None else params, **kwargs)

    def detail(self, task=BANK, deep=False):
        return self.begin(task, {"feed_id": NOTE, "load_all_comments": deep}, tool="get_feed_detail")

    def end(self, call, status="success", **kwargs):
        return self.request("end", id=call["id"], status=status, **kwargs)

    def complete(self, call, *comments):
        return self.end(call, payload={"items": [DOC], "comments": list(comments)})

    def test_concurrent_lock_and_duplicate_calls(self):
        self.request("status")
        go = threading.Barrier(2)

        def acquire(task):
            go.wait(timeout=5)
            return self.begin(task)

        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = list(pool.map(acquire, (BANK, WINTER)))
        self.assertCountEqual([c["status"] for c in calls], ["running", "busy"])
        self.assertEqual(self.detail()["status"], "busy")
        self.assertEqual(self.begin(params={"keyword": "不同请求"})["status"], "busy")
        external = self.begin(provider="zhihu", tool="zhihu_search")
        self.assertEqual(external["status"], "running")
        self.assertEqual(self.begin(WINTER, provider="zhihu", tool="zhihu_search")["status"], "busy")
        self.assertEqual(self.request("status")["inflight"], 2)
        self.complete(external)
        live = next(c for c in calls if c["status"] == "running")
        self.complete(live)
        with self.assertRaises(ValueError):
            self.complete(live)
        self.assertEqual(self.begin()["origin"], live["id"])

    def test_cross_task_ttl_normalization_and_stale(self):
        first = self.begin()
        self.complete(first)
        same = {"filters": {"days": 7, "sort": "新"}, "keyword": " 成都　算法 "}
        ttl = gate.TOOLS["xhs"]["search_feeds"]
        self.move(ttl - 1)
        replay = self.begin(WINTER, same)
        self.assertEqual(replay["status"], "cache")
        self.assertEqual(replay["origin"], first["id"])
        self.assertEqual(replay["payload"]["items"][0]["title"], DOC["title"])
        self.move(1)
        live = self.begin(WINTER, same)
        self.assertEqual(live["status"], "running")
        stale = self.begin()
        self.assertEqual((stale["status"], stale["reason"]), ("stale", "in_flight"))
        self.assertNotIn("delta", stale)
        self.end(live, "timeout")
        self.assertEqual(self.begin()["status"], "stale")
        self.move(24 * 3600)
        cache_miss = self.begin(cache_only=True)
        self.assertEqual(cache_miss["status"], "blocked")
        self.assertNotIn("payload", cache_miss)
        self.assertEqual(self.begin()["status"], "running")

    def test_partial_refresh_and_per_task_reply_cursors(self):
        baseline = self.complete(self.detail(deep=True), PARENT, CHILD)
        self.assertEqual(baseline["delta"]["new"], ["c1", "c2"])
        for task in (WINTER, BANK):
            replay = self.detail(task, deep=True)
            self.assertEqual(replay["status"], "cache")
            self.assertEqual(replay["delta"]["new"], ["c1", "c2"] if task == WINTER else [])
        partial = self.end(self.detail(), "partial", payload={"items": [DOC], "comments": [PARENT]})
        self.assertTrue(partial["payload"]["partial"])
        self.assertEqual(partial["delta"], {"new": [], "edited": [], "unchanged": 1})
        self.assertEqual(self.request("status")["comment_ids"], 2)
        self.move(301)
        edited = dict(CHILD, text="改为三个月")
        changed = self.complete(self.detail(), PARENT, edited)
        self.assertEqual(changed["delta"], {"new": [], "edited": ["c2"], "unchanged": 1})
        old_variant = self.detail(WINTER, deep=True)
        self.assertEqual(old_variant["status"], "cache")
        self.assertEqual(old_variant["delta"]["edited"], [])
        self.assertEqual(self.detail(WINTER)["delta"]["edited"], ["c2"])
        self.assertEqual(self.detail()["delta"]["unchanged"], 2)
        self.move(gate.TOOLS["xhs"]["get_feed_detail"]+1)
        returned = self.complete(self.detail(deep=True), PARENT, edited)
        self.assertEqual(returned["delta"], {"new": [], "edited": [], "unchanged": 2})

    def test_explicit_login_after_a_cooldown_still_requires_manual_resume(self):
        self.end(self.begin(), "restricted")
        self.move(1800)
        fault = self.end(self.begin(), "login")
        self.assertTrue(fault["fallback"] and fault["manual"])
        self.move(2 * 86400)
        paused = self.detail(WINTER)
        self.assertEqual((paused["status"], paused["paused"]), ("blocked", "login"))
        self.assertTrue(paused["manual"])
        self.assertIsNone(self.request("status")["circuits"][0]["until_ts"])
        with self.assertRaises(ValueError):
            self.request("resume", provider="xhs")
        req = json.dumps({"op": "resume", "confirmed": True, "provider": "xhs"})
        cli = Path(gate.__file__).resolve().parents[2] / "run_psm.py"
        check = subprocess.run([sys.executable, "-B", "-X", "utf8", str(cli),
                                "retrieval", "--db", str(self.db), "rpc"],
                               input=req, capture_output=True, encoding="utf8")
        self.assertEqual(check.returncode, 1)
        self.assertEqual(self.begin()["status"], "blocked")
        self.assertEqual(self.request("resume", provider="xhs", confirmed=True)["resumed"], 1)
        self.assertEqual(self.begin()["status"], "running")

    def test_verification_and_restriction_cooldowns_double_cap_and_reset(self):
        for reason in ("verification", "restricted"):
            with self.subTest(reason=reason):
                params = {"keyword": reason}
                ticket = self.begin(params=params)
                for minutes in (30, 60, 120, 120):
                    self.assertEqual(ticket["status"], "running")
                    self.move(2)
                    result = self.end(ticket, reason)
                    self.assertTrue(result["fallback"])
                    self.assertFalse(result.get("manual"))
                    until = self.clock.timestamp() + minutes * 60
                    self.assertEqual(self.request("status")["circuits"][0]["until_ts"], until)
                    self.move(minutes * 60 - 1)
                    paused = self.detail(WINTER)
                    self.assertEqual((paused["status"], paused["paused"]), ("blocked", reason))
                    self.assertFalse(paused["manual"])
                    self.assertTrue(self.request("status")["circuits"][0]["active"])
                    self.move(1)
                    self.assertFalse(self.request("status")["circuits"][0]["active"])
                    ticket = self.begin(WINTER, params)
                    self.assertNotIn("paused", ticket)
                    self.assertNotIn("manual", ticket)
                self.complete(ticket)
                self.assertEqual(self.request("status")["circuits"], [])

    def test_half_open_gate_admits_one_business_request_across_distinct_keys(self):
        provider = "zhihu"
        search = "zhihu_search"
        # A complete public hit is required for the long TTL. A missing URL is partial.
        self.end(self.begin(provider=provider, tool=search),payload={"items":[dict(DOC,url="https://example.org/a",summary="news")]})
        self.end(self.begin(params={"query": "restricted"}, provider=provider, tool=search), "restricted")
        self.move(1800)
        # A cache hit and an availability check cannot consume the next real attempt.
        self.assertEqual(self.begin(provider=provider, tool=search)["status"], "cache")
        diagnostic = self.begin(provider=provider, tool="zhihu_connection_status", params={})
        self.assertEqual(diagnostic["status"], "blocked")
        self.assertEqual(self.request("status")["inflight"], 0)
        ready = threading.Barrier(2)

        def acquire(task):
            ready.wait(timeout=5)
            return self.begin(task, params={"query": task}, provider=provider, tool=search)

        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = list(pool.map(acquire, (BANK, WINTER)))
        live, = [c for c in calls if c["status"] == "running"]
        other, = [c for c in calls if c["status"] != "running"]
        self.assertIn(other["status"], ("busy", "blocked"))
        self.assertEqual(self.request("status")["inflight"], 1)
        self.end(live,payload={"items":[dict(DOC,url="https://example.org/confirmed",summary="verified")]})
        # Normal per-key concurrency resumes after a successful business response.
        for query in ("first", "second"):
            ticket = self.begin(params={"query": query}, provider=provider, tool=search)
            self.assertEqual(ticket["status"], "running")

    def test_upgrade_converts_legacy_permanent_pauses_once_using_latest_failure(self):
        self.request("status")
        now = self.clock.timestamp()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executemany("""INSERT INTO circuits(provider,reason,consecutive,until_ts)
                              VALUES(?,?,1,NULL)""",
                           [("xhs", "verification"), ("zhihu", "restricted"),
                            ("web", "restricted"), ("firecrawl", "login")])
            # The first service failed twice in its history, the second is overdue,
            # and the third has no corresponding call in the old ledger.
            for uid, provider, tool, reason, ago in (
                ("older", "xhs", "search_feeds", "verification", 4000),
                ("latest", "xhs", "search_feeds", "verification", 300),
                ("expired", "zhihu", "zhihu_search", "restricted", 2000),
            ):
                finished = self.clock - dt.timedelta(seconds=ago)
                started = finished - dt.timedelta(seconds=7)
                db.execute("""INSERT INTO calls(id,task,provider,tool,status,started,finished)
                              VALUES(?,?,?,?,?,?,?)""",
                           (uid, BANK, provider, tool, reason, started.isoformat(), finished.isoformat()))
        for _ in range(2):
            rows = {c["provider"]: c for c in self.request("status")["circuits"]}
            self.assertEqual(rows["xhs"]["until_ts"], now + 1500)
            self.assertTrue(rows["xhs"]["active"])
            self.assertFalse(rows["zhihu"]["active"])
            self.assertEqual(rows["web"]["until_ts"], now + 1800)
            self.assertIsNone(rows["firecrawl"]["until_ts"])
            self.move(10)
        self.assertEqual(self.begin()["status"], "blocked")
        self.assertEqual(self.begin(provider="zhihu", tool="zhihu_search")["status"], "running")

    def test_timeout_backoff_and_success_resets(self):
        for secs in (60, 1800):
            fault = self.end(self.begin(), "timeout")
            self.assertTrue(fault["fallback"])
            self.assertFalse(fault["manual"])
            self.move(secs - 1)
            self.assertEqual(self.detail(WINTER)["reason"], "timeout")
            self.move(1)
        self.complete(self.begin())
        self.assertFalse(self.request("status")["circuits"])
        self.end(self.detail(), "timeout")
        self.move(60)
        self.assertEqual(self.detail()["status"], "running")

    def test_empty_detail_does_not_reset_failure_count(self):
        for idx in (1, 2):
            result = self.end(self.detail(), payload={"items": []})
            self.assertEqual(result["status"], "error")
            self.assertTrue(result["fallback"])
            self.assertEqual(self.request("status")["circuits"][0]["consecutive"], idx)
            self.move(61)
        self.assertEqual(self.begin()["status"], "blocked")

    def test_rolling_budget_excludes_cached_and_blocked_requests(self):
        for i in range(gate.XHS_TASK_LIMIT):
            self.complete(self.begin(params={"keyword":str(i)}))
        self.assertEqual(self.begin(params={"keyword":"0"})["status"], "cache")
        self.assertEqual(self.begin()["reason"], "local_budget")
        for i in range(gate.policy.XHS_INSTANCE_LIMIT - gate.XHS_TASK_LIMIT):
            self.complete(self.begin(WINTER, {"keyword":"alt-"+str(i)}))
        denied = self.begin(WINTER)
        self.assertEqual(denied["reason"], "local_budget")
        self.assertEqual(denied["limited_by"], ["instance"])
        self.move(1801)
        self.assertEqual(self.begin()["status"], "running")

    def test_expiring_outstanding_request_preserves_harder_block(self):
        for reason in ("verification", "quota"):
            with self.subTest(reason=reason):
                a = self.begin(provider="firecrawl", tool="firecrawl_search")
                b = self.begin(provider="firecrawl", tool="firecrawl_scrape",
                               params={"url": "https://example.org"})
                self.assertEqual((a["status"], b["status"]), ("running", "running"))
                self.end(b, reason)
                self.move(gate.LEASE + 1)
                self.assertEqual(self.begin(provider="firecrawl", tool="firecrawl_search")["reason"], reason)
                with self.assertRaises(ValueError):
                    self.complete(a)
                self.move(86400)
                self.complete(self.begin(provider="firecrawl", tool="firecrawl_scrape",
                                         params={"url": "https://example.org/restored"}))

    def test_quota_exhaustion_and_generic_failure(self):
        a = self.begin(provider="firecrawl", tool="firecrawl_search")
        self.end(a, "quota")
        self.move(3600)
        denied = self.begin(provider="firecrawl", tool="firecrawl_scrape")
        self.assertEqual(denied["reason"], "quota")
        self.assertFalse(denied["manual"])
        self.assertEqual(self.begin()["status"], "running")
        self.move(86400)
        self.assertEqual(self.begin(provider="firecrawl", tool="firecrawl_search")["status"], "running")

    def test_private_fields_and_queries_not_saved(self):
        for arg in ("xsec_token", "COOKIE", "Authorization", "API_KEY", "password"):
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                self.begin(params={arg: "DO_NOT_STORE"})
        with self.assertRaises(ValueError):
            self.begin(tool="post_comment_to_feed")
        with self.assertRaises(ValueError):
            self.begin(tool="get_feed_detail", params={"feed_id": "invalid"})
        call = self.begin(params={"keyword": "not-stored-query"})
        result = self.end(call, payload={"items": [
            dict(DOC, url="https://www.xiaohongshu.com/explore/"+NOTE+"?xsec_token=DO_NOT_STORE",
                 xsecToken="DO_NOT_STORE", summary="private-person@example.org")],
            "comments": [dict(PARENT, username="DO_NOT_STORE", text="咨询电话 13800000000")]})
        for suspect in ("DO_NOT_STORE", "not-stored-query", "private-person", "13800000000"):
            self.assertNotIn(suspect, json.dumps(result))
            self.assertNotIn(suspect.encode(), self.db.read_bytes())

    def test_usage_and_independent_attribution(self):
        call = self.begin(provider="firecrawl", tool="firecrawl_search")
        for amount, unit in ((-1, "credits"), (True, "tokens"), (float("inf"), "credits"),
                             (float("nan"), "requests"), (4, "made-up")):
            with self.subTest(amount=amount, unit=unit), self.assertRaises(ValueError):
                self.end(call, units=amount, unit=unit)
        self.end(call, units=2, unit="credits", payload={"items": [DOC]})
        event = "Demo  公司 / 2027 / 同一岗位"
        credit = dict(id=call["id"], event=event)
        self.assertTrue(self.request("credit", task=BANK, **credit)["credited"])
        self.assertFalse(self.request("credit", task=BANK, id=call["id"],
                                      event="demo 公司 / 2027 / 同一岗位")["credited"])
        with self.assertRaises(ValueError):
            self.request("credit", task=WINTER, **credit)
        hit = self.begin(WINTER, provider="firecrawl", tool="firecrawl_search")
        self.assertFalse(self.request("credit", task=WINTER, id=hit["id"], event=event)["credited"])
        failure = self.begin()
        self.end(failure, "timeout")
        with self.assertRaises(ValueError):
            self.request("credit", task=BANK, id=failure["id"], event=event)
        other = self.begin(provider="web", tool="search")
        self.complete(other)
        self.assertTrue(self.request("credit", task=BANK, id=other["id"], event=event)["credited"])
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT units,unit FROM calls WHERE id=?", (call["id"],)).fetchone(),
                         (2, "credits"))
        self.assertEqual(db.execute("SELECT units,unit FROM calls WHERE id=?", (other["id"],)).fetchone(),
                         (None, None))
        self.assertEqual(db.execute("SELECT count(*),count(DISTINCT event_hash) FROM findings").fetchone(),
                         (2, 1))
        self.assertNotIn(event.encode(), self.db.read_bytes())


if __name__ == "__main__":
    unittest.main()
