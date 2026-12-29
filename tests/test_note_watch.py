"""Synthetic time, local databases and public placeholders. No account access."""
from contextlib import closing
import datetime as dt
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from psm import note_watch as w, retrieval as r, signals

NOTE = 'e' * 24
SECOND = 'd' * 24
BANK, WINTER = w.BANK, w.WINTER
URL = "https://www.xiaohongshu.com/explore/" + NOTE
CLI = Path(__file__).resolve().parents[1] / "run_psm.py"


def fingerprint(text):
    return sha256(text.encode("utf8")).hexdigest()


class WatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "retrieval.sqlite3"
        self.ledger = self.root / "signals.sqlite3"
        self.now = dt.datetime(2030,1,1,10,50,tzinfo=r.CST)

    def move(self, hours):
        self.now += dt.timedelta(hours=hours)

    def rpc(self, op, **kw):
        return r.dispatch(dict(op=op,**kw),self.db,self.now)

    def plan(self, task=BANK, **kw):
        return self.rpc("watch_plan",task=task,**kw)

    def get(self, task=BANK, deep=True, note=NOTE, **kw):
        return self.rpc("begin", task=task,provider="xhs",tool="get_feed_detail",
                        params={"feed_id":note,"load_all_comments":deep},**kw)

    def read(self, text="等待通知", title="讨论", task=BANK, note=NOTE, deep=True,
             comments=(), partial=False, core=None, meta=True):
        a = self.get(task,deep,note)
        self.assertEqual(a["status"],"running")
        info = dict(body_hash=fingerprint(text),title_hash=fingerprint(title),
                    core_hash=fingerprint(core or title+text),deep=deep,long=len(text)>520,
                    tail=text[-240:] if len(text)>520 else "",cues="")
        return self.rpc("end",id=a["id"],status="partial" if partial else "success",
                        payload=dict(items=[dict(id=note,title=title,summary=text[:520],comment_count=len(comments))],
                                     comments=list(comments)),note_meta=info if meta else None)

    def config(self,level="P0",task=BANK,note=NOTE,depth="deep"):
        return self.rpc("watch_set", task=task,note=note,priority=level,depth=depth,reason="核实二批")

    def resolve(self,token,decision="ignore",task=BANK):
        with closing(sqlite3.connect(self.db)) as db,db:
            db.row_factory=sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            return w.resolve(db,task,token,decision,self.now,self.ledger)

    def cli(self,*args,task=BANK,ok=True):
        result=subprocess.run([sys.executable,"-B","-X","utf8",str(CLI),"watch","--db",str(self.db),
                               "--task",task,*args],encoding="utf8",capture_output=True)
        self.assertEqual(result.returncode,0 if ok else 1,result.stderr)
        return json.loads(result.stdout if ok else result.stderr)

    def ingest(self, ticket, **extra):
        item=dict(kind="progress",key="示例/科技/录用",title="录用进度",url=URL,
                  summary="有人自述收到通知",change="二批",watch_ticket=ticket)
        item.update(extra)
        with closing(sqlite3.connect(self.ledger)) as db,db:
            db.row_factory=sqlite3.Row
            db.executescript(signals.SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            return signals.ingest(db,dict(task=BANK,status="ok",items=[item]), self.now.isoformat())

    def test_tail_recovery_and_two_phase_replay(self):
        text="背景"*800
        first=self.read(text)
        self.resolve(first["post"]["ticket"])
        self.move(2)
        result=self.read(text+"。二编：已收到 offer")
        self.assertEqual(result["post"]["fields"],["body"])
        self.assertEqual(result["post"]["revision"],2)
        ticket=result["post"]["ticket"]
        self.assertIn("offer",self.cli("show",ticket)["detail"]["after"]["tail"])
        self.assertEqual(self.get()["status"],"cache")
        self.assertEqual(len(self.cli("pending")),1)
        self.cli("resolve",ticket,"material",ok=False)
        record=self.ingest(ticket)
        self.assertEqual(record["alerts"],1)
        # The process exits between business commit and acknowledgement.
        self.assertEqual(self.cli("pending")[0]["recorded_run"],record["run_id"])
        self.assertEqual(self.ingest(ticket,summary="换一种表述",change="another")["new_items"],0)
        with self.assertRaises(ValueError):
            self.ingest(ticket,url=URL[:-1]+"d")
        self.cli("resolve",ticket,"ignore",ok=False)
        self.cli("resolve",ticket,"material")
        self.assertTrue(self.cli("resolve",ticket,"material")["replay"])
        self.assertFalse(self.cli("pending"))
        self.assertEqual(self.cli("list")[0]["last_reviewed_revision"],2)
        self.assertEqual(self.cli("list")[0]["priority"],"P0")
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM alerts").fetchone()[0],1)

    def test_cache_does_not_rewind_and_two_independent_consumers(self):
        first=self.read()
        self.resolve(first["post"]["ticket"])
        shared=self.get(WINTER)
        self.assertEqual(shared["status"],"cache")
        self.resolve(shared["post"]["ticket"],task=WINTER)
        self.config("P2",task=WINTER,depth="first")
        self.move(0.1)
        second=self.read(text="补充，已签约",deep=False)
        self.assertEqual(second["post"]["revision"],2)
        self.assertEqual(self.get(cache_only=True)["status"],"blocked")
        self.assertEqual(self.get(WINTER,deep=False)["status"],"cache")
        a,=self.plan()["pending"]
        b,=self.plan(WINTER)["pending"]
        self.assertNotEqual(a["ticket"],b["ticket"])
        self.resolve(a["ticket"])
        self.assertEqual(self.plan()["pending"],[])
        self.assertEqual(self.plan(WINTER)["pending"],[b])
        self.move(1)
        self.assertNotIn("ticket",self.read(text="补充，已签约")["post"])

    def test_same_count_replacement_edit_hidden_reply_and_no_false_deletion(self):
        root=dict(id="c1",text="有通知吗")
        child=dict(id="c2",parent_id="c1",text="我等着")
        self.resolve(self.read(comments=[root,child])["post"]["ticket"])
        self.move(2)
        replaced=self.read(comments=[root,dict(child,id="c3",text="今天收到")])
        self.assertEqual(replaced["delta"]["new"],["c3"])
        self.assertEqual(replaced["post"]["kind"],"unchanged")
        self.assertEqual(self.plan()["pending"][0]["kind"],"comments")
        ticket=replaced["post"]["ticket"]
        self.assertEqual(len(self.cli("show",ticket)["detail"]["comments"]),2)
        self.resolve(ticket)
        self.move(2)
        hidden=self.read(comments=[],partial=True)
        self.assertEqual(hidden["delta"]["new"],[])
        self.assertNotIn("ticket",hidden["post"])
        self.move(2)
        changed=self.read(comments=[root,dict(child,text="收到录用")])
        self.assertEqual(changed["delta"]["edited"],["c2"])
        self.assertEqual(len(self.plan()["pending"]),1)

    def test_count_only_cosmetic_and_reverted_text(self):
        row=self.read()
        self.resolve(row["post"]["ticket"])
        self.move(2)
        cosmetic=self.read(text="等待通知！",core="讨论等待通知")
        self.assertEqual(cosmetic["post"]["kind"],"cosmetic")
        self.assertFalse(self.plan()["pending"])
        self.move(2)
        rev2=self.read(title="已截止")
        self.assertIn("title",rev2["post"]["fields"])
        self.move(2)
        rev3=self.read()
        self.assertEqual(rev3["post"]["revision"],3)
        with self.assertRaises(ValueError):
            self.resolve(rev3["post"]["ticket"])
        self.resolve(rev2["post"]["ticket"])
        self.resolve(rev3["post"]["ticket"])
        self.assertFalse(self.plan()["pending"])

    def test_cadence_and_demotion_only_after_three_complete_due_reads(self):
        self.resolve(self.read()["post"]["ticket"])
        self.config()
        self.move(1)
        self.assertFalse(self.plan()["due"])
        self.get(cache_only=True)
        self.move(1)
        self.assertEqual(self.plan()["due"][0]["priority"],"P0")
        self.read(deep=False)
        self.assertTrue(self.plan()["due"])
        self.read(partial=True)
        self.assertEqual(self.cli("list")[0]["unchanged_count"],0)
        for level,hours in [("P0",2),("P1",8),("P2",48)]:
            for _ in range(3):
                self.move(hours)
                self.assertEqual(self.plan()["due"][0]["priority"],level)
                self.read()
        self.assertEqual(self.cli("list")[0]["status"],"paused")
        self.config()
        self.assertEqual(len(self.plan()["due"]),1)
        self.cli("close",NOTE)
        self.move(72)
        self.assertFalse(self.plan()["due"])

    def test_policy_and_candidate_merge(self):
        self.resolve(self.read(task=WINTER,deep=False)["post"]["ticket"],task=WINTER)
        self.config("P0",WINTER,depth="first")
        self.move(4)
        p=self.plan(WINTER,candidates=[NOTE,SECOND,NOTE,SECOND])
        self.assertEqual(p["screen"],[SECOND])
        self.assertEqual(p["already_tracked"],[NOTE])
        self.assertEqual(len(p["due"]),1)
        self.assertEqual(p["slot"],"14:15")
        self.assertEqual(p["suggested_max"],5)
        self.assertEqual(self.plan()["suggested_max"],7)
        for task in ("high_match_job_scan","other"):
            with self.assertRaises(ValueError):
                self.plan(task)
        with self.assertRaises(ValueError):
            self.plan(candidates=["bad"])
        with self.assertRaises(ValueError):
            self.config(note=SECOND)

    def test_ignored_low_value_replies_count_after_decision_only(self):
        self.resolve(self.read()["post"]["ticket"])
        self.config()
        for i in range(3):
            self.move(2)
            post=self.read(comments=[dict(id=f"c{i}",text="同问")])["post"]
            self.assertEqual(self.cli("list")[0]["priority"],"P0")
            self.resolve(post["ticket"])
        self.assertEqual(self.cli("list")[0]["priority"],"P1")

    def test_failed_scan_rolls_back_receipt_then_cannot_ack(self):
        token = self.read()["post"]["ticket"]
        with closing(sqlite3.connect(self.ledger)) as db:
            db.row_factory=sqlite3.Row
            db.executescript(signals.SCHEMA)
            with self.assertRaises(ValueError),db:
                signals.ingest(db,dict(task=BANK,status="ok",items=[
                    dict(kind="progress",key="demo",title="示例",url=URL,watch_ticket=token),
                    dict(kind="invalid")]),self.now.isoformat())
            self.assertEqual(db.execute("SELECT count(*) FROM watch_receipts").fetchone()[0],0)
        with self.assertRaises(ValueError):
            self.resolve(token,"material")

    def test_seed_is_repeatable_and_does_not_replay_legacy_excerpts(self):
        old=self.read(meta=False)
        self.assertEqual(old["post"]["kind"],"unavailable")
        self.cli("seed",NOTE,"P0","deep","旧帖核对")
        self.assertFalse(self.cli("seed",NOTE,"P2","first","不要覆盖")["seeded"])
        self.assertEqual(self.cli("list")[0]["priority"],"P0")
        self.assertFalse(self.cli("pending"))
        self.move(2)
        first=self.read()
        self.assertEqual(first["post"]["kind"],"baseline")
        self.assertEqual(first["post"]["revision"],1)

    def test_failures_and_malformed_hash_cannot_change_existing_snapshot(self):
        self.resolve(self.read()["post"]["ticket"])
        self.move(2)
        ticket=self.get()
        with self.assertRaises(ValueError):
            self.rpc("end",id=ticket["id"],status="success",
                     payload={"items":[{"id":NOTE,"title":"已录用"}]},note_meta={"body_hash":"secret"})
        self.rpc("end",id=ticket["id"],status="timeout")
        self.assertFalse(self.plan()["pending"])
        self.assertEqual(self.cli("list")[0]["revision"],1)

    def test_missing_body_keeps_prior_revision_and_journals_visible_reply(self):
        self.resolve(self.read()["post"]["ticket"])
        self.move(2)
        response=self.read(meta=False,comments=[dict(id="cid1",text="新消息",parent_id="root")])
        self.assertTrue(response["payload"]["partial"])
        self.assertEqual(response["payload"]["coverage"]["unverified_parents"],1)
        self.assertFalse(response["payload"]["coverage"]["complete"])
        post=response["post"]
        self.assertEqual(post["kind"],"unavailable")
        entry=self.cli("show",post["ticket"])
        self.assertTrue(entry["detail"]["body_missing"])
        self.assertEqual(entry["detail"]["comments"][0]["text"],"新消息")
        self.assertEqual(entry["detail"]["after"]["body_excerpt"],"等待通知")
        self.assertEqual(entry["revision"],1)

    def test_watches_are_separate_and_budget_never_negative(self):
        for i in range(r.XHS_TASK_LIMIT):
            event=self.read(note=f"{i:024x}")
            self.resolve(event["post"]["ticket"])
        self.assertEqual(self.plan()["suggested_max"],0)
        self.assertEqual(self.plan(WINTER)["xhs_remaining"],r.policy.XHS_INSTANCE_LIMIT-r.XHS_TASK_LIMIT)
        self.assertEqual(self.plan(WINTER)["pending"],[])
        self.assertEqual(self.get()["reason"],"local_budget")
