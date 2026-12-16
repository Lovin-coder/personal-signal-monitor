"""Cloud scheduler metadata CLI tests. All runs and databases are synthetic."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import UUID


TOOL = Path(__file__).resolve().parents[1] / "tools/trial_cloud.py"
BANK = "bank_and_cmb_internship"
START = "2026-12-16T08:00:00+08:00"
END = "2026-12-23T08:00:00+08:00"


def run_row(n, status="completed"):
    return dict(id=str(UUID(int=n)), scheduled_for="2026-12-16T00:00:00Z",
                started_at="2026-12-15T23:59:45.123450Z",
                completed_at=None if status == "in_progress" else "2026-12-16T00:07:31Z",
                recorded_status=status, content_text="must-remain-private",
                unrelated={"email": "someone@example.org"})


class TrialCloudTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "合成 数据" / "mock.db"

    def cli(self, *args, data=None, expected=0, global_db=False):
        db = ["--db", str(self.path)]
        options = [*db, *args] if global_db else [*args, *db]
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(TOOL), *options],
            input=json.dumps(data), encoding="utf8", capture_output=True,
            cwd=self.path.parents[1])
        self.assertEqual(proc.returncode, expected, proc.stderr)
        for text in ("must-remain-private", "someone@example.org", str(UUID(int=1))):
            self.assertNotIn(text, proc.stdout + proc.stderr)
            if self.path.exists():
                self.assertNotIn(text.encode(), self.path.read_bytes())
        if expected == 0:
            return json.loads(proc.stdout)

    def report(self):
        before = self.path.read_bytes()
        result = self.cli("report", "--since", START, "--until", END)
        self.assertEqual(self.path.read_bytes(), before)
        return result

    def test_rolling_page_overlap_and_terminal_protection(self):
        rows = [run_row(n) for n in range(1, 25)] + [run_row(25, "in_progress")]
        first = self.cli("capture", BANK, "-", data=rows, global_db=True)
        self.assertEqual(first["added"], 25)
        newer = rows[10:-1] + [run_row(25, "failed")] + [run_row(n) for n in range(26, 36)]
        result = self.cli("capture", BANK, "-", data=newer)
        self.assertEqual(result, dict(task=BANK, added=10, updated=1, unchanged=14))
        stale = self.cli("capture", BANK, "-", data=rows + [run_row(25)])
        self.assertEqual(stale["unchanged"], 26)
        report = self.report()
        self.assertEqual(len(report["tasks"]), 5)
        self.assertEqual(report["total"]["runs"], 35)
        self.assertEqual(report["tasks"][BANK]["run_states"],
                         dict(completed=34, failed=1, in_progress=0, no_update=0))

    def test_window_uses_scheduled_time_not_start_or_completion(self):
        inp = self.path.parents[1] / "history.json"
        inp.write_text(json.dumps([run_row(1, "no_update"),
                                   dict(run_row(2), scheduled_for=END, started_at=END,
                                        completed_at=None)]), encoding="utf-8-sig")
        self.cli("capture", "hainan666", str(inp))
        self.cli("capture", BANK, "-", data=[run_row(3, "in_progress")])
        report = self.report()
        self.assertEqual(report["total"]["runs"], 2)
        self.assertEqual(report["total"]["run_states"]["in_progress"], 1)
        self.assertEqual(report["tasks"]["hainan666"]["run_states"]["no_update"], 1)

    def test_all_or_nothing_validation(self):
        self.cli("capture", BANK, "-", data=[])
        for fields in [dict(id="must-remain-private"), dict(recorded_status="unknown"),
                       dict(scheduled_for="2026-12-15"), dict(started_at=None),
                       dict(completed_at="2026-12-12T12:13:00Z")]:
            self.cli("capture", BANK, "-", data=[run_row(1), dict(run_row(2), **fields)], expected=1)
        self.cli("capture", BANK, "-", data={"runs": [run_row(1)]}, expected=1)
        self.cli("capture", "winter_internship", "-", data=[run_row(1)], expected=2)
        self.cli("report", "--since", END, "--until", END, expected=2)
        self.assertEqual(self.report()["total"]["runs"], 0)
