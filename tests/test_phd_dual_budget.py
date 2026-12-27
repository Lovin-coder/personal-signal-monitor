"""Independent PhD search windows, no remote connector or production ledger."""
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta
from unittest.mock import patch
from psm import phd_lane, phd_routing, retrieval, phd_scheduler, xhs_routes

class DualBudget(unittest.TestCase):
    def test_per_side_and_shared_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            db=Path(folder)/"synthetic.db"
            def start(k,mode="alternate",side="A"):
                req=dict(op="begin",task="phd_admissions",provider="xhs",tool="search_feeds",
                         xhs_instances=["A","B"],params={"keyword":"synthetic"+str(k)})
                return phd_lane.gateway(db,req,account_mode=mode,preferred=side)
            for i in range(30):
                side="A" if i<16 else "B"
                if i==16:
                    self.assertEqual(start("solo","b-only")["reason"],"local_budget")
                    self.assertEqual(start("same")["reason"],"local_budget")
                t=start(i,side=side)
                self.assertEqual(t["status"],"running",t.get("reason"))
                self.assertEqual(t["instance"],side)
                retrieval.dispatch(dict(op="end",id=t["id"],status="success",payload={"items":[]}),db)
            self.assertEqual(start("full",side="B")["reason"],"local_budget")
            b=retrieval.dispatch({"op":"status"},db)["xhs_budget"]
            self.assertEqual(b["phd_alternate"]["B"]["remaining"],0)
            self.assertEqual(b["remaining"],0)

    def test_no_opt_in_for_other_tasks(self):
        rows=[("2026-12-01T09:00:00+08:00","A","public_search_manual")]*16
        self.assertEqual(xhs_routes.allowance(rows,"public_search_manual","B",alternate=True)["remaining"],0)

    def test_permit_and_plan_use_same_clock(self):
        lease=dict(start=phd_scheduler.iso(980),requests=[],community=["a","b"],routes={"a":"A","b":"B"},
                   limit=16,search_per_side=8,caps={"search":16,"detail":8,"brief":6})
        status=dict(xhs_instances={s:{} for s in "AB"},xhs_budget=dict(
            task_by_instance={"phd_admissions":{s:dict(remaining=0) for s in "AB"}},
            phd_alternate={s:dict(remaining=3) for s in "AB"}),circuits=[],search_budgets={})
        clocks={s:dict(search=t,detail=1090,brief=1090) for s,t in zip("AB",[1180,1090])}
        def plan():
            return phd_scheduler.schedule(lease,{"account_mode":"alternate"},status,clocks["A"],1100,clocks)["sources"]
        self.assertEqual(plan()["B"]["search"]["status"],"ready")
        self.assertEqual(plan()["A"]["search"]["status"],"wait")
        lease["requests"]=[dict(op="search",side="A",status="success")]*8
        self.assertEqual(plan()["A"]["search"]["reason"],"account_batch_cap")
        self.assertEqual(plan()["B"]["search"]["status"],"ready")

    def test_no_implicit_split_for_unversioned_state(self):
        status=dict(xhs_instances={k:{} for k in "AB"}, xhs_budget=dict(
            task_by_instance={"phd_admissions":{k:dict(remaining=0) for k in "AB"}},
            phd_alternate={"A":dict(remaining=0),"B":dict(remaining=4)}))
        for state in ({},{"account_mode":"primary"},{"account_mode":"b-only"}):
            self.assertEqual(phd_routing.partition(state,["demo"],status)[0],{})
        self.assertEqual(phd_routing.partition({"account_mode":"alternate"},["demo"],status)[0],{"demo":"B"})

    def test_resume_needs_both_expiries_on_the_bound_side(self):
        earlier="2030-02-10T10:02:00+08:00"
        later="2030-02-10T10:20:00+08:00"
        route=dict(account_mode="alternate",account_assignments={"mine":"A"})
        status=dict(xhs_instances={"A":{"circuit":dict(active=True,reason="verification",retry_at=earlier)},"B":{}},
                    xhs_budget=dict(task_by_instance={"phd_admissions":{}},
                      phd_alternate={"A":dict(remaining=0,retry_at=later),"B":dict(remaining=5)}))
        ready,blocked,retry=phd_routing.partition(route,["mine","other"],status)
        self.assertEqual(ready,{"other":"B"})
        self.assertEqual(retry,later)
        status["xhs_instances"]["A"]["circuit"].update(reason="login",manual=True)
        self.assertIsNone(phd_routing.partition(route,["mine"],status)[2])


