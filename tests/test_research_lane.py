"""Public research and read-only Ops, isolated SQLite and zero upstream traffic."""
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from psm import research_lane as lane, research_ops, research_policy, retrieval
from psm.evidence_store import EvidenceStore, encoded

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
import research

TASK="sichuan_talent_introduction"
MANUAL="public_search_manual"


class Shared(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"test.db"
        self.rows=[dict(url=f"https://example.org/{i}",title=f"公告 {i}",summary="岗位简介"*70)
                   for i in range(20)]
        self.rows[-1]["title"]="计算机学院 补充公告"
        self.fetch=Mock(return_value={"items":self.rows})
        guard=patch("socket.socket.connect",side_effect=AssertionError("no provider"))
        guard.start()
        self.addCleanup(guard.stop)

    def run_request(self,op,task=TASK,**opts):
        return research.handle(dict(task=task,op=op,**opts),self.db,self.fetch)

    def test_all_non_phd_bindings_single_claim(self):
        for name in research_policy.TASKS:
            if name=="phd_admissions":
                with self.assertRaises(ValueError):
                    self.run_request("find",task=name,value="公告")
                continue
            self.db=self.db.with_name(name+".db")
            out=self.run_request("find",task=name,value="公告",name="计算机学院")
            self.assertEqual(out["candidates"][0]["title"],"计算机学院 补充公告")
            self.assertEqual((out["total"],len(out["candidates"])),(20,6))
            hit=self.run_request("find",task=name,value="公告")
            self.assertEqual((hit["status"],hit["origin"]),("cache",out["id"]))
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(db.execute("SELECT count(*),sum(claimed) FROM search_reservations").fetchone(),(1,1))
        self.assertEqual(self.fetch.call_count,len(research_policy.TASKS)-1)

    def test_paging_authentic_quote_and_zero_dispatch(self):
        first=self.run_request("find",value="公告",name="计算机学院")
        db_before=self.db.read_bytes()
        with patch.object(retrieval,"dispatch",side_effect=AssertionError("read dispatched")):
            pages=[self.run_request("page",id=first["id"],page=n,name="计算机学院") for n in range(1,5)]
            self.assertEqual(len({x["key"] for p in pages for x in p["candidates"]}),20)
            self.assertIsNone(pages[-1]["next_page"])
            key=pages[-1]["candidates"][-1]["key"]
            sample=self.run_request("excerpt",id=first["id"],key=key,hint="岗位")["excerpts"][0]
            check=self.run_request("verify",id=first["id"],**sample)["proof"]
            self.assertEqual(check["quote"],sample["quote"])
            self.assertEqual(check["coverage"]["kind"],"search")
            with self.assertRaises(ValueError):
                self.run_request("verify",id=first["id"],ref=sample["ref"],quote="伪造")
            with self.assertRaises(ValueError):
                self.run_request("page",id=first["id"],task=MANUAL)
        self.assertEqual(self.db.read_bytes(),db_before)

    def test_brief_never_hides_pending_on_an_older_page(self):
        first=self.run_request("find",value="公告")
        ids=[first["id"]]+[self.run_request("find",value="公告")["id"] for _ in range(6)]
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE calls SET status='unknown' WHERE id=?",(first["id"],))
        with patch.object(retrieval,"dispatch",side_effect=AssertionError("unexpected dispatch")):
            summary=self.run_request("brief",ids=ids)
            self.assertEqual(summary["step"],"RECONCILE")
            self.assertEqual(summary["unresolved"],[ids[0]])
            self.assertEqual(summary["next_page"],2)
            self.assertEqual(self.run_request("brief",ids=ids,page=2)["receipts"][0]["id"],ids[0])
            with self.assertRaises(ValueError):
                self.run_request("brief",ids=ids,task=MANUAL)

    def test_size_tradeoff(self):
        size=lambda value:len(encoded(value).encode())
        first=self.run_request("find",value="公告",name="计算机学院")
        pages=[first]+[self.run_request("page",id=first["id"],page=n,name="计算机学院") for n in range(2,5)]
        total=sum(map(size,pages))
        self.assertLess(size(first),total)
        self.assertLess(total,first["legacy_bytes"])
        self.db=self.db.with_name("tiny.db")
        self.fetch.return_value={"items":[dict(url="https://example.org/a",title="公告")]}
        tiny=self.run_request("find",value="公告")
        print("UTF-8 bytes: 20 candidates (legacy/first/all pages)",first["legacy_bytes"],size(first),total,
              "single (legacy/first)",tiny["legacy_bytes"],size(tiny))

    def test_preserved_body_with_trailing_evidence_and_scope(self):
        url="https://example.org/a"
        self.fetch.return_value={"items":[dict(url=url,summary="正文"*33500+"录用条件更正 13800000000")]}
        first=self.run_request("open",value=url)
        key=first["documents"][0]["key"]
        proof=self.run_request("excerpt",id=first["id"],key=key,hint="录用条件")
        self.assertIn("录用条件更正",proof["excerpts"][0]["quote"])
        full=self.run_request("read",id=first["id"],key=key)
        self.assertGreater(len(full["document"]["text"]),67000)
        self.assertNotIn(b"13800000000",self.db.read_bytes())
        second=self.run_request("open",task=MANUAL,value=url)
        self.assertEqual((second["status"],second["gap"]),("cache","no_saved_text"))
        self.assertNotIn("documents",second)
        self.assertEqual(self.fetch.call_count,1)

    def test_distinct_empty_partial_and_unconfirmed(self):
        self.fetch.return_value={"items":[]}
        first=self.run_request("find",value="测试")
        self.assertEqual(first["gap"],"empty_search")
        store=EvidenceStore(self.db,TASK)
        with self.assertRaises(ValueError):
            store.put(first["id"],self.rows,kind="search")
        self.fetch.return_value={"items":[],"partial":True}
        partial=self.run_request("tavily",value="测试")
        self.assertEqual(partial["gap"],"incomplete_result")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE calls SET status='unknown' WHERE id=?",(first["id"],))
        with self.assertRaises(ValueError):
            self.run_request("page",id=first["id"])

    def test_unauthorized_and_stale_cannot_verify(self):
        self.assertEqual(self.run_request("open",value="https://www.zhihu.com/topic")["status"],"skipped")
        self.fetch.assert_not_called()
        first=self.run_request("find",value="岗位")
        key=first["candidates"][0]["key"]
        item=self.run_request("excerpt",id=first["id"],key=key)["excerpts"][0]
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE cache SET valid=0")
            db.execute("INSERT INTO circuits VALUES('baidu','login',1,NULL)")
        stale=self.run_request("find",value="岗位")
        self.assertTrue(stale["history_only"])
        with self.assertRaises(ValueError):
            self.run_request("verify",id=stale["id"],**item)

    def test_wrong_receipt_and_damaged_links(self):
        first=self.run_request("find",value="公告")
        key=first["candidates"][0]["key"]
        proof=self.run_request("excerpt",id=first["id"],key=key)["excerpts"][0]
        self.fetch.return_value={"items":[dict(url="https://example.org/z",title="材料")]}
        second=self.run_request("tavily",value="另一项")
        with self.assertRaises(ValueError):
            self.run_request("verify",id=second["id"],**proof)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM ev_calls WHERE call_id=? AND ordinal=19",(first["id"],))
        with self.assertRaises(ValueError):
            self.run_request("page",id=first["id"])

    def test_empty_monitor_does_not_create_a_database(self):
        cmd=[sys.executable,"-B","-X","utf8",str(ROOT/"tools/research_ops.py"),"--db",str(self.db)]
        proc=subprocess.run(cmd,capture_output=True)
        self.assertEqual(json.loads(proc.stdout)["advice"],["UNKNOWN"])
        self.assertFalse(self.db.exists())

    def test_ops_snapshot_does_not_heal_or_emit_content(self):
        self.run_request("find",value="测试")
        now=datetime.now(retrieval.CST)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO circuits VALUES('xhs','verification',1,?)",(now.timestamp()+60,))
            db.execute("INSERT INTO circuits VALUES('xhs_b','verification',1,?)",(now.timestamp()-5,))
            db.execute("INSERT INTO calls(id,task,provider,status,expires) VALUES('expired',?,'xhs','running',0)",(MANUAL,))
        snapshot=self.db.read_bytes()
        report=research_ops.inspect(self.db,now=now)
        self.assertIn("RECONCILE_EXPIRED",report["advice"])
        self.assertEqual(report["tasks"][TASK]["captures"],{"success":1})
        self.assertNotIn("xhs_holds",report["tasks"][TASK])
        self.assertIsNone(report["tasks"][MANUAL]["xhs_holds"]["B"])
        self.assertEqual(report["tasks"][MANUAL]["xhs_holds"]["A"][0],"verification")
        self.assertIn("unconfirmed",encoded(report))
        self.assertNotIn("计算机学院",encoded(report))
        self.assertNotIn("example.org",encoded(report))
        self.assertEqual(snapshot,self.db.read_bytes())

    def test_owner_event_is_advisory_only(self):
        base=dict(owner="idle",manual_stop=False,pending=False,unmerged=False,phase="claimed")
        now=datetime.now(retrieval.CST)
        for override,want in (({},"CHECK_EMPTY_LEASE"),({"manual_stop":True},"HOLD_MANUAL"),
                ({"pending":True},"RECONCILE"),({"owner":"running"},"OBSERVE_OWNER"),
                ({"owner":None},"UNKNOWN"),({"phase":"progress"},"CHECK_CHECKPOINT"),
                ({"retry_at":(now+timedelta(minutes=8)).isoformat()},"WAIT")):
            self.assertEqual(research_ops.event_advice(dict(base,**override),now),want)
        self.assertEqual(research_ops.event_advice({"phase":"claimed"},now),"UNKNOWN")
