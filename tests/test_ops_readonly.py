"""Synthetic host and status sources only. No access to an installed scheduler or mailbox."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from psm import ops_readonly as ops
from psm.ops_snapshot import validate

ROOT = Path(__file__).resolve().parents[1]
DAY = datetime(2031, 3, 1, 11, 0, tzinfo=ops.BEIJING)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
TRAP = "NEVER_FORWARD_THIS_TEXT"


def ms(t):
    return int(t.timestamp() * 1000) if t else None


def save(p, value, modified):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(value,ensure_ascii=False),encoding="utf8")
    os.utime(p,(modified.timestamp(),modified.timestamp()))


def make_host(db, idx, last=None, upcoming=DAY, jitter=0):
    db.execute("DELETE FROM automations WHERE id=?",(f"sample{idx}",))
    db.execute("INSERT INTO automations VALUES(?,?,?,?,?,?,?,?)",(
        f"sample{idx}", "ACTIVE", "heartbeat", ms(last), ms(upcoming+jitter*MINUTE), ms(upcoming),
        "FREQ=DAILY;BYHOUR=11,17;BYMINUTE=0;BYSECOND=0", TRAP))


def make_state(i, t=None, outcome="ok", phase=None):
    state = dict(mode="trial", task=ops.TASKS[i])
    if not i:
        state.update(first=ops.stamp(DAY), rounds=[])
    if t is None:
        return state
    if i:
        checks=[None,("identity","allocation","channel","review"),
                ("identity","cross_task","qualification","review"),
                ("revision","reply","stage","watch"),("terms","housing","channel","watch","review"),
                ("public_only","source","uncertainty")]
        state["current"]=dict(run=t.strftime("cycle-%Y%m%d-%H%M"),phase=phase or "finished",
                              before=dict(seq=1,last=1),outcome=outcome,
                              checks=dict.fromkeys(checks[i],"pass"),
                              metrics=dict(attempts=3,usable=3,duplicates=0,unresolved=0,captured=3,
                                           web_bodies=1,details=int(i>=3),scans=int(i!=5),new_items=0))
    else:
        state["rounds"].append(dict(slot=ops.stamp(t),run=t.strftime("sc37-%Y%m%d-%H%M"),
            state=phase or "done",started=ops.stamp(t),ended=ops.stamp(t+3*MINUTE),outcome=outcome,
            observations=dict(jobs=0,checked=0,fields=1,cited=1),checks={"original":"pass"},
            coverage=["成都","绵阳","南充","德阳"],gaps=[],incomplete=[],matched=1,bound_results=2,
            before=dict(highrun=1,high=1),
            metrics=dict(statuses=dict(success=2),calls=2,attempts=2,pending=0,uncertain=0,
                         duplicate_requests=0,duplicate_alerts=0,runs=[dict(id=2,status="ok",alerts=0,new_items=0)])))
    return state


class ReadOnly(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp=Path(tmp.name)
        self.rt=self.tmp/"runtime"
        self.db=self.tmp/"home/sqlite/codex.db"
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("""CREATE TABLE automations(id,status,kind,last_run_at,next_run_at,
                          next_run_nominal_at,rrule,prompt)""")
            for i in range(6):
                b,s=ops.paths(self.rt,i)
                save(b,dict(id=f"sample{i}",private=TRAP),DAY-HOUR)
                save(s,make_state(i),DAY-HOUR)
                make_host(db,i,DAY-timedelta(days=1),jitter=i-3)
        self.at=DAY-30*MINUTE

    def export(self):
        data=ops.export(self.rt,self.db,self.at)
        self.assertEqual(data["version"],"l5-readonly-1")
        self.assertEqual(tuple(r["case_id"] for r in data["records"]),ops.IDS)
        self.assertNotIn(TRAP,json.dumps(data))
        self.assertNotIn("sample",json.dumps(data))
        for r in data["records"]:
            if len(r)>3:
                validate({k:v for k,v in r.items() if k!="phase"})
        return data["records"]

    def heartbeat(self,i,last=DAY,upcoming=DAY+6*HOUR,jitter=0):
        with closing(sqlite3.connect(self.db)) as db,db:
            make_host(db,i,last,upcoming,jitter)

    def set_state(self,i,state,when=DAY+4*MINUTE):
        save(ops.paths(self.rt,i)[1],state,when)

    def test_six_initial_schedules_and_timezone(self):
        rows=self.export()
        self.assertEqual({r["phase"] for r in rows},{"before_first"})
        self.assertTrue(all(r["generation"]==203103011100 for r in rows))
        self.assertTrue(all(r["host"]["online"]=="unobserved" for r in rows))
        self.assertTrue(all(r["host"]["triggered"] is not True for r in rows))
        self.assertEqual(self.export(),rows)
        self.at=self.at.astimezone(timezone.utc)
        self.assertEqual(self.export(),rows)

    def test_early_late_and_waiting_for_state(self):
        self.at=DAY-5*MINUTE
        self.heartbeat(1,last=self.at)
        self.set_state(1,make_state(1,DAY,phase="collect"),self.at)
        result=self.export()[1]
        self.assertEqual(result["phase"],"active")
        self.assertIs(result["host"]["triggered"],True)
        self.at=DAY+6*MINUTE
        self.heartbeat(2,last=DAY+5*MINUTE)
        self.assertEqual(self.export()[2]["phase"],"waiting")
        self.set_state(2,make_state(2,DAY),self.at)
        self.assertEqual(self.export()[2]["phase"],"closed")
        self.at=DAY+30*MINUTE
        self.heartbeat(3,last=DAY+25*MINUTE)
        self.set_state(3,make_state(3,DAY),self.at)
        self.assertIs(self.export()[3]["host"]["triggered"],True)

    def test_end_is_exclusive_and_no_missing_without_online_evidence(self):
        self.at=DAY+ops.GRACE
        self.heartbeat(1,last=None)
        row=self.export()[1]
        self.assertEqual(row["phase"],"incomplete")
        self.assertNotEqual(row["host"]["coverage"],"complete")
        self.assertNotEqual(row["business"]["ledger"],"committed")
        self.assertNotEqual(row["host"]["online"],True)
        self.assertNotEqual(row["retrieval"]["inflight"],0)

    def test_stale_active_and_previous_day_do_not_credit_new_slot(self):
        self.at=DAY+30*MINUTE
        self.heartbeat(1)
        state=make_state(1,DAY,phase="collect")
        for k in ("metrics","outcome","checks"):state["current"].pop(k)
        self.set_state(1,state,DAY+2*MINUTE)
        row=self.export()[1]
        self.assertEqual((row["phase"],row["observed_at"]),("active",ops.stamp(DAY+2*MINUTE)))
        self.at=DAY+timedelta(days=1,minutes=27)
        self.heartbeat(1,last=DAY,upcoming=DAY+timedelta(days=1,hours=6))
        self.set_state(1,make_state(1,DAY))
        row=self.export()[1]
        self.assertEqual(row["generation"],203103021100)
        self.assertNotEqual(row["phase"],"closed")
        self.assertNotEqual(row["business"]["ledger"],"committed")
        self.assertNotEqual(row["host"]["triggered"],True)

    def ledger(self,alerts=0,note=None,duplicate=False,has_hits=False):
        with closing(sqlite3.connect(self.rt/"signals.sqlite3")) as db,db:
            db.executescript("""
                CREATE TABLE runs(id INTEGER PRIMARY KEY,task,at,status,new_items,alerts,error);
                CREATE TABLE evidence(id INTEGER PRIMARY KEY,first_run,summary);
                CREATE TABLE hits(run_id,evidence_id);
                CREATE TABLE alerts(evidence_id,state,receipt);
            """)
            for i in range(5):
                n=i+2
                db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?)",
                    (n,ops.TASKS[i],ops.stamp(DAY+MINUTE),"ok",int(has_hits),alerts,TRAP))
                if has_hits:
                    db.execute("INSERT INTO hits VALUES(?,?)",(n,n))
                    db.execute("INSERT INTO evidence VALUES(?,?,?)",(n,n,TRAP))
                    if note:
                        db.execute("INSERT INTO alerts VALUES(?,?,?)",(n,note,TRAP))
            if duplicate:
                db.execute("INSERT INTO runs VALUES(8,?,?,?,?,?,?)",
                    (ops.TASKS[1],ops.stamp(DAY+3*MINUTE),"ok",0,0,TRAP))

    def settled(self):
        self.at=DAY+3*HOUR
        for i in range(6):
            self.heartbeat(i)
            self.set_state(i,make_state(i,DAY))

    def test_all_six_closed_even_after_300_seconds_empty_business(self):
        self.settled()
        self.ledger()
        for i,row in enumerate(self.export()):
            self.assertEqual(row["phase"],"closed",i)
            self.assertEqual(row["observed_at"],row["as_of"])
            self.assertEqual(row["host"]["coverage"],"complete")
            self.assertEqual(row["host"]["online"],"unobserved")
            self.assertEqual(row["evidence"]["coverage"],"complete")
            self.assertEqual(row["business"]["ledger"],"na" if i==5 else "committed")
            self.assertEqual(row["business"]["page"],"na")
            self.assertEqual(row["business"]["notification"],"na" if i in (2,5) else "silent")
            self.assertEqual(row["retrieval"]["receipt_generation"],"unobserved")
            self.assertEqual(row["retrieval"]["match"],"unobserved")
            self.assertEqual((row["retrieval"]["inflight"],row["retrieval"]["unresolved"]),(0,0))

    def test_pending_and_unresolved_not_overridden_by_ledger(self):
        self.settled()
        self.ledger(1,"uncertain",has_hits=True)
        data=make_state(1,DAY)
        data["current"]["metrics"]["unresolved"]=1
        self.set_state(1,data)
        before=self.export()[1]
        self.assertEqual(before["retrieval"]["unresolved"],"unobserved")
        self.assertEqual(before["retrieval"]["inflight"],"unobserved")
        self.assertEqual(before["phase"],"incomplete")
        with closing(sqlite3.connect(self.rt/"retrieval.sqlite3")) as db,db:
            db.execute("CREATE TABLE calls(task,status,started,finished,cache_key)")
            for status in ("success","unknown"):
                db.execute("INSERT INTO calls VALUES(?,?,?,?,?)",(ops.TASKS[1],status,ops.stamp(DAY+MINUTE),
                    ops.stamp(DAY+2*MINUTE),TRAP))
        rows=self.export()
        self.assertEqual(rows[1]["retrieval"]["inflight"],0)
        self.assertEqual(rows[1]["retrieval"]["unresolved"],1)
        self.assertEqual(rows[1]["business"],dict(ledger="committed",page="unobserved",notification="uncertain"))
        self.assertEqual(rows[1]["phase"],"incomplete")
        self.assertEqual(rows[4]["phase"],"incomplete")
        self.assertEqual(rows[4]["business"]["page"],"unobserved")

    def test_duplicate_ledger_and_duplicate_slots(self):
        self.settled()
        self.ledger(duplicate=True)
        s=make_state(0,DAY)
        s["rounds"]*=2
        self.set_state(0,s)
        for r in self.export()[:2]:
            self.assertEqual(r["phase"],"incomplete")
            self.assertIs(r["retrieval"]["duplicate"],True)

    def test_interview_has_no_private_reads(self):
        self.at=DAY+2*HOUR
        self.heartbeat(5)
        with patch.object(ops,"ledger_status",side_effect=AssertionError):
            current=self.export()[5]
            self.assertEqual(current["phase"],"waiting")
            self.assertEqual(set(current["business"].values()),{"na"})
            self.set_state(5,make_state(5,DAY))
            self.assertEqual(self.export()[5]["phase"],"closed")

    def test_broken_binding_is_one_three_key_exception(self):
        b,s=ops.paths(self.rt,2)
        b.write_text("{}",encoding="utf8")
        result=self.export()
        self.assertEqual(result[2],dict(case_id="X00000003",version="v1",phase="unobserved"))
        self.assertEqual(sum(r["phase"]=="before_first" for r in result),5)
        for change in (dict(extra=1),dict(phase="closed"),dict(version="v2"),dict(case_id=ops.IDS[1])):
            bad=self.export()
            bad[2].update(change)
            with self.assertRaises((KeyError,ValueError)):
                ops.verify(dict(version=ops.FORMAT,as_of=ops.stamp(self.at),records=bad))

    def test_invalid_summary_with_valid_schedule_and_no_private_leak(self):
        self.set_state(0,{"mode":TRAP,"first":TRAP})
        out=self.export()
        self.assertEqual(out[0]["phase"],"unobserved")
        self.assertEqual(out[0]["generation"],203103011100)
        self.assertEqual(len(out[0]),len(ops.FIELDS)+1)

    def test_triggered_does_not_imply_a_finished_scan_or_a_manual_stop(self):
        self.at=DAY+HOUR
        self.heartbeat(0)
        state=make_state(0,DAY,phase="stopped")
        state["mode"]="stopped"
        self.set_state(0,state)
        rows=self.export()
        self.assertEqual(rows[0]["phase"],"incomplete")
        self.assertIsNot(rows[0]["executor"]["manual_stop"],True)
        self.assertNotEqual(rows[0]["evidence"]["coverage"],"complete")

    def test_readonly_sqlite_and_missing_cli(self):
        with closing(ops.open_readonly(self.db,{"automations":{"id"}})) as db:
            for sql in ("SELECT prompt FROM automations","UPDATE automations SET status='ACTIVE'","CREATE TABLE x(k)"):
                with self.assertRaises(sqlite3.DatabaseError):db.execute(sql)
        root=self.tmp/"clean"
        (root/"tools").mkdir(parents=True)
        shutil.copyfile(ROOT/"tools/ops_export.py",root/"tools/ops_export.py")
        proc=subprocess.run([sys.executable,"-I","-B","-X","utf8","tools/ops_export.py"],cwd=root,
                            capture_output=True,timeout=5)
        self.assertNotEqual(proc.returncode,0)
        self.assertEqual(proc.stderr,b"")
        self.assertEqual(json.loads(proc.stdout)["records"],[ops.missing(i) for i in range(6)])

    def test_empty_scan_with_bound_success_and_no_hits(self):
        self.settled()
        self.ledger()
        item=make_state(1,DAY)
        item["current"]["metrics"].update(web_bodies=0,captured=0)
        self.set_state(1,item)
        row=self.export()[1]
        self.assertEqual(row["business"],dict(ledger="committed",page="na",notification="silent"))
        self.assertEqual(row["evidence"]["items"],0)
        self.assertNotEqual(row["evidence"]["coverage"],"complete")

    def test_only_a_subset_of_checks_is_not_complete(self):
        self.settled()
        item=make_state(1,DAY)
        item["current"]["checks"]={"identity":"pass"}
        self.set_state(1,item)
        self.assertNotEqual(self.export()[1]["evidence"]["coverage"],"complete")

    def test_missing_scan_or_no_matched_host_trigger_cannot_pass(self):
        self.settled()
        item=make_state(1,DAY)
        item["current"]["metrics"]["scans"]=0
        self.set_state(1,item)
        self.heartbeat(2,last=DAY-HOUR*24)
        for r in self.export()[1:3]:
            self.assertNotEqual(r["phase"],"closed")
            self.assertNotEqual(r["evidence"]["coverage"],"complete")

    def test_true_manual_hold_overrides_a_success_and_bad_field_is_isolated(self):
        self.settled()
        first=make_state(0,DAY)
        first["rounds"][0]["metrics"]["statuses"]=[]
        self.set_state(0,first)
        held=make_state(1,DAY)
        held["current"]["manual_stop"]=True
        self.set_state(1,held)
        rows=self.export()
        self.assertEqual(rows[0]["phase"],"unobserved")
        self.assertIs(rows[1]["executor"]["manual_stop"],True)
        self.assertNotEqual(rows[1]["phase"],"closed")
        self.assertEqual(sum(r["phase"]=="closed" for r in rows),4)

    def test_current_gateway_partial_inflight_and_unknown_with_committed_scan(self):
        self.at=DAY+12*MINUTE
        self.heartbeat(1)
        state=make_state(1,DAY,phase="cleared")
        state["current"].pop("metrics")
        state["current"].pop("outcome")
        self.set_state(1,state)
        self.ledger()
        with closing(sqlite3.connect(self.rt/"retrieval.sqlite3")) as db,db:
            db.execute("CREATE TABLE calls(task,status,started,finished,cache_key)")
            for status in ("success","running","unknown","quota"):
                db.execute("INSERT INTO calls VALUES(?,?,?,?,?)",(ops.TASKS[1],status,ops.stamp(DAY+MINUTE),
                    ops.stamp(DAY+2*MINUTE) if status!="running" else None,TRAP))
        row=self.export()[1]
        self.assertEqual(row["phase"],"active")
        self.assertEqual(row["business"]["ledger"],"committed")
        self.assertEqual((row["retrieval"]["inflight"],row["retrieval"]["unresolved"]),(1,1))
        self.assertEqual(row["retrieval"]["admission"],"quota")
        self.assertEqual(row["retrieval"]["receipt"],"unobserved")

    def test_ack_is_only_a_business_status(self):
        self.settled()
        self.ledger(1,"acknowledged",has_hits=True)
        row=self.export()[1]
        self.assertEqual(row["business"]["notification"],"confirmed")
        self.assertEqual(row["business"]["page"],"unobserved")
        self.assertEqual(row["retrieval"]["match"],"unobserved")
        self.assertEqual(row["retrieval"]["receipt"],"unobserved")

    def test_old_success_must_not_supersede_newer_active_window(self):
        self.at=DAY+6*HOUR+8*MINUTE
        self.heartbeat(0,last=DAY+6*HOUR,upcoming=DAY+24*HOUR)
        s=make_state(0,DAY)
        s["current"]=dict(slot=ops.stamp(DAY+6*HOUR),run="sc37-20310301-1700",state="collecting",
                          started=ops.stamp(DAY+6*HOUR),pending={"started":ops.stamp(self.at-MINUTE)})
        self.set_state(0,s,self.at-MINUTE)
        row=self.export()[0]
        self.assertEqual(row["generation"],203103011700)
        self.assertEqual(row["phase"],"active")
        self.assertNotEqual(row["business"]["ledger"],"committed")
        self.assertNotEqual(row["retrieval"]["inflight"],1)

    def test_old_active_state_is_not_relabelled_as_a_new_trigger(self):
        self.at=DAY+6*HOUR+21*MINUTE
        self.heartbeat(3,last=DAY+6*HOUR,upcoming=DAY+24*HOUR)
        self.set_state(3,make_state(3,DAY,phase="collect"))
        row=self.export()[3]
        self.assertEqual(row["phase"],"incomplete")
        self.assertEqual(row["generation"],203103011700)
        self.assertEqual(row["business"]["ledger"],"unobserved")

    def test_failed_one_keeps_the_other_five_and_no_receipt_or_prompt(self):
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("UPDATE automations SET rrule=NULL WHERE id='sample4'")
        rows=self.export()
        self.assertEqual(rows[4],ops.missing(4))
        self.assertEqual(sum(r["phase"]=="before_first" for r in rows),5)

    def test_one_real_unknown_versus_one_inflight_for_identical_totals(self):
        self.settled()
        self.ledger()
        with closing(sqlite3.connect(self.rt/"retrieval.sqlite3")) as db,db:
            db.execute("CREATE TABLE calls(task,status,started,finished,note)")
            db.execute("INSERT INTO calls VALUES(?,?,?,?,?)",(ops.TASKS[2],"unknown",
                       ops.stamp(DAY-timedelta(days=1)),None,TRAP))
            for i,status in ((1,"unknown"),(2,"running"),(5,"unknown")):
                db.execute("INSERT INTO calls VALUES(?,?,?,?,?)",
                           (ops.TASKS[i],status,ops.stamp(DAY+MINUTE),None,TRAP))
                summary=make_state(i,DAY)
                summary["current"]["metrics"]["unresolved"]=1
                self.set_state(i,summary)
        result=self.export()
        for i,expected in ((1,(0,1)),(2,(1,0)),(5,(0,1))):
            ret=result[i]["retrieval"]
            self.assertEqual((ret["inflight"],ret["unresolved"]),expected)
            self.assertEqual(result[i]["phase"],"incomplete")

    def test_manual_stop_and_partial_are_not_empty_successes(self):
        self.settled()
        self.ledger()
        for i in range(6):
            s=make_state(i,DAY,outcome="partial")
            self.set_state(i,s)
        for row in self.export():
            self.assertEqual(row["phase"],"incomplete")
            self.assertEqual(row["evidence"]["coverage"],"partial")
            self.assertNotEqual(row["business"]["notification"],"silent")

    def test_valid_alert_pending_and_bad_same_count_do_not_make_a_delivery(self):
        self.settled()
        self.ledger(1,"pending",has_hits=True)
        out=self.export()
        self.assertEqual(out[1]["business"]["notification"],"pending")
        self.assertEqual(out[1]["phase"],"incomplete")
        self.assertEqual(out[2]["business"]["notification"],"na")
        self.assertEqual(out[5]["business"]["notification"],"na")

    def test_local_store_may_not_disclose_payload_and_lock_is_bounded(self):
        with closing(sqlite3.connect(self.db)) as locked:
            locked.execute("BEGIN EXCLUSIVE")
            try:
                result=self.export()
                self.assertEqual(result,[ops.missing(i) for i in range(6)])
            finally:
                locked.rollback()

    def test_synthetic_cli_is_one_object_has_no_side_effects_and_no_tracebacks(self):
        script=self.tmp/"tools/ops_export.py"
        script.parent.mkdir()
        shutil.copyfile(ROOT/"tools/ops_export.py",script)
        source=self.tmp/"src"/"psm"
        source.mkdir(parents=True)
        for name in ("__init__.py","ops_snapshot.py","ops_readonly.py"):
            shutil.copyfile(ROOT/"src"/"psm"/name,source/name)
        def inventory():
            return {p.relative_to(self.tmp):(p.stat().st_mtime_ns,p.read_bytes())
                    for p in self.tmp.rglob("*") if p.is_file()}
        def execute(home):
            before=inventory()
            proc=subprocess.run([sys.executable,"-I","-B","-X","utf8","tools/ops_export.py"],
                 env=dict(os.environ,CODEX_HOME=str(home)),cwd=self.tmp,capture_output=True,timeout=5)
            self.assertEqual(proc.stderr,b"")
            self.assertEqual(len(proc.stdout.splitlines()),1)
            self.assertNotIn(TRAP,proc.stdout.decode())
            self.assertNotIn(str(self.tmp),proc.stdout.decode())
            self.assertEqual(inventory(),before)
            ops.verify(json.loads(proc.stdout))
            return proc.returncode
        self.assertEqual(execute(self.db.parents[1]),0)
        self.assertNotEqual(execute(self.tmp/"does-not-exist"),0)
        self.assertFalse((self.tmp/"does-not-exist").exists())

    def test_no_data_fallback_never_assumes_a_launch(self):
        self.at=DAY+2*HOUR
        self.heartbeat(2,last=None)
        s=make_state(2,DAY)
        s["current"]["phase"]="legacy"
        self.set_state(2,s)
        row=self.export()[2]
        self.assertEqual(row["phase"],"unobserved")
        self.assertEqual(row["business"]["ledger"],"unobserved")

    def test_long_term_sc_current_is_not_its_earlier_trial(self):
        self.settled()
        state=make_state(0,DAY)
        state["mode"]="accepted"
        state["current"]=state["rounds"].pop()
        state["current"]["matched"]=0
        state["current"]["checks"]={}
        self.set_state(0,state)
        row=self.export()[0]
        self.assertEqual(row["phase"],"closed")
        self.assertEqual(row["evidence"]["items"],"unobserved")

    def test_no_late_window_reuse_of_success_with_future_end(self):
        self.at=DAY+5*MINUTE
        self.heartbeat(0)
        s=make_state(0,DAY)
        s["rounds"][0]["ended"]=ops.stamp(DAY+HOUR)
        self.set_state(0,s)
        self.assertNotEqual(self.export()[0]["phase"],"closed")

    def contradiction(self):
        self.settled()
        self.ledger()
        record=make_state(1,DAY)
        record["current"]["metrics"]["unresolved"]=1
        self.set_state(1,record)
        with closing(sqlite3.connect(self.rt/"retrieval.sqlite3")) as db,db:
            db.execute("CREATE TABLE calls(task,status,started,finished,cache_key)")
            for status in ("success","unknown"):
                db.execute("INSERT INTO calls VALUES(?,?,?,?,?)",(ops.TASKS[1],status,ops.stamp(DAY+MINUTE),
                    ops.stamp(DAY+2*MINUTE),TRAP))
        return record

    def test_verified_coverage_with_unsettled_dispatch_is_not_closed(self):
        self.contradiction()
        r=self.export()[1]
        self.assertEqual(r["phase"],"incomplete")
        self.assertEqual(r["business"],dict(ledger="committed",page="na",notification="silent"))
        self.assertEqual((r["retrieval"]["inflight"],r["retrieval"]["unresolved"]),(0,1))
        self.assertEqual(r["evidence"],dict(coverage="complete",items=3))
        self.assertEqual(r["retrieval"]["match"],"unobserved")

    def test_unsettled_cannot_upgrade_other_missing_evidence(self):
        baseline=self.contradiction()
        for field,value in (("outcome","partial"),("manual_stop",True),("phase","cleared"),
                            ("checks",{"identity":"pass"}),("gaps",["attachment"]),
                            ("incomplete",["coverage"]),("phase","stopped")):
            with self.subTest(field=field,value=value):
                data=json.loads(json.dumps(baseline))
                data["current"][field]=value
                self.set_state(1,data)
                self.assertNotEqual(self.export()[1]["evidence"]["coverage"],"complete")
        for key,val in (("scans",0),("captured",0),("web_bodies",0),("duplicates",1),("unresolved",2)):
            with self.subTest(key=key):
                data=json.loads(json.dumps(baseline))
                data["current"]["metrics"][key]=val
                self.set_state(1,data)
                self.assertNotEqual(self.export()[1]["evidence"]["coverage"],"complete")
        self.set_state(1,baseline)
        self.heartbeat(1,last=None)
        self.assertNotEqual(self.export()[1]["evidence"]["coverage"],"complete")
        self.heartbeat(1)
        with closing(sqlite3.connect(self.rt/"signals.sqlite3")) as db,db:
            db.execute("DELETE FROM runs WHERE task=?",(ops.TASKS[1],))
        self.assertNotEqual(self.export()[1]["evidence"]["coverage"],"complete")
