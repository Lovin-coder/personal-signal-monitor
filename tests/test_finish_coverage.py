"""Verified receipts and real periodic finish on disposable state. No installed host."""
from contextlib import closing
from pathlib import Path
import sys,sqlite3,tempfile,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"examples"))
from p1_cases import Fixture,pr,ops,DAY,MINUTE


class Coverage(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.f=Fixture(tmp.name)
        self.f.__enter__()
        self.addCleanup(self.f.stack.close)

    def read(self,task):
        f=self.f
        i=ops.TASKS.index(task)
        r=f.state(task)["current"]
        one=ops.export(f.rt,f.host,f.as_of)["records"][i]
        two=ops.export_v2(f.rt,f.host,f.as_of)["records"][i]
        self.assertEqual(one["phase"],two["phase"])
        self.assertEqual(one["evidence"],two["evidence"])
        return r,two

    def test_winter(self):
        f=self.f
        a=f.scenario(pr.WINTER,"winter_partial")
        r,x=self.read(pr.WINTER)
        self.assertEqual(r["metrics"]["captured"],23)
        self.assertEqual(r["metrics"]["usable"],3)
        self.assertEqual(r["metrics"]["details"],0)
        self.assertEqual(r["outcome"],"partial")
        self.assertEqual((r["reported_outcome"],r["metrics"]["scan_status"]),("ok","ok"))
        self.assertEqual(a["action"],"INSUFFICIENT")
        self.assertEqual((x["phase"],x["evidence"]),("incomplete",dict(coverage="partial",items=23)))
        self.assertEqual([x["isolation"][k] for k in ("received","accepted","rejected")],[30,23,7])
        self.assertEqual(x["business"]["ledger"],"committed")
        self.assertEqual(x["business"]["notification"],"silent")
        self.assertEqual(f.command(pr.WINTER)["action"],"SKIP")
        self.assertNotIn("first_verified",f.state(pr.WINTER))
        with self.assertRaises(ValueError):f.write(pr.WINTER,r["run"])
        with closing(sqlite3.connect(f.ledger)) as db:
            self.assertEqual(db.execute("SELECT status FROM runs").fetchall(),[("ok",)])
            self.assertEqual(db.execute("SELECT count(*) FROM scheduled_scans").fetchone()[0],1)

    def test_bank(self):
        a=self.f.scenario(pr.BANK,"bank_gap")
        r,x=self.read(pr.BANK)
        self.assertEqual(r["metrics"]["attempts"],6)
        self.assertEqual(r["metrics"]["new_items"],1)
        self.assertEqual(r["outcome"],"partial")
        self.assertEqual(r["reported_outcome"],"ok")
        self.assertEqual(r["metrics"]["scan_status"],"ok")
        self.assertEqual((x["phase"],x["evidence"]["coverage"]),("incomplete","partial"))
        self.assertEqual((x["business"]["notification"],x["business"]["ledger"]),("confirmed","committed"))
        self.assertEqual(a["action"],"INSUFFICIENT")

    def test_empty_and_all_filtered(self):
        self.f.scenario(pr.WINTER,"empty")
        self.f.scenario(pr.BANK,"all_filtered")
        a,b=self.read(pr.WINTER)
        c,d=self.read(pr.BANK)
        self.assertEqual((b["phase"],b["evidence"]["coverage"]),("closed","complete"))
        self.assertEqual((d["phase"],d["evidence"]["coverage"]),("incomplete","partial"))
        self.assertEqual((a["outcome"],c["outcome"]),("ok","partial"))
        self.assertFalse(self.f.state(pr.WINTER).get("passed"))
        self.assertEqual(d["isolation"]["reason"],"all_filtered")

    def test_no_occurrence_is_not_a_pass_or_a_gap(self):
        f=self.f
        task=pr.WINTER
        key=f.command(task)["run"]
        f.collect(task,key,"search_feeds",0,0)
        checks=dict.fromkeys(pr.CRITERIA[task],"unknown")
        checks.update(watch="pass",review="pass")
        action=f.finish(task,key,checks)
        r,x=self.read(task)
        self.assertEqual(action["action"],"INSUFFICIENT")
        self.assertEqual((r["outcome"],x["phase"],x["evidence"]["coverage"]),("ok","closed","complete"))
        self.assertEqual(r["checks"],checks)
        self.assertFalse(f.state(task).get("passed"))
        self.assertNotIn("first_verified",f.state(task))

    def advance(self):
        f=self.f
        f.clock=DAY.replace(hour=17)+MINUTE
        f.as_of=DAY.replace(hour=17)+8*MINUTE
        with closing(sqlite3.connect(f.host)) as c,c:
            c.execute("UPDATE automations SET last_run_at=?,next_run_at=?,next_run_nominal_at=?",
                (int((f.clock-MINUTE).timestamp()*1000),int((DAY.timestamp()+86400)*1000),int((DAY.timestamp()+86400)*1000)))

    def test_passes_can_accumulate_on_separate_substantive_rounds(self):
        f=self.f
        task=pr.WINTER
        for n,applicable in enumerate(({"terms","channel","review","watch"},{"housing","review","watch"})):
            if n:self.advance()
            key=f.command(task)["run"]
            f.collect(task,key,"detail",term=str(n))
            checks={k:"pass" if k in applicable else "unknown" for k in pr.CRITERIA[task]}
            a=f.finish(task,key,checks)
            state=f.state(task)
            if not n:
                self.assertEqual(set(state.get("passed",[])),applicable)
                self.assertNotIn("housing",state["passed"])
                self.assertEqual(a["action"],"INSUFFICIENT")
            else:
                self.assertEqual(set(state["passed"]),pr.CRITERIA[task])
                self.assertEqual(a["action"],"ACCEPTED")

    def test_unknown_and_omitted_checks_do_not_create_progress(self):
        for task,checks in ((pr.BANK,dict.fromkeys(pr.CRITERIA[pr.BANK],"unknown")),(pr.SOE,{})):
            f=self.f
            key=f.command(task)["run"]
            f.collect(task,key,"detail" if task==pr.BANK else "open")
            self.assertEqual(f.finish(task,key,checks)["action"],"INSUFFICIENT")
            self.assertFalse(f.state(task).get("passed"))
            self.assertNotIn("first_verified",f.state(task))
            self.assertNotEqual(self.read(task)[1]["evidence"]["coverage"],"complete")

    def test_authoritative_supplement_and_no_ratio_threshold(self):
        f=self.f
        for task in (pr.FIT,pr.SOE,pr.BANK,pr.WINTER,pr.PREP):
            key=f.command(task)["run"]
            f.collect(task,key,"search",10,1)
            f.collect(task,key,"detail" if task in (pr.WINTER,pr.BANK) else "open",term="body")
            a=f.finish(task,key)
            r,x=self.read(task)
            self.assertEqual(a["action"],"ACCEPTED" if task==pr.PREP else "NEXT_WINDOW")
            self.assertEqual((r["outcome"],x["phase"],x["evidence"]["coverage"]),("ok","closed","complete"))
            self.assertEqual(x["isolation"]["reason"],"filtered")
            self.assertEqual(x["isolation"]["rejected"],9)

    def test_empty_requires_real_receipts_and_applicable_checks(self):
        f=self.f
        for task in (pr.BANK,pr.SOE,pr.WINTER,pr.PREP):
            key=f.command(task)["run"]
            checks=dict.fromkeys(pr.CRITERIA[task],"pass")
            if task==pr.BANK:
                f.collect(task,key,"search",0,0)
            if task==pr.WINTER:
                f.collect(task,key,"search_feeds",0,0)
                checks["watch"]="unknown"
            if task==pr.PREP:
                f.collect(task,key,"search",0,0)
                with closing(sqlite3.connect(f.gate)) as db,db:
                    db.execute("DELETE FROM receipt_counts")
            f.finish(task,key,checks)
            r,x=self.read(task)
            self.assertEqual((r["outcome"],x["phase"]),("partial","incomplete"))
            self.assertNotIn("first_verified",f.state(task))

    def test_current_detail_partial_and_wrong_object_cache_do_not_replace_original(self):
        f=self.f
        f.collect(pr.SOE,"older","open",subject="foreign")
        key=f.command(pr.SOE)["run"]
        self.assertEqual(f.collect(pr.SOE,key,"open")["status"],"cache")
        f.finish(pr.SOE,key)
        r,x=self.read(pr.SOE)
        self.assertEqual(x["evidence"]["items"],0)
        self.assertIn("unverified_cache",r["incomplete"])
        key=f.command(pr.BANK)["run"]
        f.collect(pr.BANK,key,"detail",status="partial")
        f.finish(pr.BANK,key)
        r,x=self.read(pr.BANK)
        self.assertEqual((r["metrics"]["captured"],r["metrics"]["details"]),(1,0))
        self.assertEqual(x["evidence"]["coverage"],"partial")

    def test_valid_same_subject_cache_is_usable_but_not_a_fresh_trial(self):
        f=self.f
        task=pr.FIT
        f.collect(task,"older","open")
        key=f.command(task)["run"]
        hit=f.collect(task,key,"open")
        self.assertEqual(hit["status"],"cache")
        self.assertEqual(f.finish(task,key)["action"],"INSUFFICIENT")
        r,x=self.read(task)
        self.assertEqual(r["metrics"]["attempts"],0)
        self.assertEqual((r["outcome"],x["evidence"]["coverage"]),("ok","complete"))
        self.assertNotIn("first_verified",f.state(task))
        self.assertEqual(x["isolation"]["received"],"unobserved")

    def test_cross_run_and_damaged_material(self):
        f=self.f
        for task in (pr.FIT,pr.SOE):
            key=f.command(task)["run"]
            f.collect(task,"wrong" if task==pr.FIT else key,"open")
            if task==pr.SOE:
                with closing(sqlite3.connect(f.gate)) as db,db:
                    db.execute("UPDATE ev_versions SET digest='invalid' WHERE scope=?",(task,))
            self.assertEqual(f.finish(task,key)["action"],"INSUFFICIENT")
            r,x=self.read(task)
            self.assertEqual(x["evidence"]["coverage"],"partial")
            self.assertEqual(x["evidence"]["items"],0)

    def test_long_term_preserves_delivery_and_never_reopens_write(self):
        f=self.f
        import json
        target=ops.paths(f.rt,4)[1]
        target.write_text(json.dumps(dict(task=pr.WINTER,mode="accepted",accepted_run="prior")),encoding="utf8")
        self.assertEqual(f.scenario(pr.WINTER,"winter_partial")["action"],"LONG_TERM")
        r,x=self.read(pr.WINTER)
        self.assertEqual(r["outcome"],"partial")
        self.assertEqual(f.state(pr.WINTER)["mode"],"accepted")
        self.assertEqual(x["phase"],"incomplete")
        self.assertEqual(f.command(pr.WINTER)["action"],"SKIP")
        self.assertEqual(f.state(pr.WINTER)["failures"],0)
        self.assertEqual(f.state(pr.WINTER)["accepted_run"],"prior")

    def test_cannot_upgrade_either_business_or_reported_failure(self):
        f=self.f
        for task,ledger,report,expected in ((pr.SOE,"failed","ok","failed"),(pr.FIT,"ok","failed","failed"),
                (pr.WINTER,"partial","ok","partial"),(pr.BANK,"ok","partial","partial")):
            key=f.command(task)["run"]
            f.collect(task,key,"detail" if task in (pr.BANK,pr.WINTER) else "open")
            result=f.finish(task,key,ledger=ledger,report=report)
            self.assertEqual(result["action"],"INSUFFICIENT")
            r,x=self.read(task)
            self.assertEqual((r["reported_outcome"],r["metrics"]["scan_status"],r["outcome"]),(report,ledger,expected))
            self.assertEqual(x["phase"],"incomplete")
            self.assertNotIn("first_verified",f.state(task))

    def test_unresolved_holds_writes_and_login_is_not_empty(self):
        f=self.f
        self.assertEqual(f.scenario(pr.WINTER,"blocked")["action"],"STOP_RECONCILE")
        row=self.read(pr.WINTER)[1]
        self.assertIs(row["isolation"]["next_allowed"],False)
        self.assertEqual(f.command(pr.WINTER)["action"],"RECONCILE")
        with closing(sqlite3.connect(f.ledger)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0],0)
        key=f.command(pr.BANK)["run"]
        f.collect(pr.BANK,key,"detail",status="login")
        self.assertEqual(f.finish(pr.BANK,key)["action"],"INSUFFICIENT")
        r,row=self.read(pr.BANK)
        self.assertIn("source_restricted",r["incomplete"])
        self.assertEqual(row["isolation"]["reason"],"restricted")
        self.assertIsNot(row["isolation"]["next_allowed"],True)
        self.assertEqual(row["phase"],"incomplete")

    def test_public_prep_without_trigger_or_ledger(self):
        f=self.f
        f.ledger.unlink()
        with closing(sqlite3.connect(f.gate)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM calls").fetchone()[0],0)
        self.assertEqual(ops.export_v2(f.rt,f.host,f.as_of)["records"][5]["phase"],"waiting")
        self.assertEqual(f.scenario(pr.PREP,"all_filtered")["action"],"INSUFFICIENT")
        self.assertEqual(self.read(pr.PREP)[1]["evidence"]["coverage"],"partial")
        self.assertFalse(f.ledger.exists())

    def test_no_legacy_promotion_without_a_required_detail(self):
        s=dict(task=pr.BANK,mode="trial")
        key="cycle-1"
        pr.start(s,key,{})
        pr.checkpoint(s,key)
        metrics=dict(scans=1,captured=9,details=0,web_bodies=1,usable=1,new_items=0,
                     duplicates=0,unresolved=0,violations=0,scan_status="ok")
        self.assertEqual(pr.finish(s,key,dict(outcome="ok",checks=dict.fromkeys(pr.CRITERIA[pr.BANK],"pass")),
                                   metrics),"INSUFFICIENT")
        self.assertEqual(s["current"]["outcome"],"partial")
        self.assertNotIn("first_verified",s)

    def test_real_gap_blocks_completing_a_previous_set_of_passes(self):
        f=self.f
        task=pr.BANK
        key=f.command(task)["run"]
        f.collect(task,key,"detail")
        self.assertEqual(f.finish(task,key)["action"],"NEXT_WINDOW")
        self.advance()
        key=f.command(task)["run"]
        f.collect(task,key,"detail",term="next")
        checks=dict.fromkeys(pr.CRITERIA[task],"pass")
        checks["reply"]="gap"
        self.assertEqual(f.finish(task,key,checks)["action"],"INSUFFICIENT")
        self.assertEqual(f.state(task)["mode"],"trial")
        self.assertEqual(f.state(task)["current"]["outcome"],"partial")

    def test_no_material_or_login_cannot_be_rescued_by_diagnostics(self):
        f=self.f
        task=pr.SOE
        key=f.command(task)["run"]
        f.collect(task,key,"search",status="error")
        r=f.finish(task,key)
        self.assertEqual(r["action"],"INSUFFICIENT")
        state,row=self.read(task)
        self.assertIn("source_unavailable",state["incomplete"])
        self.assertEqual(row["evidence"]["coverage"],"partial")
        self.assertEqual(state["metrics"]["coverage_facts"]["empty"],False)