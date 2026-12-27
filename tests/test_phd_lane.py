"""Offline connector and failure boundaries, no dependency on the private research tree."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock,patch

from psm import phd_lane as lane
from psm.context_manager import ContextManager, search_candidate
from psm.evidence_store import EvidenceStore


class Capture(unittest.TestCase):
    def test_search_candidate_and_local_citation(self):
        cm = ContextManager(self.store)
        note = "a1" * 12
        row = dict(id=note, url="https://www.xiaohongshu.com/explore/" + note,
                   title="笔记", author="作者", comment_count=12)
        eid, blank = self.store.put("notes", [row, dict(row, title="")], kind="search")
        with patch("psm.retrieval.dispatch", side_effect=AssertionError("unexpected request")):
            cached = lane.view(self.db, dict(id="hit", origin="notes", status="cache"))
            first, second = cached["evidence"]
            self.assertEqual(first, dict(id=note, evidence_id=eid, title="笔记", author="作者"))
            self.assertEqual(second["evidence_id"], blank)
            self.assertEqual(cm.read(eid, full=True)["coverage"]["reported"], 12)
            old = cm.project_result("notes")
            self.assertEqual(cm.verify(old[0]), cm.read(eid, field="title"))
            with self.assertRaises(ValueError):
                cm.verify(old[1])
            with self.assertRaises(ValueError):
                cm.verify(dict(old[0], quote="伪造"))

    def test_web_search_preview_only(self):
        cm = ContextManager(self.store)
        eid, = self.store.put("results", [self.row], kind="search")
        preview, = lane.view(self.db, dict(id="results", status="success"), "重要后半段")["evidence"]
        self.assertEqual(preview["url"], self.url)
        self.assertIn("重要后半段", preview["summary"])
        self.assertLessEqual(len(preview["summary"]), 80)
        self.assertNotIn("quote", preview)
        self.assertEqual(cm.verify(cm.read(eid))["quote"], self.row["summary"])
        self.store.put("page", [self.row], kind="web")
        self.store.put("detail", [self.row], kind="detail")
        for call in ("page", "detail"):
            self.assertEqual(cm.project_result(call), cm.project_result(call, policy=search_candidate))

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"isolated.db"
        self.store=EvidenceStore(self.db,lane.TASK)
        self.url="https://example.org/post"
        self.row={"url":self.url,"summary":"内容"*34000+"重要后半段"}

    def test_capture_then_cache_and_expiry(self):
        fetch=Mock(return_value={"items":[self.row]})
        old=lane.public(self.db,"open",self.url,fetch)
        self.assertLess(len(old["payload"]["items"][0]["summary"]),700)
        current=lane.public(self.db,"open",self.url,fetch)
        self.assertEqual(current["status"],"cache")
        view=lane.view(self.db,current,"重要后半段")["evidence"][0]
        self.assertIn("重要后半段",view["quote"])
        self.assertEqual(fetch.call_count,1)
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("UPDATE cache SET valid=0,discard=0")
        with patch("psm.retrieval.dispatch",side_effect=AssertionError("unexpected request")):
            self.assertEqual(ContextManager(self.store).verify(view)["length"],68005)
            self.assertEqual(self.store.refs(old["id"])[0]["evidence_id"],view["evidence_id"])
        self.assertEqual(EvidenceStore(self.db,"winter_internship").refs(old["id"]),[])

    def test_fail_closed(self):
        with patch.object(EvidenceStore,"put",side_effect=OSError("disk full")),self.assertRaises(RuntimeError):
            lane.public(self.db,"open",self.url,lambda *_:{"items":[self.row]})
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT status FROM calls").fetchone()[0],"unknown")
            self.assertEqual(db.execute("SELECT count(*) FROM cache").fetchone()[0],0)
        self.assertEqual(lane.view(self.db,{"id":"legacy","status":"cache","origin":"absent",
                                          "payload":{"items":[self.row]}})["gap"],"no_saved_text")

    def test_modes_select_only_registered_accounts(self):
        req=dict(op="begin",task=lane.TASK,provider="xhs",tool="search_feeds",xhs_instances=["A","B"])
        for mode,preferred,expected in (("primary",None,["A","B"]),("a-only",None,["A"]),
                ("b-only",None,["B"]),("alternate","A",["A"]),("alternate","B",["B"])):
            with patch.object(lane.retrieval,"dispatch",return_value={}) as dispatch:
                lane.gateway(self.db,req,account_mode=mode,preferred=preferred)
                sent=dispatch.call_args.args[0]
                self.assertEqual(sent["xhs_instances"],expected)
                self.assertFalse(sent["wait"])
                self.assertEqual(sent["xhs_account_isolation"],len(expected)==1)
        self.assertEqual(lane.gateway(self.db,dict(req,xhs_instances=["A"]),account_mode="b-only")["reason"],"unavailable")
        with self.assertRaises(ValueError):
            lane.gateway(self.db,dict(req,retry_of="failed"),account_mode="alternate",preferred="A")

    def test_a_only_isolated_real_gateway_keeps_b_detail_blocked_and_a_hold(self):
        import datetime as dt
        clock=[dt.datetime(2026,12,20,12,tzinfo=lane.retrieval.CST)]
        real=lane.retrieval.dispatch
        def rpc(req,db): return real(req,db,clock[0])
        def tick(): clock[0]+=dt.timedelta(seconds=240)
        def search(term,mode):
            return lane.gateway(self.db,dict(op="begin",task=lane.TASK,provider="xhs",
                tool="search_feeds",params={"keyword":term},xhs_instances=["A","B"]),account_mode=mode)
        def end(ticket,result):
            self.assertEqual(ticket["status"],"running")
            return lane.gateway(self.db,dict(op="end",id=ticket["id"],status=result,
                payload={"items":[{"id":"a1"*12,"title":"fixture"}]}))
        with patch.object(lane.retrieval,"dispatch",side_effect=rpc):
            b_src=search("b source","primary")
            self.assertEqual((b_src["status"],b_src["instance"]),("running","B"))
            end(b_src,"success"); tick()
            a1=search("a first","a-only")
            self.assertEqual((a1["status"],a1["instance"]),("running","A"))
            end(a1,"success"); tick()
            b_fail=search("b fail","primary")
            self.assertEqual((b_fail["status"],b_fail["instance"]),("running","B"))
            end(b_fail,"verification"); tick()
            # B is challenged, but an explicitly isolated A-only search still runs on A.
            a2=search("a independent","a-only")
            self.assertEqual((a2["status"],a2["instance"]),("running","A"))
            end(a2,"success"); tick()
            # A detail bound to a B search must never move to A or be sent to B.
            b_detail=lane.gateway(self.db,dict(op="begin",task=lane.TASK,provider="xhs",
                tool="get_feed_detail",params={"feed_id":"a1"*12,"load_all_comments":False},
                xhs_instances=["A","B"],search_id=b_src["id"]),account_mode="a-only")
            self.assertNotEqual(b_detail["status"],"running")
            self.assertNotEqual(b_detail.get("instance"),"A"); tick()
            clock[0]+=dt.timedelta(seconds=1801)
            a_detail=lane.gateway(self.db,dict(op="begin",task=lane.TASK,provider="xhs",
                tool="get_feed_detail",params={"feed_id":"a1"*12,"load_all_comments":False},
                xhs_instances=["A","B"],search_id=a1["id"]),account_mode="b-only")
            self.assertNotEqual(a_detail["status"],"running")
            a_fail=search("a fail","a-only")
            self.assertEqual((a_fail["status"],a_fail["instance"]),("running","A"))
            end(a_fail,"verification"); tick()
            # A's own verification still blocks A; isolation is not "ignore A".
            a_block=search("a blocked","a-only")
            self.assertEqual(a_block["status"],"blocked")
            self.assertEqual(a_block.get("reason"),"verification")

    def test_parallel_replays_and_rejection(self):
        self.store.put("seed",[self.row],kind="web")
        with ThreadPoolExecutor(4) as pool:
            ids=list(pool.map(lambda n:self.store.put("c"+str(n),[self.row],kind="web")[0],range(10)))
        self.assertEqual(len(set(ids)),1)
        with self.assertRaises(ValueError):
            lane.gateway(self.db,dict(op="begin",task="other",provider="xhs",tool="search_feeds"))
        with self.assertRaises(ValueError):
            lane.gateway(self.db,dict(op="begin",task=lane.TASK,provider="xhs",tool="post_comment_to_feed"))
        with self.assertRaises(ValueError):
            ContextManager(self.store).checkpoint(run="one",slot=1,committed=True,active_calls=1)
