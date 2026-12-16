"""Offline before/after audit with simulated turn metadata and no private content."""
from contextlib import closing
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

from psm import retrieval, signals

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools import trial_watch as check


class TrialWatchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r=Path(tmp.name)/"r.sqlite3"
        self.s=Path(tmp.name)/"s.sqlite3"
        self.start=dt.datetime(2030,1,1,10,tzinfo=signals.CST)
        self.task=check.BANK
        self.note="b"*24
        self.deep=dict(feed_id=self.note,load_all_comments=True,limit=20,
                       click_more_replies=True,reply_limit=8,scroll_speed="normal")
        self.shallow=dict(feed_id=self.note,load_all_comments=False)
        self.con=sqlite3.connect(self.r)
        self.addCleanup(self.con.close)
        self.con.executescript(retrieval.SCHEMA)
        with closing(sqlite3.connect(self.s)) as db:
            db.executescript(signals.SCHEMA)

    def at(self,delta):
        return self.start+dt.timedelta(seconds=delta)

    def call(self,num,at,params=None,status="success",old=False,facts=()):
        params=params or self.deep
        key=retrieval.key_for("xhs","get_feed_detail",params)
        if old:
            raw=json.dumps(params,sort_keys=True,separators=(",",":"))
            key=hashlib.sha256(("xhs/get_feed_detail/"+raw).encode()).hexdigest()
        with self.con:
            self.con.execute("""INSERT INTO calls(id,task,provider,tool,started,finished,status,note,cache_key)
                VALUES(?,?,'xhs','get_feed_detail',?,?,?,?,?)""",
                (str(num),self.task,self.at(at).isoformat(),self.at(at+1).isoformat(),status,self.note,key))
            self.con.executemany("INSERT INTO findings VALUES(?,?)",[(str(num),f) for f in facts])

    def report(self,*spans):
        data=[[int(self.at(a).timestamp()),int(self.at(b).timestamp()),n] for a,b,n in spans]
        before=[p.read_bytes() for p in (self.r,self.s)]
        result=check.report(self.r,self.s,self.task,data,self.start,self.at(100),self.at(200))
        self.assertEqual(before,[p.read_bytes() for p in (self.r,self.s)])
        self.assertNotIn(self.note,json.dumps(result))
        return result

    def test_depth_versions_and_nonautomatic_traffic(self):
        self.call(1,3,old=True,facts=["same"])
        self.call(2,10,status="cache")
        self.call(3,43)  # outside a verified automatic turn
        self.call(4,102,status="partial",facts=["same","new"])
        self.call(5,105,self.shallow)
        self.call(6,107,dict(self.deep,limit=91))
        self.call(7,108,status="blocked")
        self.call(8,200)
        result=self.report((0,15,1),(60,62,0),(100,130,3))
        b,a=result["before"],result["after"]
        self.assertEqual((b["turns"],b["mcp_per_turn"],b["mcp_per_active_turn"]),(2,0.5,1))
        self.assertEqual((b["deep"],b["cache"],b["first"]),(1,1,1))
        self.assertEqual((a["blocked"],a["calls"],a["deep"],a["shallow"],a["unclassified"]),(1,3,1,1,1))
        self.assertEqual((a["repeat"],a["repeat_deep"],a["repeat_first_facts"]),(3,1,1))
        self.assertEqual(result["excluded"]["unmatched_xhs"],1)
        self.assertIsNone(b["review_states"])

    def test_missing_data_and_crossing_turns(self):
        self.call(1,99)
        self.assertEqual(self.report((90,101,1))["cross_boundary_turns"],1)
        self.assertTrue(self.report()["after"]["insufficient_data"])
        with self.assertRaises(ValueError):
            self.report((30,4,1))
        self.assertEqual(self.report((120,140,1))["after"]["transport_mismatch_turns"],1)

    def test_review_receipt_and_censoring(self):
        self.task=check.WINTER
        self.call(1,112)
        with self.con:
            for uid,decision,at in [("one","material",130),("two","ignore",205)]:
                self.con.execute("""INSERT INTO note_reviews(ticket,task,note_id,origin,kind,
                  observed_at,decision,decided_at) VALUES(?,?,?,?,?,?,?,?)""",
                  (uid,self.task,self.note if uid=="one" else "a"*24,"1","changed",
                   self.at(113).isoformat(),decision,self.at(at).isoformat()))
        with closing(sqlite3.connect(self.s)) as db,db:
            db.execute("INSERT INTO runs(id,task,at,status) VALUES(1,?,?,'ok')",
                       (self.task,self.at(125).isoformat()))
            db.execute("INSERT INTO watch_receipts VALUES('one',?,?,'job',1)",(self.task,self.note))
            db.execute("INSERT INTO evidence(id,object_id,first_run,fingerprint) VALUES(1,'job',1,'secret')")
            db.execute("""INSERT INTO alerts(object_id,evidence_id,state,updated_at)
                          VALUES('job',1,'acknowledged',?)""",(self.at(140).isoformat(),))
        result=self.report((110,150,1))["after"]
        self.assertEqual(result["review_states"],{"changed_material":1,"changed_pending":1})
        self.assertEqual(result["review_to_ingest"]["median_seconds"],12)
        self.assertEqual(result["ingest_to_ack"]["median_seconds"],15)
        with closing(sqlite3.connect(self.s)) as db,db:
            db.execute("UPDATE alerts SET updated_at=?",(self.at(203).isoformat(),))
        self.assertIsNone(self.report((110,150,1))["after"]["ingest_to_ack"]["median_seconds"])
