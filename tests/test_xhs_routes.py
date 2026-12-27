"""Synthetic routing tests. No MCP, credentials, clock sleep or production DB."""
import datetime as dt
import sqlite3
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from psm import retrieval as gate

A = "bank_and_cmb_internship"
B = "phd_admissions"
NOTE = "ab" * 12


class DualRoutes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.sqlite3"
        self.clock = dt.datetime(2026, 12, 20, 12, tzinfo=gate.CST)

    def dispatch(self, op, **kwargs):
        return gate.dispatch(dict(op=op, **kwargs), self.db, self.clock)

    def move(self, seconds):
        self.clock += dt.timedelta(seconds=seconds)

    def begin(self, task=A, term="abc", tool="search_feeds", **opts):
        params = opts.pop("params", {"keyword": term})
        opts.setdefault("xhs_instances", ["A", "B"])
        return self.dispatch("begin", provider="xhs", tool=tool, task=task, params=params, **opts)

    def end(self, ticket, status="success", **opts):
        self.assertEqual(ticket["status"], "running")
        return self.dispatch("end", id=ticket["id"], status=status,
                             payload={"items":[{"id":NOTE,"title":"测试"}]}, **opts)

    def test_budget_cache_lock_and_scopes(self):
        self.assertEqual((gate.XHS_WINDOW,gate.XHS_TASK_LIMIT,gate.XHS_SHARED_LIMIT),(1800,14,30))
        with ThreadPoolExecutor(2) as pool:
            both=list(pool.map(self.begin,[A,B]))
        self.assertCountEqual([x["status"] for x in both], ["busy","running"])
        ticket=next(x for x in both if x["status"]=="running")
        first,second=(A,B) if ticket["instance"]=="A" else (B,A)
        self.end(ticket)
        self.assertEqual(self.begin(second)["status"],"cache")
        cap = gate.policy.TASKS[first].budget.xhs_limit
        for i in range(cap-1):
            self.end(self.begin(first,"one"+str(i)))
        self.assertEqual(self.begin(first,"new")["reason"],"local_budget")
        for i in range(30-cap):
            self.end(self.begin(second,"two"+str(i)))
        self.assertEqual(self.begin(second,"other")["reason"],"local_budget")
        stats=self.dispatch("status")["xhs_budget"]
        self.assertEqual(stats["remaining"],0)
        self.assertEqual(stats["used_by_task"],{first:cap,second:30-cap})
        self.assertEqual(sum(stats["used_by_instance"].values()),30)
        self.move(1801)
        self.assertEqual(self.begin("public_search_manual","manual")["instance"],"B")

    def test_retry_spends_last_slot_cannot_recurse_or_replay(self):
        for i in range(15):
            self.end(self.begin(B,str(i)))
        x=self.begin(B)
        self.end(x,"timeout")
        retry=self.begin(B,retry_of=x["id"])
        self.assertEqual((retry["instance"],retry["reason"]),("A","local_budget"))
        self.assertRaises(ValueError,self.begin,B,retry_of=x["id"])
        self.move(1801)
        x=self.begin(A,"urgent")
        self.end(x,"timeout")
        self.assertRaises(ValueError,self.begin,B,"urgent",retry_of=x["id"])
        self.assertRaises(ValueError,self.begin,A,"another",retry_of=x["id"])
        replacement=self.begin(A,"urgent",retry_of=x["id"])
        self.end(replacement,"timeout")
        self.assertRaises(ValueError,self.begin,A,"urgent",retry_of=replacement["id"])
        self.assertRaises(ValueError,self.begin,A,"urgent",retry_of=x["id"])

    def test_account_hold_and_denied_replay_both_directions(self):
        for task,primary,other,backup in [(A,"A",B,"B"),(B,"B",A,"A")]:
            with self.subTest(primary=primary):
                self.db = self.db.with_name(primary+".sqlite3")
                x=self.begin(task)
                self.end(x,"verification")
                self.assertRaises(ValueError,self.begin,task,retry_of=x["id"])
                self.move(1799)
                self.assertEqual(self.begin(task,"other")["reason"],"verification")
                self.assertEqual(self.begin(other)["reason"],"account_bound_request")
                independent=self.begin(other,"new")
                self.assertEqual(independent["instance"],backup)
                self.end(independent)
                self.move(1)
                self.assertEqual(self.begin(other)["reason"],"account_bound_request")
                self.assertFalse(self.dispatch("status")["outages"][0]["recovered_at"])
                probe=self.begin(task)
                self.assertEqual(probe["instance"],primary)
                self.end(probe)
                self.assertTrue(self.dispatch("status")["outages"][0]["recovered_at"])
                self.assertFalse(self.dispatch("status")["circuits"])

    def test_detail_verification_cannot_change_depth_and_account(self):
        def detail(task,deep):
            return self.begin(task,tool="get_feed_detail",params={"feed_id":NOTE,"load_all_comments":deep})
        self.end(detail(A,False),"verification")
        self.assertEqual(detail(B,True)["reason"],"account_bound_request")

    def test_shared_limits_and_local_login(self):
        for reason in ("restricted","quota","login"):
            self.db=self.db.with_name(reason+".db")
            self.end(self.begin(A),reason)
            self.assertEqual(self.begin(A,"new")["reason"],reason)
            b=self.begin(B,"other",xhs_instances=["B"],xhs_account_isolation=True)
            if reason=="login":
                self.end(b)
                self.assertEqual(self.begin(B)["reason"],"account_bound_request")
            else:
                self.assertEqual(b["reason"],reason)

    def test_two_outage_causes_dedupe_and_recover_separately(self):
        self.end(self.begin(A),"verification")
        self.move(1801)
        self.end(self.begin(B,"new"),"restricted")
        state=self.dispatch("status")
        self.assertEqual(len(state["outages"]),1)
        self.assertCountEqual(state["outages"][0]["tools"],["search_feeds","B/search_feeds"])
        self.move(1801)
        self.end(self.begin(B,"probe",xhs_instances=["B"]))
        state=self.dispatch("status")
        self.assertFalse(state["outages"][0]["recovered_at"])
        self.assertIsNone(state["xhs_instances"]["B"]["circuit"])
        self.assertIsNotNone(state["xhs_instances"]["A"]["circuit"])

    def test_login_is_manual_and_unknown_cannot_replay(self):
        login=self.begin(B,tool="check_login_status",params={})
        self.end(login,"login")
        self.assertTrue(self.begin(B)["manual"])
        self.assertEqual(self.begin(A)["status"],"running")
        self.move(241)
        self.assertTrue(self.begin(B)["manual"])
        self.assertEqual(self.dispatch("status")["xhs_instances"]["A"]["circuit"]["reason"],"unknown")
        self.dispatch("resume",provider="xhs_b",confirmed=True)
        self.assertIsNone(self.dispatch("status")["xhs_instances"]["B"]["circuit"])

    def test_old_calls_count_and_instance_diagnostics_do_not_confirm(self):
        self.dispatch("status")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""INSERT INTO calls(id,task,provider,tool,status,started,finished)
                       VALUES('legacy',?,'xhs','search_feeds','success',?,?)""",
                       (A,self.clock.isoformat(),self.clock.isoformat()))
        self.end(self.begin(B),"timeout")
        counts=self.dispatch("status")["xhs_budget"]
        self.assertEqual(counts["used_by_instance"],{"A":1,"B":1})
        self.assertEqual(counts["remaining"],28)
        self.move(61)
        self.end(self.begin(B,tool="check_login_status",params={}))
        self.assertEqual(self.dispatch("status")["xhs_instances"]["B"]["circuit"]["reason"],"timeout")

    def test_stale_is_only_history_during_verification(self):
        self.end(self.begin(B))
        self.move(1801)
        self.end(self.begin(B,"fail"),"verification")
        old=self.begin(B)
        self.assertEqual((old["status"],old["reason"]),("stale","verification"))
        self.assertNotIn("delta",old)
        self.assertEqual(self.begin(B,"unrelated")["status"],"blocked")
        self.assertEqual(self.dispatch("status")["xhs_budget"]["remaining"],29)

    def test_contact_respects_task_account_holds_and_one_use_under_contention(self):
        args=dict(task=B,approval="a"*64,request_hash="b"*64,instance="B",action="comment")
        def reserve(**overrides):
            return self.dispatch("contact_begin",**(args | overrides))
        self.assertEqual(reserve(task=A)["reason"],"action_disabled")
        self.assertEqual(reserve(instance="A")["reason"],"account_mismatch")
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:reserve(), range(2)))
        self.assertCountEqual([v["status"] for v in results],["running","blocked"])
        self.assertEqual(self.begin(A)["status"],"busy")
        self.move(gate.LEASE+1)
        self.assertEqual(reserve()["reason"],"approval_used")
        self.end(self.begin(A),"restricted")
        self.assertEqual(reserve(approval="c"*64)["reason"],"read_recovery_required")
        self.assertEqual(self.dispatch("status")["xhs_budget"]["used_by_task"],{A:1,B:1})

    def test_cache_cause_and_missing_depth(self):
        def detail(deep=True,**opts):
            return self.begin(B,tool="get_feed_detail",params={"feed_id":NOTE,"load_all_comments":deep},**opts)
        detail(cache_only=True,cache_cause="cache_only")
        self.assertEqual(self.dispatch("xhs_pending",task=B),[])
        r=detail(cache_only=True,cache_cause="needs_live_search")
        self.assertEqual(r["reason"],"needs_live_search")
        self.assertEqual(self.dispatch("xhs_pending",task=B)[0]["reason"],"needs_live_search")
        self.move(1)
        self.end(detail(False))
        self.assertEqual(len(self.dispatch("xhs_pending",task=B)),1)
        self.move(1)
        self.end(detail())
        self.assertEqual(self.dispatch("xhs_pending",task=B),[])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT cache_cause FROM xhs_routes WHERE call_id=?",(r["id"],)).fetchone()[0],"needs_live_search")
        self.assertRaises(ValueError,self.dispatch,"xhs_pending",task="high_match_job_scan")
        self.assertRaises(ValueError,self.begin,B,tool="publish_content")
        self.assertRaises(ValueError,self.dispatch,"begin",task=B,provider="xhs",tool="post_comment_to_feed")
        self.assertEqual(self.begin("hainan666")["reason"],"announcement_gap_required")
