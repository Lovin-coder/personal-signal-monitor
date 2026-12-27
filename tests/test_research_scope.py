"""One-off subjects and periodic observations. All connectors are simulated."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from psm import retrieval, research_policy, research_scope
from psm.evidence_store import EvidenceStore
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import research

MANUAL="public_search_manual"
JOBS="sichuan_talent_introduction"
URL="https://example.org/notices/one"


class Subjects(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"test.db"
        self.get=Mock(return_value={"items":[dict(url=URL,title="公告",summary="招两人，额满即止")]})
        guard=patch("socket.socket.connect",side_effect=AssertionError("offline"))
        guard.start()
        self.addCleanup(guard.stop)

    def ask(self,op,run="r1",subject="job-one",task=JOBS,**extra):
        req=dict(task=task,op=op,scope=dict(run=run,subject=subject),**extra)
        return research.handle(req,self.db,self.get)

    def expire(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE cache SET valid=0")
            db.execute("UPDATE search_reservations SET at=0")

    def test_one_off_restart_and_wrong_scope(self):
        request=self.ask("open",task=MANUAL,value=URL)
        cid=request["id"]
        key=request["documents"][0]["key"]
        before=self.db.read_bytes()
        with patch.object(retrieval,"dispatch",side_effect=AssertionError("unexpected upstream")):
            out=self.ask("context",task=MANUAL)
            self.assertEqual((out["mode"],out["receipts"][0]["id"]),("single",cid))
            excerpt=self.ask("excerpt",task=MANUAL,id=cid,key=key)["excerpts"][0]
            self.assertIn("额满",self.ask("verify",task=MANUAL,id=cid,**excerpt)["proof"]["quote"])
            for more in (dict(run="r2"),dict(subject="job-two")):
                for op in ("read","page","verify","brief"):
                    with self.assertRaises(ValueError):
                        self.ask(op,task=MANUAL,id=cid,key=key,ids=[cid],**excerpt,**more)
            with self.assertRaises(ValueError):
                research.handle(dict(task=MANUAL,op="read",id=cid,key=key),self.db,self.get)
        self.assertEqual(self.db.read_bytes(),before)
        self.assertNotIn(b"job-one",before)
        self.assertEqual(self.ask("open",task=MANUAL,run="r2",value=URL)["gap"],"no_saved_text")
        self.assertEqual(self.get.call_count,1)

    def test_idempotent_after_ttl_and_unknown_outcome(self):
        first=self.ask("open",value=URL)
        self.expire()
        again=self.ask("open",value=URL)
        self.assertEqual((again["status"],again["id"]),("recorded",first["id"]))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM search_reservations").fetchone()[0],1)
        self.get.side_effect=RuntimeError("unknown")
        with self.assertRaises(RuntimeError):
            self.ask("open",run="r2",value=URL)
        self.assertEqual(self.ask("context",run="r2")["step"],"RECONCILE")
        for r in ("r2","r3"):
            self.assertEqual(self.ask("open",run=r,value=URL)["reason"],"unresolved_request")
        self.assertEqual(self.get.call_count,2)

    def test_periodic_cache_is_not_new_and_compare_only_complete_text(self):
        first=self.ask("open",value=URL)
        self.assertEqual(first["comparison"]["state"],"first")
        second=self.ask("open",run="r2",value=URL)
        self.assertEqual(second["comparison"]["state"],"cache")
        self.assertEqual(second["documents"],first["documents"])
        other=self.ask("open",subject="other",value=URL)
        self.assertEqual(other["gap"],"no_saved_text")
        self.assertFalse({"origin","delta","post","documents"} & other.keys())
        self.expire()
        same=self.ask("open",run="r3",value=URL)
        self.assertEqual(same["comparison"]["state"],"unchanged")
        self.expire()
        self.get.return_value=dict(items=[dict(url=URL,summary="缺页")],partial=True)
        partial=self.ask("open",run="r4",value=URL)
        self.assertEqual(partial["comparison"]["state"],"incomplete")
        self.expire()
        self.get.return_value=dict(items=[dict(url=URL,title="公告",summary="更正为招三人")])
        newer=self.ask("open",run="r5",value=URL)
        diff=newer["comparison"]
        self.assertEqual((diff["state"],diff["previous"],diff["fields"]),("changed",same["id"],["text"]))
        self.assertEqual(self.ask("page",run="r5",id=newer["id"])["comparison"],diff)
        self.assertEqual(self.ask("page",id=first["id"])["comparison"]["state"],"first")
        self.assertEqual(self.ask("context",run="r5")["total"],1)
        self.assertEqual(self.get.call_count,4)

    def test_all_scheduled_bindings_and_no_batch_bypass(self):
        for name,policy in research_policy.TASKS.items():
            if policy.mode!="scheduled":
                continue
            self.db=self.db.with_name(name+".db")
            r=self.ask("find",task=name,value="公开简章")
            self.assertEqual(r["comparison"]["state"],"discovery")
            self.assertEqual(self.ask("context",task=name)["mode"],"periodic")
        with self.assertRaises(ValueError):
            self.ask("open",task="phd_admissions",value=URL)
        with self.assertRaises(ValueError):
            self.ask("open",subject="somebody@example.org",value=URL)
        self.assertEqual(self.get.call_count,7)

    def test_trigger_type_and_execution_mode_are_separate(self):
        def info(name):
            return retrieval.dispatch(dict(op="policy",task=name),self.db)
        batch=info("phd_admissions")
        self.assertEqual(batch["mode"],"manual")
        self.assertEqual(batch["research"],dict(mode="batch",entry="leased_runner",operations=[]))
        self.assertEqual(info(MANUAL)["research"]["mode"],"single")
        for name in retrieval.ANNOUNCEMENT_TASKS:
            case=info(name)["research"]
            self.assertEqual(case["mode"],"periodic")
            self.assertEqual(set(case["operations"]),{"find","open","tavily","extract",
                "web_find","web_click","pdf_page","image","document"})
        self.assertFalse(self.db.exists())

    def test_interrupted_before_capture_and_read_only_empty(self):
        self.assertEqual(self.ask("context")["step"],"NO_RECEIPTS")
        self.assertFalse(self.db.exists())
        req=dict(op="begin",provider="baidu_fetch",tool="baidu_web_fetch",params={"url":URL},
                 task=JOBS,research_scope=dict(run="r1",subject="job-one"))
        r=retrieval.dispatch(req,self.db)
        self.assertEqual(self.ask("context")["unresolved"],[r["id"]])
        self.assertEqual(self.ask("open",value=URL)["reason"],"unresolved_request")
        self.get.assert_not_called()
        self.assertEqual(EvidenceStore(self.db,JOBS).refs(r["id"]),[])

    def test_same_task_different_source_and_new_object(self):
        original=self.ask("open",value=URL)
        self.expire()
        other=self.ask("open",subject="job-two",run="r2",value=URL)
        self.assertEqual(other["comparison"]["state"],"first")
        self.assertEqual(other["documents"][0]["key"],original["documents"][0]["key"])
        self.expire()
        self.get.return_value={"items":[dict(url=URL+"/next",summary="另一个原文")]}
        out=self.ask("open",run="r3",value=URL+"/next")
        self.assertEqual(out["comparison"]["state"],"first")

    def test_same_run_concurrency_and_atomic_binding(self):
        retrieval.dispatch({"op":"status"},self.db)
        original=research_scope.attach
        def fail(*args):
            original(*args)
            raise sqlite3.OperationalError("disk full")
        with patch.object(research_scope,"attach",side_effect=fail),self.assertRaises(sqlite3.OperationalError):
            self.ask("open",value=URL)
        self.get.assert_not_called()
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM calls").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM search_reservations").fetchone()[0],0)
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _: self.ask("open",value=URL),range(2)))
        self.assertEqual(self.get.call_count,1)
        self.assertEqual(len({r["id"] for r in results}),1)
        self.assertIn("success",[r["status"] for r in results])
        self.assertEqual(self.ask("context")["total"],1)

    def test_announcement_gap_scoped_at_admission_and_local_read(self):
        req=dict(op="begin",provider="xhs",tool="search_feeds",params={"keyword":"公告"},
                 task="hainan666",research_scope=dict(run="r1",subject="job-one"))
        self.assertEqual(retrieval.dispatch(req,self.db)["reason"],"announcement_gap_required")
        self.assertFalse(self.db.exists())
        admitted=retrieval.dispatch(dict(req,announcement_gap="window"),self.db)
        cid=admitted["id"]
        args=dict(task="hainan666",announcement_gap="window")
        capture=dict(id=cid,kind="search",items=[{"url":URL,"title":"开放时间"}])
        with self.assertRaises(ValueError):
            self.ask("_capture",subject="other",**args,**capture)
        self.ask("_capture",**args,**capture)
        retrieval.dispatch(dict(op="end",id=cid,status="success",payload={"items":capture["items"]}),self.db)
        self.assertEqual(self.ask("page",id=cid,**args)["total"],1)
        for gap in ("rules",None):
            with self.assertRaises(ValueError):
                self.ask("page",id=cid,task="hainan666",announcement_gap=gap)

    def test_older_unknown_is_visible_without_reopening_it(self):
        first=self.ask("find",value="搜索")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE calls SET status='unknown' WHERE id=?",(first["id"],))
        for i in range(6):
            self.expire()
            self.ask("find",value=f"独立搜索{i}")
        page=self.ask("context")
        self.assertEqual(page["step"],"RECONCILE")
        self.assertEqual(page["unresolved"],[first["id"]])
        self.assertEqual(len(page["receipts"]),6)
        self.assertEqual(self.ask("context",page=2)["receipts"][0]["id"],first["id"])
