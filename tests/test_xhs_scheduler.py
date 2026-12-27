"""No external MCPs. Exercise independent clients sharing a temporary ledger."""
import datetime as dt
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

from dataclasses import replace
from psm import retrieval as gate, xhs_config as config, xhs_scheduler as scheduler

A, A2 = "bank_and_cmb_internship", "winter_internship"
B, B2 = "phd_admissions", "public_search_manual"
NOTE = "c0"*12


class Scheduling(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"ledger.db"
        self.clock = dt.datetime(2027,1,1,12,tzinfo=gate.CST)

    def rpc(self, op, **kw):
        return gate.dispatch(dict(op=op, **kw), self.path, self.clock)

    def begin(self, task, key, **kw):
        return self.rpc("begin", provider="xhs", task=task, tool="search_feeds",
                        params={"keyword":key}, **kw)

    def detail(self, task, tier, **kw):
        return self.rpc("begin", provider="xhs", task=task, tool="get_feed_detail",
                        params={"feed_id":NOTE}, comment_level=tier, reuse_depth=True, **kw)

    def end(self, ticket, status="success", **kw):
        self.assertEqual(ticket["status"],"running")
        return self.rpc("end", id=ticket["id"], status=status, payload={
            "items":[{"id":NOTE,"title":"样例"}], **kw})

    def test_json_validation_and_isolated_failure(self):
        f = self.path.with_suffix(".json")
        self.assertEqual(config.load(f),config.DEFAULTS)
        self.assertEqual(config.load(Path(__file__).parents[1]/"config/retrieval.example.json"),
                         config.DEFAULTS)
        f.write_text('{"xhs":{"task_limits":{"phd_admissions":13}}}')
        self.assertEqual(config.load(f)["task_limits"][B],13)
        for obj in [{"instance_concurrency":2},{"global_concurrency":0},{"queue":{"enabled":1}},
                    {"window_seconds":False},{"comments":{"deep":{"limit":0}}},
                    {"task_limits":{"high_match_job_scan":1}},{"global_limit":1}]:
            f.write_text(json.dumps({"xhs":obj}))
            with self.assertRaises(ValueError):
                config.load(f)
        with patch.object(config, "ERROR", "invalid_config"):
            self.assertEqual(self.begin(B,"no")["reason"],"invalid_config")
            self.assertEqual(self.rpc("begin", task=B,provider="web",tool="search")["status"],"running")

    def test_independent_instances_same_key_same_note_and_verification(self):
        with ThreadPoolExecutor(2) as pool:
            first,second = pool.map(lambda t:self.begin(t,t), [A,B])
        self.assertEqual([first["instance"],second["instance"]],["A","B"])
        self.assertEqual(self.rpc("status")["inflight"],2)
        self.assertEqual(self.begin(B2,"other")["status"],"busy")
        self.end(first,"verification")
        self.end(second)
        self.end(self.begin(B,"another",wait=True))
        self.assertEqual(self.rpc("status")["xhs_metrics"]["queue"],[])
        self.clock += dt.timedelta(seconds=1801)
        probe=self.begin(A,"probe")
        self.end(self.begin(B,"third"))
        self.end(probe)
        self.end(self.begin(A,"resume"))
        work=self.detail(A,"standard")
        self.assertEqual(self.detail(B,"deep")["status"],"busy")
        self.end(work)
        self.assertEqual(self.detail(B,"deep")["status"],"running")

    def test_exact_retry_after_competing_limits_and_short_wait(self):
        for i in range(16):
            self.end(self.begin(B,str(i)))
            self.clock+=dt.timedelta(seconds=1)
        self.end(self.begin(B2,"a"))
        self.end(self.begin(B2,"b"))
        at=self.begin(B,"c",wait=True)
        self.assertEqual(at["limited_by"],["instance","task"])
        self.assertEqual(at["retry_at"],"2027-01-01T12:30:00+08:00")
        self.assertEqual(at["wait_ms"],0)
        self.assertEqual(self.rpc("status")["xhs_budget"]["task_availability"][B2]["remaining"],0)
        self.clock+=dt.timedelta(seconds=1782)
        go=self.begin(B,"d",wait=True)
        self.assertEqual((go["status"],go["wait_ms"]),("running",2000))
        self.assertEqual(self.rpc("status")["xhs_metrics"]["queue"],[])

    def test_no_wait_for_scheduled_budget_or_cache_only(self):
        for i in range(14):
            self.end(self.begin(A,str(i)))
        self.clock+=dt.timedelta(seconds=1799)
        blocked=self.begin(A,"no",wait=True)
        self.assertEqual(blocked["limited_by"],["task"])
        self.assertEqual(blocked["wait_ms"],0)
        self.assertEqual(self.begin(B,"foo",wait=True,cache_only=True)["wait_ms"],0)

    def test_collapse_duplicate_and_avoid_holding_transaction(self):
        self.clock=None
        original=gate.policy.TASKS[B]
        single=replace(original,budget=replace(original.budget,xhs_limit=1))
        budget=patch.dict(gate.policy.TASKS,{B:single})
        budget.start()
        self.addCleanup(budget.stop)
        first=self.begin(B,"same")
        with ThreadPoolExecutor(1) as pool:
            pending=pool.submit(self.begin,B,"same",wait=True)
            for _ in range(80):
                if self.rpc("status")["xhs_metrics"]["queue"]:
                    break
                time.sleep(.025)
            else:
                self.fail("missing waiter")
            self.assertEqual(self.rpc("status")["xhs_budget"]["remaining"],29)
            self.end(first)
            hit=pending.result(timeout=5)
        self.assertEqual((hit["status"],hit["origin"]),("cache",first["id"]))
        self.assertGreater(hit["wait_ms"],0)
        self.assertEqual(self.rpc("status")["xhs_budget"]["remaining"],29)
        self.assertFalse(self.rpc("status")["xhs_metrics"]["queue"])

    def test_busy_timeout_stale_and_task_rotation(self):
        self.end(self.begin(B,"past"))
        ticket=self.begin(B,"occupied")
        now=self.clock.timestamp()
        with closing(sqlite3.connect(self.path)) as db, db:
            p=scheduler.Wait.create(now)
            q=scheduler.Wait.create(now)
            for owner,w in [(B,p),(B2,q)]:
                scheduler.park(db,w,owner,"B","search_feeds","in_flight",now,None)
            self.assertTrue(scheduler.turn(db,q,B2,"B",now,[]))
            self.assertFalse(scheduler.turn(db,p,B,"B",now,[]))
        out=self.begin(B2,"new",wait=True)
        self.assertEqual((out["status"],out["wait_ms"]),("busy",60000))
        self.assertFalse(self.rpc("status")["xhs_metrics"]["queue"])
        self.end(ticket)

    def test_comment_coverage_cursors_and_cache_profiles(self):
        original=self.detail(B,"auto",cache_profile="history")
        self.assertEqual(original["detail_params"]["limit"],60)
        items=[dict(id=NOTE,title="样本",comment_count=2)]
        top=dict(id="r",text="一")
        sub=dict(id="s",parent_id="r",text="二")
        out=self.end(original,items=items,comments=[top,sub])
        self.assertEqual(out["payload"]["coverage"]["replies"],1)
        self.clock+=dt.timedelta(seconds=1)
        hit=self.detail(A,"standard")
        self.assertTrue(hit["reused_depth"])
        self.assertEqual(hit["delta"]["new"],["r","s"])
        self.assertEqual(self.detail(A,"focused")["delta"]["new"],[])
        self.clock+=dt.timedelta(seconds=1250)
        self.assertEqual(self.detail(B2,"standard",cache_profile="live",cache_only=True)["status"],"blocked")
        self.assertEqual(self.detail(B2,"standard")["status"],"cache")
        self.clock+=dt.timedelta(seconds=900)
        self.assertEqual(self.detail(B2,"deep",cache_profile="history")["status"],"cache")
        self.assertEqual(self.detail(B2,"deep")["status"],"running")

    def test_partial_does_not_cover_smaller_request_or_clear_gaps(self):
        first=self.detail(B,"deep")
        result=self.end(first,items=[dict(id=NOTE,title="样例",comment_count=5)],
                        comments=[{"id":"c","text":"一"}])
        self.assertEqual(result["status"],"partial")
        self.assertFalse(result["payload"]["coverage"]["complete"])
        self.assertEqual(self.detail(A,"standard")["status"],"running")
        self.assertEqual(self.detail(B2,"deep")["status"],"cache")

    def test_chunk_replay_missing_and_wrong_owner(self):
        d=self.detail(A,"standard")
        row=dict(id=d["id"],part=0,comments=[dict(id="1",text="一")])
        with self.assertRaises(ValueError):
            self.rpc("xhs_chunk",task=B,**row)
        self.rpc("xhs_chunk",task=A,**row)
        with self.assertRaises(sqlite3.IntegrityError):
            self.rpc("xhs_chunk",task=A,**row)
        with self.assertRaises(ValueError):
            self.end(d)
        self.end(d,"unknown")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM xhs_comment_parts").fetchone()[0],0)

    def test_two_chats_yield_and_recheck_shared_hold(self):
        self.clock=None
        t=self.begin(B,"leader")
        with ThreadPoolExecutor(2) as pool:
            followers=[pool.submit(self.begin,owner,owner,wait=True) for owner in (B,B2)]
            for _ in range(120):
                if len(self.rpc("status")["xhs_metrics"]["queue"])==2:
                    break
                time.sleep(.02)
            else:
                self.fail("waiters not seen")
            self.end(t)
            other=followers[1].result(timeout=4)
            self.assertEqual(other["status"],"running")
            self.end(other,"restricted")
            self.assertEqual(followers[0].result(timeout=4)["reason"],"restricted")
        self.assertEqual(self.rpc("status")["xhs_metrics"]["queue"],[])
        self.assertEqual(self.begin(A,"new")["reason"],"restricted")

    def test_failed_deep_request_is_not_resolved_by_a_smaller_read(self):
        self.assertEqual(self.detail(B,"deep",cache_only=True,cache_cause="needs_live_search")["status"],"blocked")
        self.clock+=dt.timedelta(seconds=1)
        self.end(self.detail(B,"standard"))
        self.assertEqual(self.rpc("xhs_pending",task=B)[0]["depth_limit"],60)
        self.clock+=dt.timedelta(seconds=1)
        self.end(self.detail(B,"deep"))
        self.assertEqual(self.rpc("xhs_pending",task=B),[])

    def test_previous_limits_replay_and_independent_headroom(self):
        for i in range(11):
            self.end(self.begin(B,"p"+str(i)))
        for i in range(7):
            self.end(self.begin(A,"a"+str(i)))
        info=self.rpc("status")["xhs_budget"]
        self.assertEqual(info["remaining"],12)
        self.assertEqual(info["task_availability"][B2]["remaining"],7)
        self.assertEqual(info["task_availability"][B]["remaining"],5)
        self.assertEqual(info["task_availability"]["hainan666"]["remaining"],8)
        self.assertEqual(info["task_availability"]["high_match_job_scan"]["remaining"],0)

    def test_later_partial_cannot_turn_old_comments_into_current_evidence(self):
        self.end(self.detail(B,"deep"),comments=[dict(id="first",text="old")])
        self.clock+=dt.timedelta(seconds=1201)
        fresh=self.detail(A,"standard",cache_profile="live")
        self.end(fresh,"partial",comments=[dict(id="first",text="changed")])
        response=self.detail(B,"deep",cache_only=True)
        self.assertEqual(response["status"],"stale")
        self.assertNotIn("delta",response)

    def test_concurrency_switch_and_limited_wait(self):
        with patch.dict(gate.policy.XHS,global_concurrency=1):
            self.begin(B,"busy")
            self.assertEqual(self.begin(A,"parallel")["status"],"busy")
            blocked=self.detail(B,"deep",wait=True)
            self.assertEqual(blocked["wait_ms"],90000)
        self.assertEqual(self.begin(A,"parallel")["status"],"running")

    def test_unknown_leader_does_not_cause_cross_instance_replay(self):
        self.clock=None
        first=self.begin(A,"shared")
        with ThreadPoolExecutor(1) as pool:
            follower=pool.submit(self.begin,B,"shared",wait=True)
            for _ in range(80):
                if self.rpc("status")["xhs_metrics"]["queue"]:
                    break
                time.sleep(.025)
            else:
                self.fail("missing waiter")
            self.end(first,"unknown")
            result=follower.result(timeout=4)
        self.assertEqual(result["reason"],"leader_failed")
        self.assertEqual(self.rpc("status")["xhs_budget"]["used_by_instance"],{"A":1,"B":0})
