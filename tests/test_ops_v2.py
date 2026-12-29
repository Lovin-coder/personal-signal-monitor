"""Only synthetic bindings. Old gateways are never initialized or copied by export_v2."""
import hashlib,json,sqlite3,sys,shutil,os,subprocess,unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import test_ops_readonly as fx
from psm import ops_readonly as ops, retrieval
from psm.ops_snapshot import validate

D=fx.DAY
KEY="c"*32
TASK=ops.TASKS[-1]

class V2(unittest.TestCase):
    def setUp(self):
        self.t=fx.ReadOnly()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)
        self.t.settled();self.t.ledger()
        self.db=self.t.rt/"retrieval.sqlite3"
        self.cfg=ops.paths(self.t.rt,5)[0]
        self.slot=fx.make_state(5,D,"failed","failed")
        cur=self.slot["current"]
        cur.update(incomplete=["interrupted_before_write"],reconciled_through=cur["run"])
        cur["before"]["seq"]=0
        cur["metrics"].update(unresolved=1,attempts=1,captured=0)
        self.slot["last_interruption"]=dict(reason="receipt",run=cur["run"],through=cur["run"],
                                             local_issue="rejected_discovery_url")
        self.t.set_state(5,self.slot)
        self.review(False)
        with closing(sqlite3.connect(self.db)) as c:c.executescript(retrieval.SCHEMA)
        self.add(KEY)

    def add(self,key,status="unknown",task=TASK):
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("INSERT INTO calls(id,task,provider,tool,started,status,cache_key,expires,finished,note) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (key,task,"web","search",ops.stamp(D+fx.MINUTE),status,"k"*64,0,ops.stamp(D+fx.MINUTE*2),fx.TRAP))

    def review(self,yes=True):
        fx.save(self.cfg,dict(task=TASK,id="sample5",prior_unknown=([hashlib.sha256(KEY.encode()).hexdigest()] if yes else [])),D)

    def later(self):
        self.t.heartbeat(5,D+6*fx.HOUR,D+24*fx.HOUR)
        self.t.at=D+7*fx.HOUR

    def read(self,i=5):
        before=self.db.read_bytes()
        p=ops.export_v2(self.t.rt,self.t.db,self.t.at)
        self.assertEqual(before,self.db.read_bytes())
        self.assertEqual(len(p["records"]),6);self.assertEqual(p["version"],"l5-readonly-2")
        for private in (fx.TRAP,KEY,"sample5",TASK,"prior_unknown","interrupted_before_write"):
            self.assertNotIn(private,json.dumps(p))
        for row in p["records"]:
            if len(row)==3:continue
            validate({k:v for k,v in row.items() if k not in ("phase","isolation")})
            self.assertEqual(set(row["isolation"]),set(ops._unseen()))
        return p["records"][i]

    def test_old_gateway_no_trace_based_clear_and_real_recurrence(self):
        for cross in (False,True):
            if cross:self.later()
            self.review(False)
            b=self.read()
            self.assertEqual(b["retrieval"]["unresolved"],1)
            self.assertEqual(b["isolation"]["blocking"],1)
            self.assertIs(b["isolation"]["next_allowed"],False)
            self.review()
            q=self.read()
            self.assertEqual(q["retrieval"]["unresolved"],1)
            self.assertEqual(q["isolation"]["received"],ops.UNSEEN)
            self.assertEqual(q["isolation"]["isolated"],1)
            self.assertNotEqual(q["isolation"]["reason"],"receipt_unknown")
            self.assertEqual(q["isolation"]["stage"],"none" if cross else "capture")
            self.assertIs(q["isolation"]["next_allowed"],True)
            for row in b,q:del row["isolation"]
            self.assertEqual(q,b)
        self.add("d"*32)
        r=self.read()
        self.assertEqual(r["retrieval"]["unresolved"],2)
        self.assertEqual([r["isolation"][k] for k in ("blocking","isolated","next_allowed")],[1,1,False])

    def test_stopped_without_report_and_inflight(self):
        self.slot.update(mode="stopped",reason="receipt")
        self.slot["current"].update(phase="stopped",metrics={})
        self.t.set_state(5,self.slot)
        self.assertEqual(self.read()["isolation"]["blocking"],1)
        self.review()
        self.assertIs(self.read()["isolation"]["next_allowed"],False)
        self.add("b"*32,"running")
        self.later()
        r=self.read()
        self.assertEqual(r["retrieval"]["inflight"],1)
        self.assertEqual(r["isolation"]["blocking"],1)

    def test_stop_and_unconfirmed_delivery_override_clear(self):
        self.review()
        self.slot["current"]["manual_stop"]=True
        self.t.set_state(5,self.slot)
        self.assertIs(self.read()["isolation"]["next_allowed"],False)
        index=1
        p=ops.paths(self.t.rt,index)[0]
        fx.save(p,dict(id="sample1",prior_unknown=[]),D)
        with closing(sqlite3.connect(self.t.rt/"signals.sqlite3")) as c,c:
            c.execute("INSERT INTO evidence VALUES(91,3,?)",(fx.TRAP,))
            c.execute("INSERT INTO alerts VALUES(91,'uncertain',?)",(fx.TRAP,))
        self.assertIs(self.read(index)["isolation"]["next_allowed"],False)

    def test_sc_terminal_failure_is_preserved_and_only_cleared_next_may_apply(self):
        self.add("e"*32,task=ops.TASKS[0])
        fx.save(self.t.rt/"l37-sc/baseline.json",dict(snapshot=dict(unknown={"e"*32:"k"*64})),D)
        state=fx.make_state(0,D)
        r=state["rounds"][0]
        r.update(state="failed",outcome="failed",incomplete=["prewrite_order"],checks={},
                 prior_critical=["write_uncertain"],manual_stop=False)
        def sample():
            self.t.set_state(0,state)
            row=self.read(0)
            self.assertEqual(row["phase"],"incomplete")
            self.assertNotEqual(row["evidence"]["coverage"],"complete")
            return row["isolation"]["next_allowed"]
        self.assertIs(sample(),True)
        for key,value in dict(manual_stop=True,pending={"opaque":1},critical=["receipt"]).items():
            r[key]=value
            self.assertIs(sample(),False)
            r.pop(key)
        state.update(mode="stopped",stop=["write_uncertain"])
        self.assertIs(sample(),False)
        state.update(mode="trial",stop=[])
        r["metrics"]["uncertain"]=1
        self.assertIs(sample(),False)
        r["metrics"]["uncertain"]=0
        self.add("2"*32,"running",ops.TASKS[0])
        self.assertIs(sample(),False)

    def test_sc_exact_pair_and_task(self):
        self.add("e"*32,task=ops.TASKS[0])
        file=self.t.rt/"l37-sc/baseline.json"
        for key,n in [("wrong",1),("k"*64,0)]:
            fx.save(file,dict(snapshot=dict(unknown={"e"*32:key})),D)
            r=self.read(0)
            self.assertEqual(r["isolation"]["blocking"],n)
            self.assertEqual(r["retrieval"]["unresolved"],1)

    def test_fresh_counts_supersede_old_review(self):
        self.review()
        state=fx.make_state(5,D,"partial")
        self.t.set_state(5,state)
        now=D+fx.MINUTE*4
        t=retrieval.dispatch(dict(op="begin",task=TASK,provider="web",tool="search",
            research_scope=dict(run="cycle-20310301-1100",subject="test"),params=dict(query="source")),self.db,now)
        retrieval.dispatch(dict(op="end",id=t["id"],status="partial",candidates=dict(received=2,accepted=1),
                                 payload=dict(items=[dict(url="https://example.org/1")])),self.db,now)
        r=self.read()
        self.assertEqual(r["isolation"],dict(stage="parse",reason="filtered",received=2,accepted=1,rejected=1,
                                              blocking=0,isolated=1,next_allowed=True))

    def test_v2_cli_synthetic_sentinel_no_writes(self):
        self.t.heartbeat(0,last=None,upcoming=D)
        self.t.set_state(0,fx.make_state(0),D-fx.HOUR)
        self.cfg.unlink()
        self.assertEqual(self.read(),ops.missing(5))
        self.assertNotIn("isolation",ops.export(self.t.rt,self.t.db,self.t.at)["records"][0])
        (self.t.tmp/"tools").mkdir()
        dst=self.t.tmp/"src/psm"
        dst.mkdir(parents=True)
        for n in ("__init__.py","ops_readonly.py","ops_snapshot.py","receipt_counts.py"):
            shutil.copyfile(fx.ROOT/"src/psm"/n,dst/n)
        script=self.t.tmp/"tools/ops_export_v2.py"
        shutil.copyfile(fx.ROOT/"tools/ops_export_v2.py",script)
        def fingerprint():
            return {f.relative_to(self.t.tmp):hashlib.sha256(f.read_bytes()).digest() for f in self.t.tmp.rglob("*") if f.is_file()}
        before=fingerprint()
        result=subprocess.run([sys.executable,"-I","-B","-X","utf8",str(script)],env=dict(os.environ,CODEX_HOME=str(self.t.tmp/"home")),
                               cwd=self.t.tmp,capture_output=True)
        self.assertEqual(result.returncode,0)
        self.assertEqual(json.loads(result.stdout)["version"],"l5-readonly-2")
        self.assertFalse(result.stderr)
        self.assertEqual(before,fingerprint())
