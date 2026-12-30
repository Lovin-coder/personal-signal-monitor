"""Disposable detector, workflow and JS tests. No app DB, live services or real scans."""
import json,sqlite3,tempfile,unittest,sys,subprocess
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import trial as t

def human():
    return dict(observations={k:0 for k in "jobs checked fields cited omitted incorrect misattributed wrong_entry repeated_alerts".split()},
                coverage=["成都","绵阳","南充","德阳"],checks={},critical=[],gaps=[])

class TrialTest(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root=Path(d.name).resolve()
        self.slot=t.D(2030,1,1,9,15,tzinfo=t.TZ)
        for label,where in dict(HERE=self.root,GATE=self.root/"gate.db",LEDGER=self.root/"ledger.db",
                    MIRROR=self.root/"mock.json",ARCHIVE=self.root/"archive.db",STATE=self.root/"state.json",
                    HOST=self.root/"host.db",now=lambda:self.slot+t.dt.timedelta(minutes=4)).items():
            change=patch.object(t,label,where);change.start();self.addCleanup(change.stop)
        guard=patch("socket.socket.connect",side_effect=AssertionError("offline only"));guard.start();self.addCleanup(guard.stop)
        dispatch=t.retrieval.dispatch
        def frozen(req,path):
            self.assertEqual(path,t.GATE)
            return dispatch(req,path,t.now())
        clock=patch.object(t.retrieval,"dispatch",frozen);clock.start();self.addCleanup(clock.stop)
        scheduler=dict(id="fixture",name="mock",status="ACTIVE",kind="heartbeat",target_thread_id="thread",
                       rrule="mock",model=None,reasoning_effort=None,notification_policy=None,
                       next_run_nominal_at=int(self.slot.timestamp()*1000))
        (self.root/"backup").mkdir()
        t.dump(self.root/"backup/original.json",dict(automation=scheduler))
        with closing(sqlite3.connect(t.HOST)) as c,c:
            c.execute("CREATE TABLE automations("+",".join(scheduler)+",last_run_at,prompt)")
            c.execute("INSERT INTO automations VALUES("+",".join(["?"]*(len(scheduler)+2))+")",
                      (*scheduler.values(),scheduler["next_run_nominal_at"]-86400000,"trial"))
        t.MIRROR.write_text("synthetic review",encoding="utf8")
        with closing(sqlite3.connect(t.LEDGER)) as db:db.executescript(t.signals.SCHEMA)
        t.retrieval.dispatch(dict(op="status"),t.GATE)
        t.dump(self.root/"baseline.json",dict(snapshot=t.snapshot(),prompt_hash=t.sha(b"trial")))
        t.dump(t.STATE,dict(first=t.stamp(self.slot),mode="trial",rounds=[],missed=[]))
        self.s=t.read(t.STATE)
        self.attempts=0

    def fetch(self,p,k,v):
        self.attempts+=1
        return {"items":[dict(title="合成公告",url=v.get("url","https://example.org/sc"),summary="正文"*500+"末尾条件")]}

    def start(self):
        with t.edit() as s:
            a=t.begin(s,self.slot)
        return a
    def ask(self,run,op="find",value=None,subject="batch1",**kw):
        return t.bound(run,dict(task=t.TASK,scope=dict(run=run,subject=subject),op=op,value=value or run,**kw),self.fetch)
    def scan(self,result="ok",report=None):
        start=self.start()
        self.assertIn(start["action"],("TRIAL","LONG_TERM","ASSESS"))
        run=start["run"]
        self.ask(run,"open","https://example.org/notice")
        if report is None:
            report=human()
            report["checks"]={k:"pass" for k in ("original","review","entry","replay","repeat","cross_day")}
            report["observations"].update(fields=2,cited=2)
        if result!="ok":
            report.update(gaps=["附件"],checks=dict(attachment="gap"))
        with t.edit() as s:
            self.assertEqual(t.prewrite(s,run,report)["action"],"ONE_SCAN")
        with closing(sqlite3.connect(t.LEDGER)) as db,db:
            db.row_factory=sqlite3.Row
            t.signals.ingest(db,dict(task=t.TASK,status=result,items=[],error="" if result=="ok" else "合成缺口"),t.stamp(t.now()))
        with t.edit() as s:
            self.assertEqual(t.postwrite(s,run)["action"],"CHECK_DELIVERY_ONCE")
        with t.edit() as s:return t.finish(s,run,result)
    def advance(self,n=1):
        for _ in range(n):self.slot=t.following(self.slot)
    def test_partial_does_not_count(self):self.mixed("partial")
    def test_failure_does_not_count(self):self.mixed("failed")
    def mixed(self,outcome):
        for _ in range(4): self.scan();self.advance()
        view=self.scan(outcome)
        self.assertEqual((view["planned"],view["triggered"],view["qualified"],view["mode"]),(5,5,4,"trial"))
        self.assertEqual(view[outcome],1)
        self.assertEqual(self.start()["action"],"SKIP")
        self.advance()
        view=self.scan()
        self.assertEqual((view["planned"],view["qualified"],view["mode"]),(6,5,"accepted"))
        self.assertTrue((self.root/"验收汇总.md").is_file())
        self.advance()
        self.assertEqual(self.start()["action"],"LONG_TERM")
        self.assertEqual(self.start()["action"],"RESUME")
        self.assertEqual(self.attempts,6)
    def test_search_success_is_not_a_verified_sc_original(self):
        for mode in ("trial","accepted"):
            if mode=="accepted":
                with t.edit() as state:state.update(mode="accepted",accepted_at=t.stamp(self.slot))
            run=self.start()["run"]
            self.assertEqual(self.ask(run,"find","sample-"+mode)["status"],"success")
            with t.edit() as state:self.assertEqual(t.prewrite(state,run,human())["action"],"ONE_SCAN")
            with closing(sqlite3.connect(t.LEDGER)) as db,db:
                db.row_factory=sqlite3.Row
                t.signals.ingest(db,dict(task=t.TASK,status="ok",items=[]),t.stamp(t.now()))
            with t.edit() as state:self.assertEqual(t.postwrite(state,run)["action"],"CHECK_DELIVERY_ONCE")
            with t.edit() as state:view=t.finish(state,run,"ok")
            r=t.last(t.read(t.STATE))
            self.assertEqual((view["qualified"],view["mode"]),(0,mode))
            self.assertEqual((r["state"],r["outcome"],r["reported_outcome"]),("partial","partial","ok"))
            self.assertEqual(r["metrics"]["runs"][0]["status"],"ok")
            self.assertEqual((r["metrics"]["captured"],r["metrics"]["web_bodies"]),(1,0))
            self.assertIn("missing_original",r["incomplete"])
            self.assertEqual(self.start()["action"],"SKIP")
            self.advance()

    def test_no_update_complete_rounds(self):
        for n in range(5):
            self.assertEqual(self.scan()["qualified"],n+1)
            self.assertEqual(self.start()["action"],"SKIP")
            self.advance()
        self.assertEqual(self.start()["action"],"LONG_TERM")
    def test_coverage_lost_even_if_scan_says_ok(self):
        r=human();r["coverage"].pop()
        v=self.scan(report=r)
        self.assertEqual((v["partial"],v["qualified"]),(1,0))
        self.assertIn("coverage",v["last"]["incomplete"])
    def test_missed_slots_and_no_progress_limit(self):
        self.advance()
        v=self.scan("partial")
        self.assertEqual((v["planned"],v["triggered"],v["qualified"]),(2,1,0))
        self.advance();self.scan("failed");self.advance()
        self.assertEqual(self.scan("partial")["mode"],"trial")
        self.advance(90)
        for _ in range(5):
            view=self.scan()
            self.advance()
        self.assertEqual((view["mode"],view["qualified"],view["planned"],len(view["missed"])),("accepted",5,98,2))
        self.assertEqual(self.start()["action"],"LONG_TERM")
    def test_same_slot_receipt_resume_binding_and_local_verification(self):
        a=self.start()
        run=a["run"]
        result=self.ask(run,"open","https://example.org/a")
        self.assertTrue(result["same_response"]["matched"])
        self.assertEqual(self.start()["action"],"RESUME")
        self.assertEqual(self.ask(run,"open","https://example.org/a")["status"],"recorded")
        self.assertEqual(self.ask(run,"open","https://example.org/a",subject="other")["status"],"blocked")
        self.assertEqual(self.attempts,1)
        with self.assertRaises(ValueError):
            self.ask(run,"page",subject="other",id=result["id"])
        with self.assertRaises(ValueError):
            self.ask(run,"search")
        with closing(sqlite3.connect(t.GATE)) as c:
            self.assertEqual(c.execute("select count(*) from search_reservations").fetchone()[0],1)
        self.assertTrue(t.ARCHIVE.is_file())
    def test_stop_wrong_entry_and_preserve_marker(self):
        a=self.start()
        r=human();r["critical"]=["wrong_entry"]
        with t.edit() as s:
            result=t.prewrite(s,a["run"],r)
            self.assertEqual(result["action"],"STOP_RECONCILE")
        self.assertEqual(self.start()["action"],"SKIP")
        self.advance()
        self.assertEqual(self.start()["action"],"LEGACY")
    def test_pending_does_not_repeat(self):
        a=self.start()
        t.reserve(a["run"],"web","search",{"search_query":[{"q":"demo"}]},None)
        self.assertEqual(self.start()["action"],"STOP_RECONCILE")
        self.assertEqual(self.attempts,0)
    def test_known_store_failure_is_not_a_service_outage(self):
        import io
        from psm.evidence_store import EvidenceStore
        run=self.start()["run"]
        scope=dict(run=run,subject="example")
        q=dict(op="begin",provider="web",tool="search",task=t.TASK,params={"query":"sample"},research_scope=scope)
        cid=t.compat(run,q)["id"]
        req=dict(op="_public_part",task=t.TASK,id=cid,scope=scope,part=0,total=1,units=1,unit="requests",
                 chunk=json.dumps(dict(items=[dict(url="https://example.org/a",summary="public")])))
        with patch.object(t,"host_slot",return_value=self.slot),patch.object(t.sys,"stdin",type("Fake",(),{"buffer":io.BytesIO(json.dumps(req).encode())})),patch.object(EvidenceStore,"put",side_effect=OSError("write")):
            with self.assertRaises(OSError):t.main(["research",run])
        self.assertEqual(t.compat(run,dict(op="end",id=cid,status="unknown",capture_failure="archive_error",
                          capture_scope=scope))["reason"],"already_settled")
        with closing(sqlite3.connect(t.GATE)) as c:
            self.assertEqual(c.execute("SELECT status,units FROM calls WHERE id=?",(cid,)).fetchone(),("unknown",1))
            self.assertFalse(c.execute("SELECT * FROM circuits").fetchall())
        self.assertEqual(t.read(t.STATE)["mode"],"stopped")

    def test_archive_failure_settles_only_exact_pending(self):
        run=self.start()["run"]
        scope=dict(run=run,subject="object")
        q=dict(op="begin",provider="web",tool="search",task=t.TASK,params={"query":"synthetic"},research_scope=scope)
        cid=t.compat(run,q)["id"]
        req=dict(op="_public_part",task=t.TASK,id=cid,scope=scope,part=0,total=1,chunk="broken")
        with self.assertRaises(ValueError):t.bound(run,dict(req,scope=dict(scope,subject="wrong")))
        def status(path):
            with closing(sqlite3.connect(path)) as db:
                return db.execute("SELECT status FROM calls WHERE id=?",(cid,)).fetchone()[0]
        self.assertEqual(status(t.GATE),"running")
        import io
        with patch.object(t,"host_slot",return_value=self.slot),patch.object(t.sys,"stdin",type("Fake",(),{"buffer":io.BytesIO(json.dumps(req).encode())})):
            with self.assertRaises(ValueError):t.main(["research",run])
        self.assertEqual(status(t.GATE),"unknown")
        self.assertEqual(status(t.ARCHIVE),"unknown")
        self.assertEqual(t.read(t.STATE)["mode"],"stopped")
        self.assertEqual(t.retrieval.dispatch(q,t.GATE)["reason"],"unresolved_request")
        with self.assertRaises(ValueError):t.compat(run,dict(op="end",id=cid,status="success"))

    def test_legacy_web_and_supplier_gates(self):
        run=self.start()["run"]
        usage=t.compat(run,dict(op="begin",task=t.TASK,provider="firecrawl",tool="firecrawl_credit_usage",params={}))
        self.assertNotIn("capture_scope",usage)
        t.compat(run,dict(op="end",id=usage["id"],status="success"))
        for provider,tool in (("web","search"),("bailian","bailian_web_search"),
                              ("firecrawl","firecrawl_search"),("firecrawl","firecrawl_scrape")):
            q=dict(op="begin",task=t.TASK,provider=provider,tool=tool,params=dict(query="fixture"))
            ticket=t.compat(run,q)
            self.assertEqual(ticket["status"],"running")
            t.compat(run,dict(op="end",id=ticket["id"],status="success",payload={"items":[]}))
            self.assertEqual(t.compat(run,q)["reason"],"already_attempted")
        for provider,tool in (("xhs","search_feeds"),("zhihu","zhihu_search"),("tavily","tavily_search")):
            with self.assertRaises(ValueError):
                t.compat(run,dict(op="begin",task=t.TASK,provider=provider,tool=tool,params={}))
        self.assertEqual(t.read(t.STATE)["rounds"][0]["bound_results"],0)
    def test_sc_js_python(self):
        run=self.start()["run"]
        with subprocess.Popen(["node",str(Path(__file__).with_name("test_sc.cjs")),"--trial"],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,encoding="utf-8") as js:
            try:
                for line in js.stdout:
                    mode,q=json.loads(line)
                    result=(t.bound if mode=="research" else t.compat)(run,q)
                    js.stdin.write(json.dumps(result)+"\n")
                    js.stdin.flush()
                self.assertEqual(js.wait(10),0)
            finally:
                if js.poll() is None:js.kill()
        r=t.read(t.STATE)["rounds"][0]
        self.assertEqual((r["matched"],r["replays"],r["pending"]),(4,1,None))
        self.assertGreater(r["verified"],2)
        for p in (t.GATE,t.ARCHIVE):
            with closing(sqlite3.connect(p)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM calls WHERE status IN ('running','unknown')").fetchone()[0],0)
                self.assertEqual(db.execute("SELECT count(*) FROM calls WHERE status='partial' AND tool IN ('search','firecrawl_search')").fetchone()[0],2)
                field="SELECT data FROM cache" if p==t.GATE else "SELECT document FROM ev_versions"
                self.assertNotIn("HIDDEN",str(db.execute(field).fetchall()))

    def test_new_sources_same_slot(self):
        run=self.start()["run"]
        scope=dict(run=run,subject="office")
        url="https://example.org/sc"
        self.assertEqual(self.ask(run,"tavily","公开公告")["status"],"success")
        self.slot+=t.dt.timedelta(seconds=2)
        self.assertTrue(self.ask(run,"extract",url)["same_response"]["matched"])
        self.assertEqual(self.ask(run,"open",url)["reason"],"already_attempted")
        self.assertEqual(self.attempts,2)
        for provider,tool in t.research_policy.PERIODIC_SOURCES:
            if tool in t.research_policy.WEB_FOLLOWUPS:continue
            self.slot+=t.dt.timedelta(seconds=3)
            link="https://example.org/"+tool
            body=tool in ("open","firecrawl_scrape")
            params=({"open":[{"ref_id":link}]} if provider=="web" else {"url":link}) if body else {"query":tool}
            q=dict(op="begin",task=t.TASK,provider=provider,tool=tool,params=params,research_scope=scope)
            with self.assertRaises(ValueError):
                t.compat(run,dict(q,research_scope=dict(scope,run="foreign")))
            ticket=t.compat(run,q)
            cid=ticket["id"]
            item=dict(url=link,title="示例",summary="岗位"*900+"末尾")
            t.bound(run,dict(op="_public_part",task=t.TASK,scope=scope,id=cid,part=0,total=1,
                             chunk=json.dumps(dict(items=[item]),ensure_ascii=False)))
            answer=t.compat(run,dict(op="end",id=cid,status="success",payload=dict(items=[dict(item,summary="岗位")])))
            if body:
                self.assertTrue(answer["same_response"]["matched"])
                self.assertEqual(self.ask(run,"extract",link)["reason"],"already_attempted")
            else:
                self.assertEqual(answer["comparison"]["state"],"discovery")
            self.assertEqual(t.compat(run,q)["status"],"recorded")
            with self.assertRaises(ValueError):
                self.ask(run,"page",subject="other",id=cid)
        r=t.read(t.STATE)["rounds"][0]
        self.assertEqual((r["matched"],r["pending"]),(3,None))
        summary=t.metrics(r["before"])
        self.assertEqual((summary["claims"],summary["reservations"],summary["orphan_budget"],summary["forbidden"]),(2,2,0,0))
        self.assertNotIn("岗位末尾".encode(),t.GATE.read_bytes())

    def test_bailian_legacy_path_mirrors_before_projecting(self):
        run=self.start()["run"]
        q=dict(op="begin",task=t.TASK,provider="bailian",tool="bailian_web_search",
               params={"query":"示例招考"},capture_periodic=True)
        ticket=t.compat(run,q)
        scope=ticket["capture_scope"]
        self.assertEqual(scope["run"],run)
        cid=ticket["id"]
        row=dict(title="模拟",url="https://example.org/a",summary="公告"*1200+"摘要末尾")
        t.bound(run,dict(task=t.TASK,scope=scope,op="_public_part",id=cid,part=0,total=1,
                         chunk=json.dumps(dict(items=[row]),ensure_ascii=False)))
        t.compat(run,dict(op="end",id=cid,status="success",payload=dict(items=[dict(row,summary="公告")])))
        def ask(op,**kw):
            return t.bound(run,dict(task=t.TASK,scope=scope,op=op,id=cid,**kw))
        result=ask("page")
        self.assertEqual(result["comparison"]["state"],"discovery")
        key=result["candidates"][0]["key"]
        excerpt=ask("excerpt",key=key,hint="末尾")["excerpts"][0]
        self.assertIn("末尾",ask("verify",**excerpt)["proof"]["quote"])
        self.assertEqual(t.compat(run,q)["reason"],"already_attempted")
        self.assertEqual(t.read(t.STATE)["rounds"][0]["bound_results"],0)
        self.assertNotIn("摘要末尾".encode(),t.GATE.read_bytes())
        self.assertIn("摘要末尾".encode(),t.ARCHIVE.read_bytes())
    def test_mixed_rounds_do_not_cancel_the_fifth_observation(self):
        for i in range(8):
            v=self.scan("partial" if i%2==0 else "ok")
            self.advance()
        self.assertEqual((v["planned"],v["qualified"],v["mode"]),(8,4,"trial"))
        self.assertIn("extended",v["risks"])
        self.advance(34)
        self.assertEqual(self.scan()["qualified"],5)
        self.advance()
        self.assertEqual(self.start()["action"],"LONG_TERM")
    def test_three_partials_with_progress_only_warn(self):
        for _ in range(3):
            v=self.scan("partial")
            self.advance()
        self.assertIn("repeated_partial",v["risks"])
        self.assertEqual(v["mode"],"trial")
    def test_real_zero_progress_faults_stop(self):
        self.fetch=lambda *args:{"items":[],"partial":True}
        for _ in range(3):
            v=self.scan("failed",human())
            self.advance()
        self.assertEqual((v["mode"],v["qualified"],v["stop"]),("stopped",0,["no_progress"]))
        self.assertEqual(self.start()["action"],"LEGACY")
    def test_unresolved_and_historical_hash_protection(self):
        args=dict(op="begin",provider="web",task=t.TASK,tool="search",params={"query":"old"})
        ticket=t.retrieval.dispatch(args,t.GATE)
        t.retrieval.dispatch(dict(op="end",id=ticket["id"],status="unknown"),t.GATE)
        t.dump(self.root/"baseline.json",dict(snapshot=t.snapshot(),prompt_hash=t.sha(b"trial")))
        run=self.start()["run"]
        self.assertEqual(t.compat(run,args)["reason"],"historical_unknown")
        t.MIRROR.write_text("unexpected",encoding="utf8")
        self.assertEqual(self.start()["action"],"STOP_RECONCILE")
    def test_unfinished_is_not_an_invitation_to_retry(self):
        run=self.start()["run"]
        with t.edit() as s:self.assertEqual(t.prewrite(s,run,human())["action"],"ONE_SCAN")
        self.assertEqual(self.start()["phase"],"cleared")
        with t.edit() as s:self.assertEqual(t.prewrite(s,run,human())["action"],"RECONCILE")
        self.advance()
        self.assertEqual(self.start()["action"],"STOP_RECONCILE")
        self.assertEqual(t.main(["status"])["qualified"],0)
    def test_long_term_rotation_and_critical_stop(self):
        for i in range(5):
            self.scan()
            self.advance()
        report=(self.root/"验收汇总.md").read_bytes()
        for i in (6,7):
            view=self.scan()
            self.assertEqual((view["mode"],view["qualified"],view["triggered"]),("accepted",5,5))
            self.assertEqual(self.start()["action"],"SKIP")
            self.assertEqual(len(t.read(t.STATE)["rounds"]),5)
            self.assertEqual((self.root/"验收汇总.md").read_bytes(),report)
            self.assertEqual(view["current"]["matched"],0)
            self.advance()
        r=self.start()
        self.assertEqual(self.start()["action"],"RESUME")
        with t.edit() as s:t.stop(s,t.current(s,r["run"]),["wrong_entry"])
        self.assertEqual(self.start()["action"],"SKIP")
        self.advance()
        self.assertEqual(self.start()["action"],"LEGACY")
        self.assertEqual(self.start()["action"],"RECONCILE_LEGACY")
        self.assertEqual((self.root/"验收汇总.md").read_bytes(),report)
    def test_insufficient_evidence_cannot_pass_on_count(self):
        for i in range(5):
            v=self.scan(report=human());self.advance()
        self.assertEqual(v["mode"],"assessing")
        self.assertIn("original",v["missing"])
        self.assertEqual(self.scan()["mode"],"accepted")
        self.advance()
        self.assertEqual(self.start()["action"],"LONG_TERM")
    def test_actual_heartbeat_early_across_nominal_time(self):
        for advance in (0,1,2):
            self.advance(advance)
            expected=self.slot
            wake=expected-t.dt.timedelta(minutes=4,seconds=40)
            with closing(sqlite3.connect(t.HOST)) as db,db:
                db.execute("UPDATE automations SET last_run_at=?",(int(wake.timestamp()*1000),))
            self.assertEqual(t.host_slot(wake+t.dt.timedelta(seconds=1)),expected)
            self.assertEqual(t.host_slot(expected+t.dt.timedelta(minutes=2)),expected)
            # A stale trigger cannot open the next window even when that window can fire early.
            with self.assertRaises(ValueError):t.host_slot(t.following(expected)-t.dt.timedelta(minutes=10))
            with self.assertRaises(ValueError):t.host_slot(wake-t.dt.timedelta(seconds=1))

    def test_first_early_trigger_and_same_slot_resume(self):
        wake=self.slot-t.dt.timedelta(minutes=4,seconds=40)
        with closing(sqlite3.connect(t.HOST)) as db,db:
            db.execute("UPDATE automations SET last_run_at=?",(int(wake.timestamp()*1000),))
        with patch.object(t,'now',lambda:wake+t.dt.timedelta(seconds=1)):
            claim=t.main(["begin"])
            self.assertEqual((claim["action"],claim["run"]),("TRIAL",t.runkey(self.slot)))
        self.assertEqual(t.main(["begin"])["action"],"RESUME")
        self.assertEqual(len(t.read(t.STATE)["rounds"]),1)
        with closing(sqlite3.connect(t.HOST)) as db,db:
            db.execute("UPDATE automations SET prompt='changed outside rollout'")
        with self.assertRaises(ValueError):t.main(["begin"])

    def test_manual_cannot_start(self):
        before=t.STATE.read_bytes()
        with self.assertRaises(ValueError):t.main(["begin"])
        self.assertEqual(t.STATE.read_bytes(),before)
        self.assertEqual(t.main(["status"])["qualified"],0)
        self.assertEqual(t.STATE.read_bytes(),before)
        with closing(sqlite3.connect(t.HOST)) as c,c:
            c.execute("UPDATE automations SET last_run_at=?",(int(t.now().timestamp()*1000),))
        self.assertEqual(t.main(["begin"])["run"],t.runkey(self.slot))
        self.assertEqual(t.main(["begin"])["action"],"RESUME")
if __name__=="__main__":unittest.main()
