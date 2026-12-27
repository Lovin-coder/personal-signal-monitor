"""Only synthetic provider messages and throwaway admission/evidence stores."""
from contextlib import closing
from datetime import datetime,timedelta
import json,sqlite3,tempfile,sys,unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import research
from psm import retrieval, research_policy, evidence_store
from psm.evidence_store import EvidenceStore

BANK="bank_and_cmb_internship"
SC="sichuan_talent_introduction"
PUBLIC=(SC,"state_owned_recruitment","high_match_job_scan")
OTHER=(BANK,"winter_internship","interview_inbox")
APIS=(("bailian","bailian_web_search"),("zhihu","zhihu_search"),("zhihu","global_search"))
URL="https://example.org/notice"
ROWS=[dict(title="公告",url=URL,summary="短摘要",body="报名原文"*240+"后文末句",published_at="2030-01-01",edited_at=1893542400),
      dict(title="另一个",summary="可用线索",url="https://example.org/more"),
      dict(title="无网址",summary="待核"),dict(url="https://example.org/blank")]

class SearchCapture(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)
        self.db=self.folder/"gate.db"
        self.now=datetime(2030,1,1,10,tzinfo=retrieval.CST)
        self.checked=[]
        def allowances(names):
            self.checked.extend(names)
            return {n:dict(total=20,used=0,remaining=20) for n in names}
        for p in (patch('socket.socket.connect',side_effect=AssertionError),
                  patch("psm.zhihu_quota.fetch",side_effect=allowances),
                  patch.object(evidence_store,'time',unittest.mock.Mock(time=lambda:self.now.timestamp()))):
            p.start();self.addCleanup(p.stop)
        self.binding=dict(run="manual-1",subject="a")

    def begin(self,api=0,task=BANK,scope=True,**options):
        p,t=APIS[api]
        return retrieval.dispatch(dict(op="begin",task=task,provider=p,tool=t,params={"query":"测试招聘"},
            research_scope=self.binding if scope else None,**options),self.db,self.now)

    def ask(self,op,task=BANK,scope=None,**kw):
        return research.handle(dict(task=task,scope=scope or self.binding,op=op,**kw),
                               self.db,lambda *_:self.fail())

    def finish(self,cid,status="success",**kw):
        return retrieval.dispatch(dict(op="end",id=cid,status=status,payload=dict(items=[dict(url=URL,title="短")]),**kw),self.db,self.now)

    def capture(self,cid,rows,task=BANK):
        return self.ask("_public_part",task=task,id=cid,part=0,total=1,chunk=json.dumps(
            dict(items=rows,partial=False),ensure_ascii=False))

    def test_search_is_discovery_with_independent_fields(self):
        for i in range(3):
            ticket=self.begin(i);cid=ticket["id"]
            self.assertEqual(self.capture(cid,ROWS)["stored"],4)
            self.finish(cid,"partial")
            page=self.ask("page",id=cid)
            self.assertEqual(page["total"],4)
            candidates=page["candidates"]
            one=next(d for d in candidates if d.get("url")==URL)
            self.assertEqual(one["summary"],"短摘要")
            self.assertEqual(one["date_kind"],"published")
            record=self.ask("read",id=cid,key=one["key"])["document"]
            self.assertTrue(record["text"].endswith("后文末句"))
            self.assertIn("edited_at",record)
            self.assertEqual(record["tool"],APIS[i][1])
            self.assertEqual(record["summary"],"短摘要")
            self.assertFalse(record["coverage"]["original_read"])
            snippet=self.ask("excerpt",id=cid,key=one["key"],hint="短摘要")["excerpts"][0]
            self.assertEqual(self.ask("verify",id=cid,**snippet)["proof"]["field"],"summary")
            snippet=self.ask("excerpt",id=cid,key=one["key"],hint="后文末句")["excerpts"][0]
            self.assertTrue(self.ask("verify",id=cid,**snippet)["proof"]["quote"].endswith("后文末句"))
            for opts in (dict(scope=dict(self.binding,subject="b")),dict(scope=dict(self.binding,run="manual-2")),dict(task=OTHER[1])):
                with self.assertRaises(ValueError):self.ask("verify",id=cid,**opts,**snippet)
            short=next(d for d in candidates if d.get("title")=="另一个")
            self.assertFalse(self.ask("read",id=cid,key=short["key"])["document"]["coverage"]["body_available"])
            self.assertNotIn("date",short)
            self.assertEqual(self.begin(i)["status"],"recorded")
        self.assertEqual(sorted(self.checked),["global_search","zhihu_search"])

    def test_permissions_before_storage(self):
        for t in PUBLIC:
            for i in (1,2):
                self.assertEqual(self.begin(i,t)["reason"],"provider_disabled")
        self.assertFalse(self.db.exists())
        self.assertFalse(self.checked)
        for t in PUBLIC+OTHER:
            for p,k in APIS:
                self.assertEqual(bool(research_policy.periodic_source(t,p,k)),t in OTHER or p=="bailian")
        for t in ("hainan666","phd_admissions","public_search_manual"):
            self.assertIsNone(research_policy.periodic_source(t,*APIS[0]))

    def test_unbound_cache_is_not_an_archive(self):
        first=self.begin(scope=False)
        self.finish(first["id"])
        cache=self.begin()
        self.assertEqual(cache["status"],"cache")
        self.assertNotIn("payload",cache)
        self.assertEqual(self.ask("page",id=cache["id"])["gap"],"no_saved_text")
        self.assertFalse(EvidenceStore(self.db,BANK).refs(first["id"]))

    def test_partial_and_empty_and_unconfirmed(self):
        first=self.begin()
        self.capture(first["id"],[])
        self.finish(first["id"])
        self.assertEqual(self.ask("page",id=first["id"])["gap"],"empty_search")
        ticket=self.begin(1)
        self.capture(ticket["id"],ROWS)
        with self.assertRaises(ValueError):self.ask("page",id=ticket["id"])
        self.finish(ticket["id"],"unknown")
        self.assertEqual(self.begin(1)["reason"],"unresolved_request")
        with self.assertRaises(ValueError):self.ask("page",id=ticket["id"])

    def test_automatic_binding_limited_to_collect(self):
        d=self.folder/"periodic"/BANK
        d.mkdir(parents=True)
        path=d/"state.json"
        for phase in ("collect","finished"):
            path.write_text(json.dumps(dict(task=BANK,mode="trial",current=dict(
                run="cycle-20300101-1000",phase=phase))),"utf8")
            t=self.begin(scope=False,capture_periodic=True)
            if phase=="collect":
                self.assertEqual(t["capture_scope"]["run"],"cycle-20300101-1000")
                self.assertNotIn("测试",t["capture_scope"]["subject"])
            else:self.assertNotIn("capture_scope",t)
            self.finish(t["id"])
            self.now+=timedelta(hours=2)

    def test_community_results_never_enter_announcement_cached_view(self):
        t=self.begin(scope=False)
        data=dict(items=[dict(title="不允许",url="https://www.zhihu.com/question/2"),
                         dict(title="公告",url=URL)])
        retrieval.dispatch(dict(op="end",id=t["id"],payload=data,status="success"),self.db,self.now)
        for task in PUBLIC:
            cached=self.begin(task=task,scope=False)
            self.assertEqual([r["title"] for r in cached["payload"]["items"]],["公告"])
            self.assertTrue(cached["payload"]["partial"])

    def test_redacted_fragments_not_quota_bypass(self):
        t=self.begin(2)
        sample_phone = "138" + "0" * 8
        part=dict(ordinal=0,url="https://example.org/hello?token=private-fixture",title="sample",
                  body="phone " + sample_phone,nickname="do-not-copy",author="individual",summary="mail me@example.org")
        self.ask("_public_part",id=t["id"],part=0,total=2,chunk=json.dumps(dict(items=[part])))
        with closing(sqlite3.connect(self.db)) as c:
            chunk=c.execute("SELECT body FROM periodic_parts").fetchone()[0]
            self.assertFalse(any(x in chunk for x in ("private-fixture",sample_phone,"do-not-copy","individual","me@example.org")))
        self.ask("_public_part",id=t["id"],part=1,total=2,chunk=json.dumps(dict(items=[dict(ordinal=0,body="尾部")])))
        self.finish(t["id"],units=3,unit="points")
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("select units,unit from calls where id=?",(t["id"],)).fetchone(),(3,"points"))
            self.assertEqual(c.execute("select available from zhihu_daily where tool='global_search'").fetchone()[0],19)
        self.assertFalse(any(v in self.db.read_bytes() for v in (b"private-fixture",sample_phone.encode(),b"do-not-copy",b"individual",b"me@example.org")))
