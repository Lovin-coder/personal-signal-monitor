"""Coordination of the second-pass queue. No provider calls or production ledger."""
from pathlib import Path
import tempfile
import unittest

from psm import phd_scheduler as sched
from psm.context_manager import ContextManager
from psm.evidence_store import EvidenceStore


def status():
    return dict(xhs_instances={s:{} for s in "AB"},
                xhs_budget=dict(task_by_instance={"phd_admissions":{s:dict(remaining=8) for s in "AB"}}),
                circuits=[],search_budgets={k:dict(monthly_available=20) for k in ["baidu","baidu_fetch","tavily"]})


def batch():
    return dict(start=sched.iso(1000),slot=7,requests=[],web=[],community=["D001","D002"],
                batch=[["D001","测试甲"],["D002","测试乙"]],limit=3,caps=dict(search=2,brief=1,detail=1),
                review2={"D001":"补查","D002":"补网页"},routes={"D001":"A","D002":"B"})


class PlannerFixture:
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.a=batch()
        self.info=status()
        self.cm=ContextManager(EvidenceStore(self.root/"ev.db","phd_admissions"))
        self.s=dict(run="fake",slot=7,mode="running",account_mode="alternate",journal=[],stalls=0)
        self.profiles={"D001":["https://example.org/a"],"D002":["https://example.org/b"]}

    def plan(self,saved=None):
        cal=sched.schedule(self.a,self.s,self.info,dict(search=1148,detail=1110,brief=1100),1000)
        return sched.options(self.cm,self.s,self.a,saved or {},cal,self.profiles)


class Coordination(PlannerFixture, unittest.TestCase):
    def test_time_budget_cap_and_hold(self):
        self.info["xhs_budget"]["task_by_instance"]["phd_admissions"]["A"]=dict(remaining=0,retry_at=sched.iso(1200))
        self.info["spacing"]={"baidu_fetch":("local_daily_budget",sched.iso(8000))}
        self.info["circuits"]=[dict(provider="tavily",active=True,reason="restricted",retry_at=sched.iso(1500))]
        s=sched.schedule(self.a,self.s,self.info,dict(search=1148,detail=1110,brief=1100),1000)["sources"]
        self.assertEqual(s["A"]["search"]["not_before"],sched.iso(1200))
        self.assertEqual(s["B"]["search"]["not_before"],sched.iso(1148))
        self.assertEqual(s["open"]["status"],"expired")
        self.assertEqual(s["find"]["status"],"ready")
        self.assertEqual(s["extract"]["not_before"],sched.iso(1500))
        self.info["xhs_instances"]["A"]["circuit"]=dict(active=True,reason="verification",retry_at=sched.iso(1170))
        gate=sched.schedule(self.a,self.s,self.info,dict(search=1148,detail=1110,brief=1100),1000)["sources"]["A"]
        self.assertEqual(gate["search"]["not_before"],sched.iso(1200))
        self.assertIsNone(sched.alternative(self.plan(),"D001"))
        self.a["caps"]["search"]=0
        self.assertFalse(any(c["op"]=="search" for r in self.plan() for c in r["actions"]))

    def test_no_guess_when_status_missing(self):
        self.info["search_budgets"].clear()
        self.assertIsNone(sched.alternative(self.plan(),"D001"))
        self.info=status()
        self.info["search_budgets"]["tavily"]["last_account_check"]={"available":0}
        self.info["search_budgets"]["baidu_fetch"]["daily_available"]=0
        self.assertIsNone(sched.alternative(self.plan(),"D001"))

    def test_discover_second_pass_and_suppress_tried(self):
        self.assertEqual(self.a["web"],[])
        self.info["search_budgets"]["baidu_fetch"]["daily_available"]=0
        pick=sched.alternative(self.plan(),"D001")
        self.assertEqual((pick["person"],pick["action"]["op"]),("D002","extract"))
        self.assertIsNone(sched.alternative(self.plan({"D002":{}}),"D001"))
        self.s["journal"].append(dict(person="D002",slot=7,op="extract",status="partial",
                                      ids=[],value="https://example.org/b"))
        self.assertEqual(sched.alternative(self.plan(),"D001")["action"]["kind"],"discovery")

    def test_evidence_coverage_and_priority(self):
        for k,url in enumerate(("https://example.org/a","http://example.org/a/","https://example.org/b")):
            ids=self.cm.store.put("w"+str(k),[dict(url=url,summary="原文"+str(k))],kind="web")
            self.s["journal"].append(dict(person="D002",slot=6,ids=ids,status="success",op="open",value=url))
        for k,term in enumerate(("检索 乙","乙 检索","乙 实习")):
            ids=self.cm.store.put("s"+str(k),[dict(url="https://example.org/lead",title="测试乙")],kind="search")
            self.s["journal"].append(dict(person="D002",slot=6,ids=ids,status="success",op="search",value=term))
        first=self.plan()[0]
        self.assertEqual(first["person"],"D002")
        self.assertEqual(first["actions"][0]["kind"],"review")
        m=first["evidence"]
        self.assertEqual((m["web_texts"],m["angles"],m["current_named_details"]),(2,2,0))
        self.s["journal"].append(dict(person="D002",slot=7,op="search",ids=[],status="verification"))
        blocked=next(t for t in self.plan() if t["person"]=="D002")["evidence"]
        self.assertTrue(blocked["blocked_review"])
        self.assertFalse(blocked["review_candidate"])
        self.s["journal"].pop()
        self.a["followups"]={"D002":dict(kind="search",last=6)}
        second=next(t for t in self.plan() if t["person"]=="D002")
        self.assertFalse(second["evidence"]["review_candidate"])
        self.assertTrue(second["evidence"]["needs_search"])

    def test_title_and_partial_not_direct(self):
        for i,(txt,partial) in enumerate([("无姓名",False),("测试乙",True),("测试乙",False)]):
            ids=self.cm.store.put("p"+str(i),[dict(id="a"*24,url="https://example.org/p",
                  title="测试乙",summary=txt)],kind="detail",partial=partial)
            self.s["journal"].append(dict(person="D002",slot=7,ids=ids,status="success",op="detail",
                                          value="a"*24,coverage=dict(complete=True)))
            item,_=sched.evidence_state(self.cm,self.s["journal"],"测试乙",7,None)
            self.assertEqual(item["current_named_details"],int(i==2))
            self.assertFalse(item["review_candidate"])

    def test_finished_or_expired_lease_cannot_offer_another_action(self):
        self.a["start"]=sched.iso(-1800)
        self.assertFalse(any(t["actions"] for t in self.plan()))
