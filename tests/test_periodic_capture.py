"""One scoped request and an immutable public response. All SQLite files are disposable."""
from contextlib import closing
from datetime import datetime,timedelta
import json, sys, sqlite3, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from psm import retrieval, research_lane
from psm.evidence_store import EvidenceStore
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import research

TASKS=("state_owned_recruitment","high_match_job_scan","bank_and_cmb_internship","winter_internship","interview_inbox")
URL="https://example.org/notices/1"

class PublicCapture(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db=Path(folder.name)/"temp.db"
        self.clock=datetime.now(retrieval.CST)
        self.scope={"run":"plan1","subject":"notice1"}
        offline=patch("socket.socket.connect",side_effect=AssertionError("offline"))
        offline.start()
        self.addCleanup(offline.stop)
    def begin(self,t=TASKS[0],url=URL,scope=None):
        return retrieval.dispatch(dict(op="begin",provider="web",tool="open",task=t,params=dict(open=[dict(ref_id=url)]),
                                        research_scope=scope or self.scope),self.db,self.clock)
    def local(self,op,t=TASKS[0],scope=None,**kv):
        return research.handle(dict(task=t,scope=scope or self.scope,op=op,**kv),self.db,lambda *_:self.fail())
    def capture(self,ticket,rows,t=TASKS[0],scope=None):
        return self.local("_public_part",t,scope,id=ticket["id"],part=0,total=1,
                          chunk=json.dumps(dict(items=rows),ensure_ascii=False))
    def finish(self,ticket):
        return retrieval.dispatch(dict(op="end",id=ticket["id"],status="success",
                            payload=dict(items=[dict(url=URL,summary="short")])),self.db,self.clock)

    def test_prep_search_rejects_unsafe_urls_per_item_even_in_multiple_parts(self):
        task=TASKS[-1]
        t=retrieval.dispatch(dict(op="begin",task=task,provider="web",tool="search",
            params={"search_query":[{"q":"public assessment"}]},research_scope=self.scope),self.db,self.clock)
        rejected={3,4}
        rows=[dict(url="https://example.org/post/123456789012345678" if n in rejected else URL+str(n),
                   title="DISCARD_ROW" if n in rejected else "模拟公开资料",summary="内容"*260) for n in range(9)]
        wire=json.dumps(dict(items=rows,partial=False),ensure_ascii=False)
        parts=[wire[:1700],wire[1700:3400],wire[3400:]]
        for n,chunk in enumerate(parts):
            res=self.local("_public_part",task,id=t["id"],part=n,total=len(parts),chunk=chunk)
            if n<2:self.assertEqual(res,dict(next=n+1))
        self.assertEqual(res,dict(stored=7,excluded_indices=[3,4]))
        docs=EvidenceStore(self.db,task).observation(t["id"])
        self.assertEqual([doc["url"] for _,doc in docs],[URL+str(i) for i in range(9) if i not in rejected])
        self.assertTrue(all(doc["coverage"]["partial"] for _,doc in docs))
        self.assertNotIn("DISCARD_ROW",str(docs))
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("select count(*) from periodic_parts").fetchone()[0],0)

    def test_single_documents_still_reject_bad_source(self):
        bad="https://example.org/article/123456789012345678"
        for task,op in ((TASKS[-1],"open"),(TASKS[2],"open")):
            args={"search_query":[{"q":"public item"}]} if op=="search" else {"open":[{"ref_id":URL}]}
            t=retrieval.dispatch(dict(op="begin",task=task,provider="web",tool=op,
                params=args,research_scope=self.scope),self.db,self.clock)
            with self.assertRaisesRegex(ValueError,"invalid public result"):
                self.capture(t,[dict(url=bad,summary="discard")],task)
            self.assertEqual(EvidenceStore(self.db,task).refs(t["id"]),[])
            retrieval.dispatch(dict(op="end",id=t['id'],status="unknown"),self.db,self.clock)
            self.clock+=timedelta(hours=4)

    def test_scope_replay_and_foreign_cache(self):
        first=self.begin()
        self.capture(first,[dict(url=URL,summary="材料"*400+"办理方式",title="公告")])
        self.finish(first)
        self.assertEqual(self.begin()["status"],"recorded")
        doc=self.local("page",id=first["id"])["documents"][0]
        quote=self.local("excerpt",id=first["id"],key=doc["key"],hint="办理")["excerpts"][0]
        self.assertIn("办理",self.local("verify",id=first["id"],**quote)["proof"]["quote"])
        for other in (TASKS[1],TASKS[2]):
            with self.assertRaises(ValueError):self.local("verify",t=other,id=first["id"],**quote)
            hit=self.begin(other)
            self.assertEqual(hit["status"],"cache")
            self.assertNotIn("payload",hit)
            self.assertEqual(self.local("page",other,id=hit["id"])["gap"],"no_saved_text")
        self.clock+=timedelta(hours=1)
        later=dict(self.scope,run="plan2")
        second=self.begin(scope=later)
        self.capture(second,[dict(url=URL,summary="岗位资格更正")],scope=later)
        self.finish(second)
        self.assertEqual(self.local("page",scope=later,id=second["id"])["comparison"]["previous"],first["id"])

    def test_unsettled_cannot_be_read_or_resent(self):
        ticket=self.begin()
        self.local("_public_part",id=ticket["id"],part=0,total=2,chunk='{"items":[')
        with self.assertRaises(ValueError):
            self.local("_public_part",id=ticket["id"],part=1,total=2,chunk=']}',scope=dict(self.scope,subject="other"))
        self.assertEqual(self.begin()["reason"],"unresolved_request")
        with self.assertRaises(ValueError):self.local("page",id=ticket["id"])
        self.assertEqual(EvidenceStore(self.db,TASKS[0]).refs(ticket["id"]),[])

    def test_unbound_unknown_is_not_reissued_under_new_binding(self):
        first=retrieval.dispatch(dict(op="begin",task=TASKS[0],provider="web",tool="open",
                                  params={"open":[{"ref_id":URL}]}),self.db,self.clock)
        retrieval.dispatch(dict(op="end",id=first["id"],status="unknown"),self.db,self.clock)
        self.clock+=timedelta(hours=4)
        out=self.begin()
        self.assertEqual((out["status"],out.get("reason")),("blocked","unresolved_request"))
        self.assertNotIn("id",out)

    def test_announcements_and_public_prep(self):
        for task in TASKS[:2]:
            self.assertEqual(self.begin(task,"https://www.zhihu.com/question/1")["status"],"skipped")
        for task in ("hainan666","public_search_manual"):
            with self.assertRaises(ValueError):self.begin(task)
        for query in ("同学@example.org 面试","验证码 123456","个人简历 面试","收件箱内容"):
            with self.assertRaises(ValueError):
                retrieval.dispatch(dict(op="begin",task=TASKS[-1],provider="web",tool="search",research_scope=self.scope,
                                   params={"search_query":[{"q":query}]}),self.db,self.clock)

    def test_full_receipt_requires_supported_source(self):
        t=self.begin()
        with self.assertRaises(ValueError):
            self.capture(t,[dict(url="https://www.xiaohongshu.com/explore/demo",summary="不属于该任务")])
        with self.assertRaises(ValueError):
            self.local("_public_part",id=t["id"],part=2,total=3,chunk="bad")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("select count(*) from calls").fetchone()[0],1)

    def test_retained_evidence_survives_expiry_and_restore(self):
        first=self.begin()
        empty_size=self.db.stat().st_size
        body="资格"*1100+"更正依据"
        self.capture(first,[dict(url=URL,summary=body,title="长公告")])
        self.finish(first)
        doc=self.local("page",id=first["id"])["documents"][0]
        excerpt=self.local("excerpt",id=first["id"],key=doc["key"],hint="更正")["excerpts"][0]
        self.clock+=timedelta(days=2)
        second=self.begin(scope=dict(self.scope,run="next"))
        duplicate=dict(url=URL,summary=body,title="长公告")
        self.capture(second,[duplicate],scope=dict(self.scope,run="next"))
        self.finish(second)
        restored=self.db.with_name("recovered.db")
        with closing(sqlite3.connect(self.db)) as src,closing(sqlite3.connect(restored)) as dest:
            self.assertEqual(src.execute("select count(*) from ev_versions").fetchone()[0],1)
            self.assertEqual(src.execute("select count(*) from ev_calls").fetchone()[0],2)
            self.assertIsNone(src.execute("select 1 from cache where origin=?",(first["id"],)).fetchone())
            src.backup(dest)
            self.assertEqual(dest.execute("PRAGMA quick_check").fetchone()[0],"ok")
            self.assertEqual(dest.execute("select count(*) from periodic_parts").fetchone()[0],0)
        print("synthetic database bytes before/after/backup",empty_size,self.db.stat().st_size,restored.stat().st_size)
        self.db=restored
        proof=self.local("verify",id=first["id"],**excerpt)["proof"]
        self.assertTrue(proof["quote"].endswith("更正依据"))

    def test_spent_budget_is_never_a_reason_to_add_a_provider(self):
        for task in TASKS:
            allowed=retrieval.dispatch({"op":"policy","task":task},self.db,self.clock)["bound_sources"]
            self.assertEqual(set(map(tuple,allowed)),{("web","search"),("web","open"),
                ("web","click"),("web","find"),("web","screenshot"),
                ("firecrawl","firecrawl_search"),("firecrawl","firecrawl_scrape")})
        for provider in ("xhs","zhihu"):
            tool="search_feeds" if provider=="xhs" else "zhihu_search"
            denied=retrieval.dispatch(dict(op="begin",task=TASKS[0],provider=provider,tool=tool,
                              research_scope=self.scope,params={}),self.db,self.clock)
            self.assertEqual(denied["reason"],"provider_disabled")
        self.assertFalse(self.db.exists())

    def test_bound_note_revision_and_same_count_reply_across_windows(self):
        import hashlib
        from psm import note_watch
        def fp(s):return hashlib.sha256(s.encode()).hexdigest()
        for task,note in zip(TASKS[2:4],("ab"*12,"cd"*12)):
            previous=None
            for i,body in enumerate(("请等通知","二编，正在递补，需核实","二编，正在递补，需核实")):
                self.clock+=timedelta(hours=3)
                scope=dict(run="round"+str(i),subject="note1")
                begin=dict(op="begin",task=task,provider="xhs",tool="get_feed_detail",
                           params=dict(feed_id=note,load_all_comments=True),research_scope=scope)
                ticket=retrieval.dispatch(begin,self.db,self.clock)
                self.assertEqual(ticket["status"],"running")
                rows=[dict(id=note,title="公开讨论",summary=body,comment_count=2,
                           url="https://www.xiaohongshu.com/explore/"+note)]
                reply="仅收到补录征询" if i<2 else "本批另有通知"
                comments=[dict(id="a",text="询问进度"),dict(id="b"+str(int(i==2)),parent_id="a",text=reply)]
                self.local("_capture",task,scope,id=ticket["id"],kind="detail",items=rows,comments=comments)
                output=retrieval.dispatch(dict(op="end",id=ticket["id"],status="success",
                    note_meta=dict(body_hash=fp(body),title_hash=fp("公开讨论"),core_hash=fp(body),
                                   deep=True,long=False,tail="",cues=""),
                    payload=dict(items=rows,comments=comments)),self.db,self.clock)
                view=self.local("_project",task,scope,result=output)
                self.assertIn("ticket",view["post"],(i,task,view["post"]))
                self.assertEqual(view["post"]["ticket"],output["post"]["ticket"])
                if i:
                    self.assertEqual(view["comparison"]["previous"],previous)
                    self.assertIn("text" if i==1 else "comments",view["comparison"]["fields"])
                if i==2:self.assertEqual(view["delta"]["new"],["b1"])
                cid=previous=ticket["id"]
                row=self.local("excerpt",task,scope,id=cid,key=view["documents"][0]["key"],hint=reply)["excerpts"][0]
                ref=self.local("verify",task,scope,id=cid,ref=row["ref"],quote=row["quote"])["proof"]
                self.assertEqual((ref["parent_id"],ref["quote"]),("a",reply))
                self.assertEqual(retrieval.dispatch(begin,self.db,self.clock)["status"],"recorded")
                with closing(sqlite3.connect(self.db)) as db,db:
                    db.row_factory=sqlite3.Row
                    note_watch.resolve(db,task,view["post"]["ticket"],"ignore",self.clock,self.db.parent/"fixture.db")
