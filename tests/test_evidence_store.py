import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from psm.context_manager import ContextManager
from psm.evidence_store import EvidenceStore, encoded


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"test.db"
        self.store=EvidenceStore(self.path,"phd_admissions")
        self.row=dict(id='a'*24,url="https://www.xiaohongshu.com/explore/"+'a'*24+"?xsec_token=NEVERSAVE",
                      title="测试",summary="正文"*13000+"正文末段 cookie=NEVERSAVE\n后续段落",
                      private="NEVERSAVE",comment_count=2)
        self.comments=[dict(id="root",text="普通评论"),dict(id="child",parent_id="root",
                         text="很长的内容"*400+"末尾修改 13800000000 password=NEVERSAVE")]
        self.cm=ContextManager(self.store)

    def put(self,key="c1"):
        return self.store.put(key,[self.row],self.comments,kind="detail")[0]

    def test_short_reference_is_exact_and_scoped(self):
        eid,=self.store.put("partial",[self.row],self.comments,kind="detail",partial=True)
        journal=[dict(person="D001",status="partial",ids=[eid])]
        index=self.cm.index(journal,"D001")
        key=self.cm.short_keys(index)[eid]
        doc=self.cm.excerpt(index,key,match="末尾修改")
        item=doc["excerpts"][0]
        self.assertEqual(item["parent"],"root")
        self.assertTrue(doc["coverage"]["partial"])
        self.assertEqual(self.cm.verify(self.cm.expand_ref(index,item["ref"]))["quote"],item["quote"])
        self.assertNotIn("NEVERSAVE",encoded(doc))
        with self.assertRaises(ValueError):
            self.cm.expand_ref(self.cm.index(journal,"D002"),item["ref"])
        with self.assertRaises(ValueError):
            self.cm.expand_ref(index,key+":text:1:999999")
        with self.assertRaises(ValueError):
            self.cm.resolve({eid:1,eid[:15]+"a"*52:1},key)

    def test_reranking_pages_no_lost_candidates(self):
        rows=[dict(evidence_id=f"ev_{i:012x}"+"b"*52,title="同校",id=str(i)) for i in range(20)]
        rows[-1]["author"]="目标导师"
        keys=self.cm.short_keys([r["evidence_id"] for r in rows])
        pages=[self.cm.candidates(rows+[rows[0]],keys,name="目标导师",page=i) for i in range(1,5)]
        self.assertEqual(pages[0]["candidates"][0]["id"],"19")
        self.assertEqual(pages[0]["duplicates"],1)
        self.assertEqual(len({r["id"] for p in pages for r in p["candidates"]}),20)
        self.assertIsNone(pages[-1]["next_page"])

    def test_versions_and_precise_excerpt(self):
        eid=self.put()
        self.assertEqual(eid,self.put("c2"))
        self.assertEqual(eid,self.put())
        self.row["summary"]="更正"
        with self.assertRaises(ValueError): self.put()
        second=self.put("c3")
        self.assertNotEqual(eid,second)
        self.assertEqual(self.store.read(second,1)["evidence_id"],eid)
        self.assertEqual(self.store.read(eid,2)["text"],"更正")
        self.comments[-1]["text"]+=" 改"
        self.assertEqual(self.store.read(self.put("c4"))["version"],3)
        with patch('socket.socket',side_effect=AssertionError("offline")):
            v=self.cm.project_result('c1',hint="末尾修改")[0]
            self.assertEqual(self.cm.verify(v)["parent_id"],"root")
            self.assertEqual(v["field"],"comments/1")
            self.assertIn("末尾修改",v["quote"])
            self.assertIn("后续段落",self.cm.read(eid,full=True)["text"])
            self.assertEqual(len(self.cm.read(eid,page=2,size=1)["comments"]),1)
            self.assertEqual(self.cm.read(eid,start=0,end=2)["quote"],"正文")
            for evil in (dict(quote="伪造"),dict(version=2),dict(digest="bad"),dict(url="bad")):
                with self.assertRaises(ValueError):self.cm.verify(dict(v,**evil))
        self.assertNotIn(b'NEVERSAVE',self.path.read_bytes())
        self.assertNotIn(b'13800000000',self.path.read_bytes())

    def test_scope_and_failure(self):
        eid=self.put()
        other=EvidenceStore(self.path,"winter_internship")
        for store,ref in ((other,eid),(self.store,'bad'),(self.store,'ev_'+'0'*64)):
            with self.assertRaises(LookupError): store.read(ref)
        self.assertEqual(other.refs('c1'),[])
        with self.assertRaises(LookupError):self.store.read(eid,9)
        with self.assertRaises(ValueError):self.store.put("bad",[self.row,{"url":"file:///tmp"}],kind="web")
        self.assertEqual(self.store.refs("bad"),[])
        with self.assertRaises(sqlite3.Error):EvidenceStore(self.path/"missing","phd_admissions").put("x",[self.row],kind="web")
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE ev_versions SET document='{}'")
        with self.assertRaises(ValueError):self.cm.read(eid)

    def test_usage_and_checkpoint(self):
        self.put()
        self.cm.observe_usage("turn1",input_tokens=101,cached_tokens=56,model_calls=1)
        with self.assertRaises(ValueError):self.cm.observe_usage("turn2",input_tokens=5,cached_tokens=10)
        self.assertFalse(self.cm.plan_compact(checkpoint=1,active_calls=1,used=95,window=100)["suggest"])
        self.assertTrue(self.cm.plan_compact(checkpoint=1,active_calls=0,used=95,window=100)["suggest"])