class SharedAdmission(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db=Path(folder.name)/"isolated.db"
        self.now=datetime(2030,2,10,10,tzinfo=retrieval.CST)
        dispatch=retrieval.dispatch
        clock=patch.object(retrieval,"dispatch",lambda req,path: dispatch(req,path,self.now))
        clock.start()
        self.addCleanup(clock.stop)

    def ask(self,side,key,mode="alternate",task="phd_admissions",**extra):
        req=dict(op="begin",task=task,provider="xhs",tool="search_feeds",
                 params={"keyword":str(key)},xhs_instances=[side],**extra)
        if mode is None:
            return retrieval.dispatch(req,self.db)
        return phd_lane.gateway(self.db,req,account_mode=mode,preferred=side)

    def settle(self,ticket,status="success"):
        self.assertEqual(ticket["status"],"running")
        retrieval.dispatch(dict(op="end",id=ticket["id"],status=status,
                                payload=dict(items=[dict(id="a1"*12,title="模拟")])) ,self.db)

    def test_contention_cache_and_later_independent_work(self):
        a=self.ask("A","first")
        self.assertEqual(self.ask("B","first")["status"],"busy")
        b=self.ask("B","second")
        self.assertEqual(self.ask("A","third",None,"winter_internship")["status"],"busy")
        self.settle(a)
        self.assertEqual(self.ask("B","first")["status"],"cache")
        self.settle(self.ask("A","third",None,"winter_internship"))
        self.settle(b)
        self.assertEqual(retrieval.dispatch({"op":"status"},self.db)["xhs_budget"]["remaining"],27)

    def test_other_tasks_and_serialized_opt_in_cannot_spend_extra_capacity(self):
        for i in range(16):
            self.settle(self.ask("A",i))
        for mode in ("primary","b-only",None):
            denied=self.ask("B","plain",mode,_phd_route="alternate",xhs_account_isolation=True)
            self.assertEqual(denied["reason"],"local_budget")
        for i in range(2):
            self.settle(self.ask("A","winter"+str(i),None,"winter_internship"))
        self.assertIn("instance",self.ask("A","busy",None,"winter_internship")["limited_by"])
        for i in range(12):
            self.settle(self.ask("B","fresh"+str(i)))
        denied=self.ask("B","other",None,"public_search_manual")
        self.assertIn("global",denied["limited_by"])
        self.now+=timedelta(seconds=retrieval.policy.XHS_WINDOW)
        self.settle(self.ask("B","other",None,"public_search_manual"))

    def test_challenge_stays_with_search_and_global_restriction_stops_both(self):
        self.settle(self.ask("A","challenge"),"verification")
        self.assertEqual(self.ask("B","challenge")["reason"],"account_bound_request")
        self.assertEqual(self.ask("A","different")["reason"],"verification")
        self.settle(self.ask("B","other"),"restricted")
        for side in "AB":
            self.assertEqual(self.ask(side,"new")["reason"],"restricted")

    def test_bound_detail_and_cache_do_not_grant_a_second_lane(self):
        ticket=self.ask("B","source")
        self.settle(ticket)
        request=dict(op="begin",task="phd_admissions",provider="xhs",tool="get_feed_detail",
                     search_id=ticket["id"],params=dict(feed_id="a1"*12,load_all_comments=False),
                     xhs_instances=["A","B"])
        mismatch=phd_lane.gateway(self.db,request,account_mode="alternate",preferred="A")
        self.assertEqual(mismatch["status"],"blocked")
        accepted=phd_lane.gateway(self.db,request,account_mode="alternate",preferred="B")
        self.assertEqual(accepted["instance"],"B")
        self.settle(accepted)
        self.assertEqual(retrieval.dispatch({"op":"status"},self.db)["xhs_budget"]["used_by_instance"],
                         {"A":0,"B":2})

    def test_consumed_instance_recovers_only_after_last_relevant_expiry(self):
        start=self.now
        for i in range(16):
            self.settle(self.ask("A",i))
            self.now+=timedelta(seconds=1)
        self.settle(self.ask("B","extra"))
        denied=self.ask("B","solo","b-only")
        self.assertEqual(datetime.fromisoformat(denied["retry_at"]),
                         start+timedelta(seconds=retrieval.policy.XHS_WINDOW+1))
        self.now=start+timedelta(seconds=retrieval.policy.XHS_WINDOW)
        self.assertEqual(self.ask("B","solo","b-only")["status"],"blocked")
        self.now+=timedelta(seconds=1)
        self.settle(self.ask("B","solo","b-only"))
