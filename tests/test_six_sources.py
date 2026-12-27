"""Six scheduled public tasks. No credentials, live requests or installed bindings."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime,timedelta
from psm import retrieval, research_policy as policy, sc_jobs, search_budget
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import research

SC=sc_jobs.TASK
ROLES=sorted(policy.SEARCH_TASKS)
URL='https://example.org/official'

class SixSources(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db=Path(d.name)/"gateway.db"
        self.store=Path(d.name)/"evidence.db"
        self.scope=dict(run="next",subject="unit")
        self.sent=[]
        self.clock=datetime.now(retrieval.CST)
        dispatch=retrieval.dispatch
        def gate(req,path):
            self.assertEqual(path,self.db)
            self.clock+=timedelta(seconds=2)
            return dispatch(req,path,self.clock)
        for p in [patch.object(retrieval,"dispatch",gate),patch("socket.socket.connect",side_effect=AssertionError)]:
            p.start()
            self.addCleanup(p.stop)

    def ask(self,task,op,**kw):
        def fetch(provider,tool,params):
            self.sent.append((task,tool))
            return {"items":[dict(url=URL+"/"+task,summary="关键要求"*250+"截止日期")]}
        return research.handle(dict(op=op,task=task,scope=self.scope,**kw), self.db,fetch,
                               trial_store=self.store if task==SC else None)

    def test_all_six_search_fetch_and_resume(self):
        self.assertEqual(len(ROLES),6)
        for task in ROLES:
            with self.subTest(task=task):
                for op in ("find","open","tavily","extract"):
                    value=URL+"/"+task if op in ("open","extract") else "示例 "+task
                    out=self.ask(task,op,value=value)
                    self.assertEqual(out["status"],"success")
                    self.assertEqual(self.ask(task,op,value=value)["status"],"recorded")
                    view=self.ask(task,"page",id=out["id"])
                    if op in ("find","tavily"):
                        self.assertEqual(view["comparison"]["state"],"discovery")
                        self.assertIn("candidates",view)
                    else:
                        key=view["documents"][0]["key"]
                        snippet=self.ask(task,"excerpt",key=key,id=out["id"],hint="截止")["excerpts"][0]
                        proof=self.ask(task,"verify",id=out["id"],**snippet)["proof"]
                        self.assertTrue(proof["quote"].endswith("截止日期"))
        self.assertEqual(len(self.sent),24)
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("select count(*),sum(claimed),sum(units) from search_reservations").fetchone(),(24,24,24))
        with closing(sqlite3.connect(self.store)) as c:
            self.assertEqual(c.execute("select count(*) from search_reservations").fetchone()[0],0)
            self.assertEqual(c.execute("select count(*) from ev_calls").fetchone()[0],4)

    def test_permissions_and_registration(self):
        for task in ROLES:
            self.assertEqual(set(map(tuple,policy.describe(task)["bound_sources"])),set(policy.PERIODIC_SOURCES))
        for task in (SC,"high_match_job_scan","state_owned_recruitment"):
            for op,value in (("tavily","site:zhihu.com 招聘"),("extract","https://www.xiaohongshu.com/a"),
                             ("find","site:xhslink.com 招考"),("open","https://zhihu.com/position"),("extract","https://www.zhihu.com./post")):
                self.assertEqual(self.ask(task,op,value=value)["reason"],"provider_disabled")
            for provider,tool,params in (("web","open",dict(open=[dict(ref_id="https://www.zhihu.com/") ])),
                   ("firecrawl","firecrawl_search",dict(query="site:zhihu.com 示例"))):
                self.assertEqual(retrieval.dispatch(dict(op="begin",task=task,provider=provider,tool=tool,
                    params=params,research_scope=self.scope),self.db)["status"],"skipped")
        self.assertEqual(self.sent,[])
        self.assertFalse(self.db.exists())

    def test_returned_community_rows_excluded_before_storage(self):
        for task in (SC,"high_match_job_scan","state_owned_recruitment"):
            def mixed(*_):
                return dict(items=[dict(url="https://www.zhihu.com./1",summary="forbidden"),
                                   dict(url=URL+"/ok",summary="position")])
            out=research.handle(dict(task=task,op="tavily",scope=self.scope,value="招聘 "+task),
                                self.db,mixed,trial_store=self.store if task==SC else None)
            self.assertEqual(out["status"],"partial")
            self.assertEqual(len(out["candidates"]),1)
            self.assertNotIn(b"forbidden",(self.store if task==SC else self.db).read_bytes())

    def test_zero_capacity_no_fallback(self):
        with patch.dict(search_budget.MONTHLY,tavily=0),patch.dict(search_budget.DAILY,baidu=0,baidu_fetch=0):
            for op in ("find","open","tavily","extract"):
                out=self.ask(SC,op,value=URL if op in ("open","extract") else "模拟")
                self.assertEqual(out["status"],"blocked")
        self.assertFalse(self.sent)
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("select count(*) from search_reservations").fetchone()[0],0)
