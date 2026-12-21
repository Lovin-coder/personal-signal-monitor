"""Zhihu free search admission with an offline quota service and disposable ledgers."""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import threading
import unittest
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from psm import retrieval as r, _quota_request


SITE = "zhihu_search"
GLOBAL = "global_search"
BANK = "bank_and_cmb_internship"
WINTER = "winter_internship"


def allowance(remaining):
    return {"total": 10, "used": 10 - remaining, "remaining": remaining}


class OfficialEndpointTests(unittest.TestCase):
    def request(self, data, status=200):
        client = MagicMock()
        response = client.return_value.__enter__.return_value.get.return_value
        response.status_code = status
        response.is_success = status == 200
        response.json.return_value = data
        deps = {"providers":SimpleNamespace(get=lambda _: "fake-auth"),
                "httpx":SimpleNamespace(Client=client)}
        offline_venv = Path(__file__).parent / "CodexResearchMCP" / "venv"
        with patch.dict(sys.modules, deps), patch.object(sys,"path",sys.path.copy()), \
                patch.object(sys,"prefix",str(offline_venv)):
            result = _quota_request.request([SITE,GLOBAL])
        get = client.return_value.__enter__.return_value.get
        self.assertEqual(get.call_count,1)
        self.assertEqual(get.call_args.args[0],"https://developer.zhihu.com/api/v1/quota")
        self.assertEqual(get.call_args.kwargs["params"],{"APIIDs":SITE+","+GLOBAL})
        self.assertFalse(client.call_args.kwargs["follow_redirects"])
        self.assertNotIn("fake-auth",str(result))
        return result

    def test_read_only_two_numeric_rows_with_case_variants(self):
        result = self.request({"Code":0,"Data":[
            {"APIID":SITE,"TotalQuota":700,"TotalUsed":"25","RemainingQuota":675},
            {"api_id":GLOBAL,"total_quota":20,"total_used":2,"remaining_quota":18,
             "private":"fake-auth"},
            {"APIID":"not_selected","RemainingQuota":12}]})
        self.assertEqual(result["quotas"],{SITE:dict(total=700,used=25,remaining=675),
                                           GLOBAL:dict(total=20,used=2,remaining=18)})

    def test_error_envelope_and_http_status_do_not_expose_details(self):
        self.assertEqual(self.request({"Code":20001,"Message":"fake-auth"}), {"error":"20001"})
        self.assertEqual(self.request({"message":"fake-auth"},429), {"error":"429"})
        self.assertEqual(_quota_request.request(["other"]), {"error":"INVALID_SCOPE"})


class DailyQuotaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "offline.sqlite3"
        self.clock = dt.datetime(2030, 1, 1, 15, 55, tzinfo=dt.timezone.utc)
        self.left = {SITE: 10, GLOBAL: 10}
        mock = patch("psm.zhihu_quota.fetch", side_effect=self.snapshot)
        self.fetch = mock.start()
        self.addCleanup(mock.stop)

    def snapshot(self, names):
        self.assertIsInstance(names, (tuple, list))
        self.assertTrue(names and set(names) <= {SITE, GLOBAL})
        return {tool: allowance(self.left[tool]) for tool in names}

    def request(self, op, **fields):
        return r.dispatch({"op": op, **fields}, self.db, self.clock)

    def begin(self, query="example", *, tool=SITE, task=BANK, **extra):
        return self.request("begin", task=task, provider="zhihu", tool=tool,
                            params={"query": query}, **extra)

    def finish(self, ticket, status="success"):
        self.assertEqual(ticket["status"], "running")
        return self.request("end", id=ticket["id"], status=status, payload={
            "items": [{"title": "Example", "url": "https://example.org/one"}]})

    def assert_exhausted(self, result):
        self.assertEqual((result["status"], result["reason"]), ("blocked", "daily_quota"))
        reset = dt.datetime.fromisoformat(result["retry_at"])
        self.assertEqual(reset.utcoffset(), dt.timedelta(hours=8))
        self.assertEqual(reset, dt.datetime(2030, 1, 2, 0, 0, tzinfo=r.CST))

    def test_one_exhausted_tool_does_not_disable_the_other(self):
        self.left[SITE] = 0
        self.assert_exhausted(self.begin())
        self.assertIn(SITE, self.fetch.call_args.args[0])
        self.fetch.reset_mock()
        self.assert_exhausted(self.begin("second", task=WINTER))
        self.fetch.assert_not_called()
        self.finish(self.begin(tool=GLOBAL))
        self.assert_exhausted(self.begin("third"))
        self.assertFalse(self.request("status")["circuits"])

    def test_new_day_in_beijing_requires_a_fresh_authoritative_snapshot(self):
        self.left[GLOBAL] = 0
        self.assert_exhausted(self.begin(tool=GLOBAL))
        self.fetch.reset_mock()
        self.left[GLOBAL] = 10
        self.clock = dt.datetime(2030, 1, 1, 15, 59, 59, tzinfo=dt.timezone.utc)
        self.assert_exhausted(self.begin("before", tool=GLOBAL))
        self.fetch.assert_not_called()
        self.clock += dt.timedelta(seconds=1)
        self.finish(self.begin("after", tool=GLOBAL))
        self.assertIn(GLOBAL, self.fetch.call_args.args[0])

    def test_missing_invalid_and_unavailable_quota_fail_closed(self):
        invalid = [
            {}, {GLOBAL: allowance(10)}, {SITE: None}, {SITE: {"remaining": 1}},
            {SITE: {**allowance(1), "remaining": True}},
            {SITE: {**allowance(1), "remaining": -1}},
            {SITE: {**allowance(1), "remaining": 2}},
            {SITE: {**allowance(1), "used": "9"}},
            OSError("private diagnostic should not be relayed"),
        ]
        for index, value in enumerate(invalid):
            with self.subTest(index=index):
                self.db = self.db.with_name(f"case-{index}.sqlite3")
                self.fetch.side_effect = [value]
                result = self.begin()
                self.assertEqual((result["status"], result["reason"]),
                                 ("blocked", "quota_unavailable"))
                self.assertNotIn("private diagnostic", str(result))
                self.assertEqual(self.request("status")["inflight"], 0)

    def test_skip_cache_only_missing_diagnostics_and_busy_do_not_fetch(self):
        self.assertEqual(self.begin(task="high_match_job_scan")["status"], "skipped")
        self.assertEqual(self.begin(task="hainan666", cache_only=True)["status"], "blocked")
        self.assertEqual(self.begin(cache_only=True)["status"], "blocked")
        self.assertEqual(self.begin(tool_missing=True)["status"], "blocked")
        self.finish(self.begin(tool="zhihu_connection_status"))
        self.fetch.assert_not_called()
        ticket = self.begin()
        self.assertEqual(ticket["status"], "running")
        self.fetch.reset_mock()
        self.assertEqual(self.begin(task=WINTER)["status"], "busy")
        self.fetch.assert_not_called()
        self.finish(ticket)

    def test_air_routine_search_still_requires_a_free_quota(self):
        self.left[SITE] = 0
        self.assert_exhausted(self.begin(task="hainan666"))
        self.fetch.assert_called_once()

    def test_last_free_call_is_shared_across_workers_and_cache_remains_usable(self):
        self.left[SITE] = 1
        self.request("status")
        gate = threading.Barrier(2)

        def launch(task):
            gate.wait(timeout=10)
            return task, self.begin(task, task=task)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(launch, [BANK, WINTER]))
        winner, = [task for task, row in results.items() if row["status"] == "running"]
        other = WINTER if winner == BANK else BANK
        self.assertIn(results[other]["status"], ("blocked", "busy"))
        self.assertEqual(self.request("status")["inflight"], 1)
        self.finish(results[winner])
        # The service still advertises its previous balance. The last reservation
        # must survive closing all connections and starting a new dispatch.
        self.fetch.reset_mock()
        self.assert_exhausted(self.begin("third", task=other))
        hit = self.begin(winner, task=other)
        self.assertEqual(hit["status"], "cache")
        self.assertEqual(hit["origin"], results[winner]["id"])
        self.assertEqual(hit["payload"]["items"][0]["title"], "Example")
        self.fetch.assert_not_called()

    def test_remote_quota_error_is_scoped_to_its_tool_and_expires_at_midnight(self):
        self.finish(self.begin(), "quota")
        self.assertFalse(any(c["provider"] == "zhihu" and c["reason"] == "quota"
                             for c in self.request("status")["circuits"]))
        self.fetch.reset_mock()
        self.assert_exhausted(self.begin("another"))
        self.fetch.assert_not_called()
        self.finish(self.begin(tool=GLOBAL))
        self.clock += dt.timedelta(minutes=5)
        self.finish(self.begin("next-day"))

    def test_caller_cannot_grant_its_own_allowance(self):
        self.left[SITE] = 0
        attempts = [
            {"quota": {SITE: allowance(10)}},
            {"remaining": 10, "quota_checked": True},
            {"skip_quota": True, "allow_paid": True, "confirmed": True},
        ]
        for index, fields in enumerate(attempts):
            with self.subTest(index=index):
                self.db = self.db.with_name(f"override-{index}.sqlite3")
                try:
                    reply = self.begin(**fields)
                except ValueError:
                    pass  # Explicitly rejecting the extra fields is also safe.
                else:
                    self.assert_exhausted(reply)
                self.assertEqual(self.request("status")["inflight"], 0)

    def test_old_provider_wide_quota_does_not_block_verified_other_api(self):
        self.request("status")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO circuits VALUES ('zhihu','quota',1,?)",
                       (self.clock.timestamp()+86400,))
            db.execute("INSERT INTO circuits VALUES ('firecrawl','quota',1,?)",
                       (self.clock.timestamp()+86400,))
        self.left[SITE] = 0
        self.assert_exhausted(self.begin())
        self.finish(self.begin(tool=GLOBAL))
        self.assertEqual([r["provider"] for r in self.request("status")["circuits"]], ["firecrawl"])

    def test_network_query_releases_write_lock_and_rechecks_concurrent_pause(self):
        def change_while_checking(names):
            with closing(sqlite3.connect(self.db, timeout=0.1)) as db, db:
                db.execute("INSERT INTO circuits VALUES ('zhihu','login',1,NULL)")
            return self.snapshot(names)
        self.fetch.side_effect = change_while_checking
        result = self.begin()
        self.assertEqual((result["status"], result["reason"]), ("blocked", "login"))
        self.assertEqual(self.request("status")["zhihu_quota"][SITE]["available"], 10)

    def test_management_snapshot_excludes_already_exhausted_api(self):
        self.left[SITE] = 0
        response = self.request("quota")["zhihu_quota"]
        self.assertEqual(response[SITE]["remaining"], 0)
        self.assertEqual(response[GLOBAL]["available"], 10)
        self.fetch.reset_mock()
        self.request("quota")
        self.assertEqual(list(self.fetch.call_args.args[0]), [GLOBAL])
        self.fetch.reset_mock()
        self.request("status")
        self.fetch.assert_not_called()

    def test_quota_api_error_is_sanitized_and_throttled(self):
        self.fetch.side_effect = r.quota.QuotaError("30001")
        result = self.begin()
        self.assertEqual(result["reason"],"quota_unavailable")
        self.assertEqual(result["error_code"],"30001")
        self.assertEqual(self.request("errors")[0]["error_code"],"30001")
        self.fetch.reset_mock()
        self.begin("new")
        self.fetch.assert_not_called()
        self.clock += dt.timedelta(seconds=60)
        self.fetch.side_effect = self.snapshot
        self.finish(self.begin("new"))

    def test_diagnostics_keep_only_safe_codes_not_untrusted_error_text(self):
        first = self.begin()
        err = self.request("end", id=first["id"], status="error",error_code=10001,
                           message="DO_NOT_STORE")
        self.assertEqual(err["error_code"], "10001")
        self.clock += dt.timedelta(seconds=61)
        other = self.begin("another")
        err = self.request("end", id=other["id"], status="error", error_code="DO_NOT_STORE")
        self.assertNotIn("error_code",err)
        rows = self.request("errors")
        self.assertEqual([t["error_code"] for t in rows],[None,"10001"])
        self.assertNotIn(b"DO_NOT_STORE", self.db.read_bytes())


if __name__ == "__main__":
    unittest.main()
