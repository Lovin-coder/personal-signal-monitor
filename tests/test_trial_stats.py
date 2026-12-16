"""Run the trial summary CLI against temporary synthetic ledgers only."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from psm import signals


TOOL = Path(__file__).resolve().parents[1] / "tools/trial_stats.py"
START = "2026-12-16T08:00:00+08:00"
MID = "2026-12-18T08:00:00+08:00"
END = "2026-12-23T08:00:00+08:00"
STATE = "state_owned_recruitment"
MATCH = "high_match_job_scan"
BANK = "bank_and_cmb_internship"
JOB = dict(kind="job", key="demo/2027/成都/A", title="不可输出的正文",
           url="https://example.org/hidden")


class TrialStatsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "合成 ledger.db"
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript(signals.SCHEMA)

    def scan(self, task, *items, at=START, status="ok"):
        signals.ingest(self.db, dict(task=task, items=list(items), status=status), at)

    def ack(self, n, receipt="private-receipt", at=MID):
        signals.delivery(self.db, "claim", n, None, at)
        signals.delivery(self.db, "ack", n, receipt, at)

    def cli(self, since=START, until=END, path=None, expected=0):
        self.db.commit()
        before = self.path.read_bytes()
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(TOOL),
                               "--db", str(path or self.path), "--since", since, "--until", until],
                              capture_output=True, encoding="utf8")
        self.assertEqual(proc.returncode, expected, proc.stderr)
        self.assertEqual(self.path.read_bytes(), before)
        for secret in ("private-receipt", "不可输出的正文", "example.org", "private-reference"):
            self.assertNotIn(secret, proc.stdout + proc.stderr)
        if not expected:
            return json.loads(proc.stdout)

    def test_shared_evidence_and_shared_mail(self):
        self.scan(STATE, JOB, dict(JOB, key="second"))
        self.scan(MATCH, JOB, dict(JOB, key="third"))
        self.scan(MATCH, JOB)
        self.scan(BANK, status="failed")
        self.scan("hainan666", status="partial")
        for i in range(1, 4):
            self.ack(i)
        self.scan("winter_internship", dict(JOB, kind="internship"))
        self.scan("phd_admissions", dict(JOB, kind="phd"))
        self.ack(4, "private-receipt2")
        self.ack(5, "private-receipt3")
        result = self.cli()
        self.assertEqual(len(result["tasks"]), 5)
        for task in (STATE, MATCH):
            self.assertEqual(result["tasks"][task]["objects"], 2)
            self.assertEqual(result["tasks"][task]["ack_receipts"], 1)
        self.assertEqual(result["tasks"][MATCH]["first_alerts"], 1)
        total = result["total"]
        self.assertEqual(total["objects"], 3)
        self.assertEqual(total["runs"], 5)
        self.assertEqual(total["run_states"], {"ok": 3, "partial": 1, "failed": 1})
        self.assertEqual(total["alert_states"]["acknowledged"], 3)
        self.assertEqual(total["ack_receipts"], 1)

    def test_suppression_and_change(self):
        self.scan(STATE, JOB)
        signals.suppress(self.db, 1, "cloud", "private-reference", START)
        self.scan(MATCH, dict(JOB, source="official"), at=MID)
        self.scan(MATCH, dict(JOB, source="official", change="new stage"), at=MID)
        result = self.cli()
        self.assertEqual(result["tasks"][STATE]["suppressed_by"]["cloud"], 1)
        self.assertEqual(result["tasks"][MATCH]["change_alerts"], 2)
        total = result["total"]
        self.assertEqual(total["first_alerts"], 1)
        self.assertEqual(total["objects"], 1)
        self.assertEqual(total["ack_receipts"], 0)
        for state in ("superseded", "pending", "suppressed"):
            self.assertEqual(total["alert_states"][state], 1)

    def test_boundaries_ack_time_and_legacy_schema(self):
        self.db.execute("DROP TABLE suppressions")
        self.scan(STATE, JOB, at="2026-12-16T07:59:59+08:00")
        self.scan(MATCH, JOB, dict(JOB, key="second"))
        self.scan(BANK, dict(JOB, key="third"), at=END)
        self.ack(1, at=START)
        self.ack(2, "private-receipt2", at=END)
        result = self.cli(since="2026-12-16T00:00:00Z")
        self.assertEqual(result["since"], START)
        self.assertEqual(result["total"]["objects"], 2)
        self.assertEqual(result["total"]["runs"], 1)
        self.assertEqual(result["total"]["first_alerts"], 1)
        self.assertEqual(result["tasks"][STATE]["ack_receipts"], 1)
        self.assertEqual(result["tasks"][MATCH]["ack_receipts"], 0)

    def test_requires_aware_ordered_window_and_existing_db(self):
        self.cli(since=END, expected=2)
        self.cli(since=START[:-6], expected=2)
        missing = self.path.with_name("missing.sqlite3")
        self.cli(path=missing, expected=1)
        self.assertFalse(missing.exists())
