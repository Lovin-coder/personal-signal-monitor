"""An admitted gateway call can supply a private, disposable SC evidence store."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from psm import retrieval, sc_jobs
from psm.evidence_store import EvidenceStore
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import research

URL="https://example.org/notice"
TASK=sc_jobs.TASK


class IsolatedCapture(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.gate=Path(folder.name)/"admission.db"
        self.local=Path(folder.name)/"isolated.db"
        self.fetch=Mock(return_value={"items":[dict(url=URL,title="公开岗位",summary="正文"*800+"末段报名时间")]})
        guard=patch("socket.socket.connect",side_effect=AssertionError("offline"))
        guard.start()
        self.addCleanup(guard.stop)

    def ask(self,op,*,run="r1",subject="s1",task=TASK,**kw):
        req=dict(task=task,scope=dict(run=run,subject=subject),op=op,**kw)
        return research.handle(req,self.gate,self.fetch,trial_store=self.local)

    def test_real_gateway_contract_with_synthetic_connector(self):
        self.assertEqual(self.ask("context")["total"],0)
        search=self.ask("find",value="模拟公告")
        doc=self.ask("open",value=search["candidates"][0]["url"])
        self.assertEqual(self.ask("open",value=URL)["status"],"recorded")
        material=sc_jobs.verified_body(self.ask,doc["id"],URL)
        self.assertTrue(material.text.endswith("末段报名时间"))
        with self.assertRaises(ValueError):
            self.ask("page",id=doc["id"],subject="s2")
        with self.assertRaises(ValueError):
            sc_jobs.verified_body(self.ask,search["id"],URL)
        self.assertEqual(self.ask("open",value=URL,run="r2")["comparison"]["state"],"cache")
        self.assertEqual(self.fetch.call_count,2)
        with closing(sqlite3.connect(self.gate)) as db:
            self.assertEqual(db.execute("SELECT count(*),sum(claimed) FROM search_reservations").fetchone(),(2,2))
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='ev_versions'").fetchone())
            self.assertNotIn("末段报名时间",db.execute("SELECT data FROM cache WHERE origin=?",(doc["id"],)).fetchone()[0])
        with closing(sqlite3.connect(self.local)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM search_reservations").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM ev_calls").fetchone()[0],2)

    def test_fails_closed_before_admission(self):
        for req in (dict(task="high_match_job_scan",op="open",value=URL),
                    dict(task=TASK,op="open",value=URL),dict(task=TASK,op="extract",value=URL,scope=dict(run="r",subject="s"))):
            with self.assertRaises(ValueError):
                research.handle(req,self.gate,self.fetch,trial_store=self.local)
        with self.assertRaises(ValueError):
            research.handle(dict(task=TASK,op="find",value="query",scope=dict(run="r",subject="s")),
                            self.gate,self.fetch,trial_store=self.gate)
        self.assertFalse(self.gate.exists())
        self.fetch.assert_not_called()

    def test_unconfirmed_capture_and_unknown_never_replay(self):
        with patch.object(EvidenceStore,"put",side_effect=OSError("disk")):
            with self.assertRaises(RuntimeError):
                self.ask("open",value=URL)
        self.assertEqual(self.ask("context")["step"],"RECONCILE")
        self.assertEqual(self.ask("open",value=URL,run="r2")["reason"],"unresolved_request")
        self.assertEqual(self.fetch.call_count,1)
        with closing(sqlite3.connect(self.gate)) as db:
            self.assertEqual(db.execute("SELECT status FROM calls").fetchone()[0],"unknown")

    def test_disabled_and_foreign_cache(self):
        self.assertEqual(self.ask("open",value="https://www.zhihu.com/question/1")["reason"],"provider_disabled")
        self.assertFalse(self.gate.exists())
        research.handle(dict(task="high_match_job_scan",op="open",value=URL),self.gate,self.fetch)
        cached=self.ask("open",value=URL)
        self.assertEqual(cached["gap"],"no_saved_text")
        self.assertFalse({"origin","documents","payload"} & cached.keys())
        self.assertEqual(self.fetch.call_count,1)

    def test_existing_database_cannot_be_used_as_a_trial_sink(self):
        with closing(sqlite3.connect(self.local)) as db:
            db.execute("CREATE TABLE unrelated(x INTEGER)")
        before=self.local.read_bytes()
        with self.assertRaises(ValueError):
            self.ask("open",value=URL)
        self.assertEqual(before,self.local.read_bytes())
        self.assertFalse(self.gate.exists())
        self.fetch.assert_not_called()

    def test_restoring_a_settlement_does_not_repeat_the_fetch(self):
        from psm.sc_capture import Trial
        original=Trial.sync
        def interrupt(self,cid,**opts):
            if not opts.get("claimed"):
                raise OSError("settlement mirror interrupted")
            original(self,cid,**opts)
        with patch.object(Trial,"sync",interrupt), self.assertRaises(OSError):
            self.ask("open",value=URL)
        self.assertEqual(self.ask("context")["step"],"RECONCILE")
        restored=self.ask("open",value=URL)
        self.assertEqual(restored["status"],"recorded")
        self.assertEqual(self.ask("context")["unresolved"],[])
        self.assertTrue(sc_jobs.verified_body(self.ask,restored["id"],URL).text.endswith("末段报名时间"))
        self.fetch.assert_called_once()
