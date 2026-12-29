"""Offline only: exercise the four periodic writers and fake host, no connectors."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from psm import job_review, periodic_run as pr, retrieval, scan_guard, signals, winter_review
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import periodic

TASKS = (pr.SOE, pr.FIT, pr.BANK, pr.WINTER)


def save(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(obj, ensure_ascii=False),encoding="utf8")


class PeriodicGuard(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt=Path(temp.name).resolve()
        self.home=self.rt/"fakehost"
        env=patch.dict(os.environ,CODEX_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        offline=patch('socket.socket.connect',side_effect=AssertionError('offline'))
        offline.start()
        self.addCleanup(offline.stop)
        self.host=self.home/"sqlite/codex.db"
        self.host.parent.mkdir(parents=True)
        self.db=self.rt/"signals.sqlite3"
        self.gate=self.rt/"retrieval.sqlite3"
        self.at=datetime.now(signals.CST).replace(microsecond=0)
        self.rr="FREQ=DAILY;BYHOUR=3,15;BYMINUTE=30;BYSECOND=0"
        self.run=pr.planned(self.at,self.at,[3,15],30)
        with closing(sqlite3.connect(self.db)) as c:c.executescript(signals.SCHEMA)
        retrieval.dispatch(dict(op="status"),self.gate,self.at)
        with closing(sqlite3.connect(self.host)) as h,h:
            h.execute("CREATE TABLE automations(id,kind,status,target_thread_id,rrule,prompt,last_run_at)")
            for n,t in enumerate((*TASKS,pr.PREP)):
                key=f"fake-{n}"
                h.execute("INSERT INTO automations VALUES(?,'heartbeat','ACTIVE',?,?,?,?)",
                          (key,key,self.rr,t,int(self.at.timestamp()*1000)))
                d=self.rt/'periodic'/t
                save(d/'binding.json',dict(task=t,id=key,target=key,rrule=self.rr,prior_unknown=[],previous=0,
                                          hours=[3,15],minute=30,digest=sha256(t.encode()).hexdigest()))
                save(d/'state.json',dict(task=t,mode='trial'))
                save(self.rt/(t+'.json'),dict(task=t,status='ok',items=[]))

    def call(self,task,op='begin',report=None):
        return periodic.command(self.rt,self.home,task,op,None if op=='begin' else self.run,report,self.at)

    def read(self,t):
        return json.loads((self.rt/'periodic'/t/'state.json').read_text('utf8'))

    def write(self,t,obj):
        save(self.rt/'periodic'/t/'state.json',obj)

    def cli(self,t,run=None,*,at=False):
        cmd=[sys.executable,'-B','-X','utf8',str(ROOT/'run_psm.py'),'signals','--db',str(self.db)]
        if at:cmd+=['--at','2030-09-01']
        cmd+=['ingest',str(self.rt/(t+'.json'))]
        if run is not None:cmd+=['--run',run]
        return subprocess.run(cmd,encoding='utf8',capture_output=True,cwd=self.rt,timeout=25)

    def ingest(self,t,run=None,items=None):
        with closing(sqlite3.connect(self.db)) as c,c:
            c.row_factory=sqlite3.Row
            return signals.ingest(c,dict(task=t,status='ok',items=items or []),self.at.isoformat(),run=run)

    def totals(self):
        with closing(sqlite3.connect(self.db)) as c:
            return tuple(c.execute('SELECT COUNT(*) FROM '+name).fetchone()[0]
                         for name in ('runs','hits','evidence','alerts','watch_receipts'))

    def clear(self,t):
        self.assertEqual(self.call(t)['run'], self.run)
        self.assertEqual(self.call(t,'checkpoint')['action'],'ONCE')

    def test_early_cli_and_python_writes_leave_collecting_intact(self):
        for t in TASKS:
            with self.subTest(task=t):
                self.assertEqual(self.call(t)['action'],'TRIAL')
                before=self.read(t)
                result=self.cli(t)
                self.assertNotEqual(result.returncode,0)
                self.assertIn('checkpoint',result.stderr)
                with self.assertRaises(ValueError):self.ingest(t,self.run)
                self.assertEqual(self.read(t),before)
                self.assertEqual(self.totals(),(0,0,0,0,0))

    def test_four_windows_issue_separate_receipts_even_with_same_slot(self):
        for t in TASKS:
            with self.subTest(task=t):
                self.assertEqual(self.call(t)['action'],'TRIAL')
                grant=self.call(t,'checkpoint')
                self.assertIn('--run '+self.run,grant['next_command'])
                self.assertNotEqual(self.cli(t).returncode,0)
                self.assertNotEqual(self.cli(t,'cycle-20010101-0330').returncode,0)
                self.assertNotEqual(self.cli(t,self.run,at=True).returncode,0)
                with ThreadPoolExecutor(2) as pool:
                    calls=list(pool.map(lambda _:self.cli(t,self.run),range(2)))
                self.assertEqual(sorted(x.returncode for x in calls),[0,1],[x.stderr for x in calls])
                first=json.loads(next(x for x in calls if not x.returncode).stdout)
                resumed=self.call(t)
                self.assertEqual(resumed['action'],'RESUME')
                self.assertEqual(resumed['recorded_run_id'],first['run_id'])
                with self.assertRaises(ValueError):self.call(t,'checkpoint')
                with self.assertRaises(ValueError):self.ingest(t,self.run)
                with closing(sqlite3.connect(self.db)) as c:
                    self.assertTrue(scan_guard.receipt_matches(c,t,run=self.run,run_id=first['run_id']))
                    self.assertFalse(scan_guard.receipt_matches(c,t,run=self.run,run_id=first['run_id']+1))
                self.assertEqual(self.call(t,'finish',dict(outcome='ok',checks={}))['action'],'INSUFFICIENT')
                self.assertEqual(self.call(t)['action'],'SKIP')
                with self.assertRaises(ValueError):self.ingest(t,self.run)
        self.assertEqual(self.totals(),(4,0,0,0,0))
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM scheduled_scans').fetchone()[0],4)
            self.assertEqual(c.execute('PRAGMA quick_check').fetchone()[0],'ok')

    def test_finish_rejects_unreceipted_or_replaced_row(self):
        for t in TASKS:
            self.clear(t)
            with closing(sqlite3.connect(self.db)) as c,c:
                c.execute('INSERT INTO runs(task,at,status) VALUES(?,?,?)',(t,self.at.isoformat(),'ok'))
            with self.assertRaises(ValueError):self.ingest(t,self.run)
            self.assertEqual(self.call(t,'finish',dict(outcome="ok",checks={}))["action"],"STOP_RECONCILE")
            self.assertEqual(self.read(t)['reason'],'write_uncertain')
            self.assertEqual(self.call(t)['action'],'RECONCILE')

    def test_resume_unreceipted_write_halts_and_preserves_one_row(self):
        for t in TASKS:
            self.clear(t)
            with closing(sqlite3.connect(self.db)) as c,c:
                c.execute("INSERT INTO runs(task,at,status) VALUES(?,?,?)",(t,self.at.isoformat(),'ok'))
            resumed=self.call(t)
            self.assertEqual(resumed["action"],"STOP_RECONCILE")
            self.assertNotIn("next_command",resumed)
            self.assertEqual(self.read(t)["reason"],"write_uncertain")
            with self.assertRaises(ValueError):self.ingest(t,self.run)
        self.assertEqual(self.totals(),(4,0,0,0,0))

    def test_repeat_checkpoint_and_resume_cannot_regrant_or_finish(self):
        for t in TASKS:
            self.clear(t)
            before=self.read(t)
            with self.assertRaises(ValueError):self.call(t,'checkpoint')
            resumed=self.call(t)
            self.assertEqual(resumed["action"],"RESUME")
            self.assertNotIn("next_command",resumed)
            self.assertNotIn("recorded_run_id",resumed)
            self.assertEqual(self.read(t),before)
            with self.assertRaises(ValueError):self.call(t,'finish',{'outcome':'ok','checks':{}})
        self.assertEqual(self.totals(),(0,0,0,0,0))

    def test_guard_does_not_mistake_clock_or_host_drift_for_a_permit(self):
        for t in TASKS:
            self.clear(t)
            with closing(sqlite3.connect(self.host)) as h,h:
                h.execute("UPDATE automations SET last_run_at=last_run_at-86400000 WHERE prompt=?",(t,))
            with self.assertRaises(ValueError):self.ingest(t,self.run)
            with closing(sqlite3.connect(self.host)) as h,h:
                h.execute("UPDATE automations SET last_run_at=last_run_at+86400000,status='PAUSED' WHERE prompt=?",(t,))
            with self.assertRaises(ValueError):self.ingest(t,self.run)
            with closing(sqlite3.connect(self.host)) as h,h:
                h.execute("UPDATE automations SET status='ACTIVE',target_thread_id='changed' WHERE prompt=?",(t,))
            with self.assertRaises(ValueError):self.ingest(t,self.run)
        self.assertEqual(self.totals(),(0,0,0,0,0))

    def test_pages_require_exact_scan_and_committed_receipt(self):
        for t in (pr.SOE,pr.FIT,pr.WINTER):
            self.clear(t)
            winter=t==pr.WINTER
            page=self.rt/('sample-'+t+'.html')
            if winter:page.write_text("pre"+winter_review.START+"[]</script>"+winter_review.END+"winterInit();filter()post",encoding='utf8')
            sync=(winter_review if winter else job_review).sync
            scan=dict(task=t,status='ok',items=[])
            with self.assertRaises(ValueError):sync(page,self.db,scan)
            self.ingest(t,self.run)
            sync(page,self.db,scan)
            content=page.read_bytes()
            with self.assertRaises(ValueError):sync(page,self.db,dict(scan,status='partial'))
            self.assertEqual(page.read_bytes(),content)
            self.assertFalse(sync(page,self.db,scan,check=True)['changed'])

    def test_rollback_covers_bank_alert_and_watch_receipt(self):
        t=pr.BANK
        self.clear(t)
        row=dict(kind='progress',key='demo/2030/batch',title='模拟进展',source='report',
                 url='https://www.xiaohongshu.com/explore/'+'a'*24,watch_ticket='c'*32)
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute('CREATE TABLE scheduled_scans(task,run_key,scan_hash,run_id)')
            c.execute("CREATE TRIGGER reject BEFORE INSERT ON scheduled_scans BEGIN SELECT RAISE(ABORT,'fault'); END;")
        with self.assertRaises(sqlite3.IntegrityError):self.ingest(t,self.run,[row])
        self.assertEqual(self.totals(),(0,0,0,0,0))
        with closing(sqlite3.connect(self.db)) as c,c:c.execute("DROP TRIGGER reject")
        self.ingest(t,self.run,[row])
        self.assertEqual(self.totals(),(1,1,1,1,1))
        self.assertEqual(self.call(t)['action'],'RESUME')
        with self.assertRaises(ValueError):self.ingest(t,self.run,[row])
        self.assertEqual(self.totals(),(1,1,1,1,1))

    def test_explicit_fallback_only_and_manual_stop(self):
        for t in TASKS:
            self.clear(t)
            state=self.read(t)
            state['current']['manual_stop']=True
            self.write(t,state)
            with self.assertRaises(ValueError):self.ingest(t,self.run)
            state['current'].pop('manual_stop')
            state.update(mode='stopped',reason='availability')
            self.write(t,state)
            with self.assertRaises(ValueError):self.ingest(t,self.run)
            state['current']['phase']='stopped'
            state['current']['run']='cycle-20000101-0330'
            self.write(t,state)
            self.assertEqual(self.call(t)['action'],'LEGACY')
            self.ingest(t,self.run)
            with self.assertRaises(ValueError):self.ingest(t,self.run)
            self.assertEqual(self.call(t)['action'],'RECONCILE')

    def test_late_unknown_and_inflight_are_not_excused_by_prior_digest(self):
        t=pr.WINTER
        self.clear(t)
        p=self.rt/'periodic'/t/'binding.json'
        b=json.loads(p.read_text())
        b['prior_unknown']=[sha256(b'old').hexdigest()]
        save(p,b)
        with closing(sqlite3.connect(self.gate)) as db,db:
            db.execute("INSERT INTO calls(id,task,status) VALUES('old',?,'unknown')",(t,))
            db.execute("INSERT INTO calls(id,task,status) VALUES('new',?,'unknown')",(t,))
        with self.assertRaises(ValueError):self.ingest(t,self.run)
        with closing(sqlite3.connect(self.gate)) as db,db:
            db.execute("UPDATE calls SET status='success' WHERE id='new'")
            db.execute("UPDATE calls SET status='running' WHERE id='old'")
        with self.assertRaises(ValueError):self.ingest(t,self.run)
        self.assertEqual(self.totals(),(0,0,0,0,0))
        with closing(sqlite3.connect(self.gate)) as db,db:
            db.execute("UPDATE calls SET status='unknown' WHERE id='old'")
        self.ingest(t,self.run)
        self.assertEqual(self.totals(),(1,0,0,0,0))

    def test_delivery_hold_after_checkpoint_blocks_only_affected_task(self):
        t=pr.SOE
        self.clear(t)
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("INSERT INTO runs(id,task,at,status) VALUES(1,?,?,?)",(t,self.at.isoformat(),'ok'))
            db.execute("INSERT INTO evidence(id,object_id,first_run,fingerprint) VALUES(1,'x',1,'x')")
            db.execute("INSERT INTO alerts(object_id,evidence_id,state) VALUES('x',1,'uncertain')")
        s=self.read(t);s['current']['before']['last']=1;self.write(t,s)
        with self.assertRaisesRegex(ValueError,'待核送达'):self.ingest(t,self.run)
        self.clear(pr.FIT)
        self.ingest(pr.FIT,self.run)
        self.assertEqual(self.totals()[0],2)

    def test_missing_or_inconsistent_binding_and_sibling_id_fail_closed(self):
        for t in TASKS:
            self.clear(t)
            p=self.rt/'periodic'/t/'binding.json'
            b=json.loads(p.read_text())
            for field,value in [('digest','wrong'),('task',pr.PREP),('hours',[4,16]),('previous',self.at.timestamp()*1000)]:
                save(p,{**b,field:value})
                with self.assertRaises(ValueError):self.ingest(t,self.run)
            p.unlink()
            with self.assertRaises(ValueError):self.ingest(t,self.run)
        self.assertEqual(self.totals(),(0,0,0,0,0))

    def test_no_receipt_finish_does_not_grant_or_advance(self):
        self.clear(pr.FIT)
        pending=self.read(pr.FIT)
        with self.assertRaises(ValueError):
            self.call(pr.FIT,'finish',dict(outcome='ok',checks={}))
        self.assertEqual(self.read(pr.FIT),pending)
        self.assertEqual(self.totals(),(0,0,0,0,0))

    def test_long_term_and_different_run_stay_protected(self):
        t=pr.SOE
        self.write(t,dict(task=t,mode='accepted'))
        self.assertEqual(self.call(t)['action'],'LONG_TERM')
        with self.assertRaises(ValueError): self.ingest(t,self.run)
        self.call(t,'checkpoint'); self.ingest(t,self.run)
        self.assertEqual(self.call(t,'finish',dict(outcome="ok",checks={}))['action'],'LONG_TERM')
        with self.assertRaises(ValueError):self.ingest(t,self.run)
        self.assertEqual(self.totals(),(1,0,0,0,0))

if __name__=='__main__':unittest.main()
