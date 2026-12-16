"""Cross-channel deduplication regression tests on a disposable ledger."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from psm import signals


class SuppressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/"signals.db"
        self.at = "2026-12-16T10:00:00+08:00"

    def cli(self, *args, error=False):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = signals.main(["--db",str(self.db),"--at",self.at,*map(str,args)])
        self.assertEqual(status, int(error), output.getvalue())
        return json.loads(output.getvalue())

    def add(self, **fields):
        item = dict(kind="job", key="demo/2027/成都/test", title="示例岗位",
                    url="https://example.org/test")
        item.update(fields)
        scan = dict(task="high_match_job_scan", status="ok", items=[item])
        path = self.db.with_suffix(".json")
        path.write_text(json.dumps(scan), encoding="utf8")
        return self.cli("ingest",path)

    def skip(self, alert=1, basis="cloud", reference="run-01", error=False):
        return self.cli("suppress",alert,"--basis",basis,"--reference",reference,error=error)

    def test_first_suppression_on_old_ledger_and_future_revisions(self):
        self.add()
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("DROP TABLE suppressions")  # simulate a pre-upgrade ledger
        for n, basis, ref in [(1,"cloud","abc-456"),(2,"local","PSMJOB23"),
                              (3,"baseline","baseline:2026-12-16")]:
            self.skip(n,basis,ref)
            self.assertEqual(self.cli("pending"), [])
            self.cli("claim",n,error=True)
            self.cli("ack",n,"--receipt","unrelated",error=True)
            self.skip(n,error=True)
            record = self.cli("deliveries")[0]
            self.assertEqual(record["state"],"suppressed")
            self.assertEqual((record["basis"],record["reference"]),(basis,ref))
            self.assertIsNone(record["receipt"])
            self.assertEqual(self.add()["alerts"],0)
            self.assertEqual(self.add(change=f"v{n}")["alerts"],1)
            self.assertEqual(self.cli("pending")[0]["alert_id"],n+1)

    def test_preexisting_delivery_states_are_not_suppressible(self):
        self.add()
        self.add(source="official")
        self.skip(1,error=True)
        for args in [("claim",2),("uncertain",2),("ack",2,"--receipt","msg-001")]:
            self.cli(*args)
            self.skip(2,error=True)
        sent, old = self.cli("deliveries")
        self.assertEqual(old["state"],"superseded")
        self.assertEqual((sent["state"],sent["receipt"]), ("acknowledged","msg-001"))

    def test_expired_and_inconsistent_pending_states_are_rejected(self):
        self.add(deadline="2026-12-16T10:10:00+08:00")
        self.at = "2026-12-16T10:10:00+08:00"
        self.skip(error=True)
        self.add(deadline="2026-12-17")
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            with db:
                db.execute("UPDATE alerts SET receipt='old-receipt' WHERE id=2")
            self.skip(2,error=True)
            with db:
                db.execute("UPDATE alerts SET receipt=NULL WHERE id=2")
                db.execute("UPDATE current SET selected=1")
            self.skip(2,error=True)
        self.assertEqual(self.cli("deliveries")[0]["state"],"pending")

    def test_reject_private_or_unbounded_references(self):
        self.add()
        for value in ("","name@example.org","13800000000","https://example.org",
                      "cookie:demo","a"*97,"msg%40example.org","run\nother"):
            self.skip(reference=value,error=True)
        self.assertEqual(len(self.cli("pending")),1)

    def test_rollback_if_evidence_of_suppression_cannot_be_saved(self):
        self.add()
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("""CREATE TRIGGER block_insert BEFORE INSERT ON suppressions
                          BEGIN SELECT RAISE(ABORT,'mock failure'); END""")
        self.skip(error=True)
        self.assertEqual(len(self.cli("pending")),1)
        self.assertEqual(self.cli("deliveries")[0]["state"],"pending")
