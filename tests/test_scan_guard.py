"""Exercise the ledger's real CLI with synthetic live bindings. No mailbox, scheduler or network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from psm import signals
from psm.periodic_run import heartbeat_slot

ROOT=Path(__file__).resolve().parents[1]
SC='sichuan_talent_introduction'
SOE='state_owned_recruitment'

def save(p,v):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(v,ensure_ascii=False),encoding='utf8')

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

class OrderedLedger(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.rt=self.root/'runtime'
        self.folder=self.rt/'l37-sc'
        self.folder.mkdir(parents=True)
        self.home=self.root/'home'
        self.host=self.home/'sqlite/codex.db'
        self.host.parent.mkdir(parents=True)
        self.db=self.rt/'signals.sqlite3'
        self.at=datetime.now(signals.CST).replace(microsecond=0)
        self.period=heartbeat_slot(self.at,self.at,(9,16),15)
        self.run=self.period.strftime('sc37-%Y%m%d-%H%M')
        self.file=self.root/'公开扫描.json'
        self.input={'task':SC,'items':[],'status':'ok'}
        self.auto=dict(id='demo',kind='heartbeat',name='mock',status='ACTIVE',target_thread_id='testchat',
                       rrule='FREQ=DAILY;BYHOUR=9,16;BYMINUTE=15;BYSECOND=0',model=None,reasoning_effort=None,
                       notification_policy=None,next_run_nominal_at=int((self.at-timedelta(days=2)).timestamp()*1000))
        with closing(sqlite3.connect(self.host)) as c,c:
            c.execute('CREATE TABLE automations('+','.join(self.auto)+',last_run_at,prompt)')
            c.execute('INSERT INTO automations VALUES('+','.join('?' for _ in range(len(self.auto)+2))+')',
                      (*self.auto.values(),int(self.at.timestamp()*1000),'approved'))
        with closing(sqlite3.connect(self.db)) as c:c.executescript(signals.SCHEMA)
        with closing(sqlite3.connect(self.folder/'serial.sqlite3')):pass
        save(self.folder/'backup/original.json',dict(automation=self.auto))
        save(self.folder/'baseline.json',dict(prompt_hash=digest('approved'),task=SC,target='testchat',
             scheduled=self.period.isoformat(),snapshot={'unknown':{}}))
        self.state=dict(mode='trial',rounds=[dict(run=self.run,slot=self.period.isoformat(),state='collecting',
                  before=dict(highrun=0),pending=None,metrics={'runs':[]},observations={'jobs':0})])
        self.record=self.state['rounds'][0]
        self.save()
        home=patch.dict(os.environ,CODEX_HOME=str(self.home));home.start();self.addCleanup(home.stop)
        guard=patch.object(socket.socket,'connect',side_effect=AssertionError('offline'));guard.start()
        self.addCleanup(guard.stop)

    def save(self):
        save(self.folder/'state.json',self.state)
        save(self.file,self.input)

    def count(self):
        with closing(sqlite3.connect(self.db)) as c:
            return tuple(c.execute('SELECT count(*) FROM '+k).fetchone()[0] for k in ('runs','evidence','hits','alerts'))

    def cli(self,run=None,*,db=None,at=False):
        cmd=[sys.executable,'-X','utf8','-B',str(ROOT/'run_psm.py'),'signals','--db',str(db or self.db)]
        if at:cmd+=['--at','2001-01-01']
        cmd+=['ingest',str(self.file)]
        if run:cmd+=['--run',run]
        return subprocess.run(cmd,capture_output=True,encoding='utf8',timeout=20,cwd=self.root)

    def test_incident_no_prewrite_no_write(self):
        initial=self.count()
        for run in (None,self.run):
            bad=self.cli(run)
            self.assertNotEqual(bad.returncode,0)
            self.assertIn("prewrite",bad.stderr)
            self.assertEqual(self.count(),initial)
        with closing(sqlite3.connect(self.db)) as c,c:
            c.row_factory=sqlite3.Row
            with self.assertRaises(ValueError):signals.ingest(c,self.input,self.at.isoformat())
        self.assertEqual(self.count(),initial)
        self.record['state']='cleared'
        self.save()
        self.assertEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(1,0,0,0))

    def test_duplicate_and_conflicting_writers(self):
        self.record['state']='cleared';self.save()
        with ThreadPoolExecutor(2) as pool:
            calls=list(pool.map(self.cli,[self.run,self.run]))
        self.assertEqual(sorted(x.returncode for x in calls),[0,1],[(x.returncode,x.stderr) for x in calls])
        self.assertEqual(self.count(),(1,0,0,0))
        self.input.update(status='partial',error='模拟缺口');self.save()
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(1,0,0,0))

    def test_run_binding_and_real_clock(self):
        self.record['state']='cleared';self.save()
        self.assertNotEqual(self.cli().returncode,0)
        self.assertNotEqual(self.cli('sc37-19990101-1040').returncode,0)
        self.assertNotEqual(self.cli(self.run,at=True).returncode,0)
        with closing(sqlite3.connect(self.host)) as c,c:
            c.execute('UPDATE automations SET last_run_at=last_run_at-86400000')
        self.assertNotEqual(self.cli(self.run).returncode,0)
        with closing(sqlite3.connect(self.host)) as c,c:
            c.execute("UPDATE automations SET last_run_at=last_run_at+86400000,prompt='different'")
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(0,0,0,0))

    def test_invalid_or_closed_stages_do_not_write(self):
        for phase in ['recorded','done','failed','stopped','partial']:
            self.record['state']=phase;self.save()
            self.assertNotEqual(self.cli(self.run).returncode,0,phase)
        self.record.update(state='cleared',pending={'unsettled':1});self.save()
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.record['pending']=None;self.state['mode']='stopped';self.save()
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.state['mode']='trial';self.save()
        (self.folder/'state.json').unlink()
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(0,0,0,0))

    def test_invalid_scan_rolls_back_then_corrected(self):
        self.record.update(state='cleared')
        self.input['items']=[{'kind':'not-a-role'}];self.save()
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(0,0,0,0))
        self.input.update(items=[],status='partial',error='缺口');self.save()
        self.assertEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(1,0,0,0))

    def test_sibling_job_does_not_consume_this_window(self):
        self.record['state']='cleared'
        self.input.update(task=SOE);self.save()
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.cli().returncode,0)
        self.input.update(task=SC);self.save()
        self.assertEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(2,0,0,0))

    def test_legacy_must_be_the_explicit_later_window(self):
        old=self.record.copy()
        old.update(state='stopped',run='sc37-20010101-1500')
        self.state.update(mode='stopped',stop=['availability'],rounds=[old])
        self.save()
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.state.update(last_legacy=self.run)
        self.save()
        self.assertEqual(self.cli(self.run).returncode,0)
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(1,0,0,0))

    def test_failed_receipt_rolls_back_scan_and_alert(self):
        self.record['state']='cleared'
        self.input['items']=[dict(kind="job",key="demo/tech/a",title="公开岗位",source="official",
                                 url="https://example.org/job")]
        self.save()
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("CREATE TABLE scheduled_scans(task,run_key,scan_hash,run_id)")
            c.execute("CREATE TRIGGER reject BEFORE INSERT ON scheduled_scans BEGIN SELECT RAISE(ABORT,'receipt_failed'); END;")
        refused=self.cli(self.run)
        self.assertIn("IntegrityError",refused.stderr)
        self.assertEqual(self.count(),(0,0,0,0))
        with closing(sqlite3.connect(self.db)) as c,c:c.execute('DROP TRIGGER reject')
        self.assertEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(1,1,1,1))

    def test_page_and_receipt_match(self):
        from psm import job_review,scan_guard
        page=self.rt/'page.html'
        with self.assertRaises(ValueError):job_review.sync(page,self.db,self.input)
        self.assertFalse(page.exists())
        self.record['state']='cleared'
        self.save()
        saved=self.cli(self.run)
        self.assertEqual(saved.returncode,0,saved.stderr)
        rid=json.loads(saved.stdout)['run_id']
        with closing(sqlite3.connect(self.db)) as c:
            self.assertTrue(scan_guard.receipt_matches(c,SC,run=self.run,run_id=rid))
            self.assertFalse(scan_guard.receipt_matches(c,SC,run=self.run,run_id=rid+1))
            self.assertFalse(scan_guard.receipt_matches(c,SC,run='sc37-20010101-1500'))
            self.assertTrue(scan_guard.receipt_matches(c,SC,scan=json.loads(json.dumps(self.input,sort_keys=True))))
        job_review.sync(page,self.db,self.input)
        before=page.read_bytes()
        with self.assertRaises(ValueError):job_review.sync(page,self.db,dict(self.input,status="failed"))
        self.assertEqual(page.read_bytes(),before)
        self.assertFalse(job_review.sync(page,self.db,self.input,check=True)['changed'])

    def test_approval_cannot_be_reused_after_stop(self):
        self.record['state']='cleared'
        self.state['stop']=['manual']
        self.save()
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(0,0,0,0))

    def test_missing_runner_directory_never_unlocks_deployed_ledger(self):
        (self.rt/'periodic').mkdir()
        self.folder.rename(self.rt/'not-loaded')
        self.assertNotEqual(self.cli().returncode,0)
        self.assertEqual(self.count(),(0,0,0,0))

    def test_preexisting_write_after_clear_is_not_repeated(self):
        self.record['state']='cleared';self.save()
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute('INSERT INTO runs(task,at,status) VALUES(?,?,?)',(SC,self.at.isoformat(),'ok'))
        self.assertNotEqual(self.cli(self.run).returncode,0)
        self.assertEqual(self.count(),(1,0,0,0))

if __name__=='__main__':unittest.main()
