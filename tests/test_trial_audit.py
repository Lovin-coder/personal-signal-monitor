"""Regression tests of MCP call metadata using only synthetic turns and temporary files."""
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "tools/trial_audit.py"
TASK = "bank_and_cmb_internship"
SINCE = "2026-12-16T00:30:00+08:00"
UNTIL = "2026-12-23T00:30:00+08:00"
START_SECOND = int(datetime.fromisoformat(SINCE).timestamp())
STOP_SECOND = int(datetime.fromisoformat(UNTIL).timestamp())
CALL = dict(id="call_synthetic-Identifier", started=START_SECOND, server="xiaohongshu",
            tool="search_feeds", status="completed")


class AuditTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "审计 测试" / "test.db"

    def cli(self, *args, data=None, expected=0):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(CLI),
                               *args, "--db", str(self.db)], input=json.dumps(data),
                              encoding="utf8", capture_output=True, cwd=self.db.parents[1])
        self.assertEqual(proc.returncode, expected, proc.stderr)
        for marker in (CALL["id"], "must-remain-private", "someone@example.org"):
            self.assertNotIn(marker, proc.stdout + proc.stderr)
            if self.db.exists():
                self.assertNotIn(marker.encode(), self.db.read_bytes())
        if expected == 0:
            return json.loads(proc.stdout)

    def capture(self, rows, task=TASK, expected=0):
        return self.cli("capture", task, "-", data=rows, expected=expected)

    def report(self, *flags):
        before = self.db.read_bytes()
        result = self.cli("report", "--since", SINCE, "--until", UNTIL, *flags)
        self.assertEqual(self.db.read_bytes(), before)
        return result

    def test_deduplication_and_terminal_status(self):
        active = dict(CALL, status="inProgress")
        data = self.capture([active, active])
        self.assertEqual((data["added"], data["unchanged"]), (1, 1))
        self.assertIsNone(self.report()["total"]["transport_success_rate"])
        self.assertEqual(self.capture([CALL])["updated"], 1)
        replay = self.capture([active, dict(CALL, status="failed")])
        self.assertEqual(replay["unchanged"], 2)
        self.capture([dict(CALL, id="other", status="failed"),
                      dict(CALL, id="unknown-1", status="unknown"),
                      dict(CALL, id="cancelled-1", status="cancelled")])
        report = self.report()
        self.assertEqual(report["providers"]["xhs"], report["tools"]["xhs/search_feeds"])
        self.assertEqual(report["total"]["completed"], 1)
        self.assertEqual(report["total"]["calls"], 4)
        self.assertEqual(report["total"]["transport_success_rate"], 0.5)

    def test_tools_tasks_and_boundaries(self):
        self.capture([dict(CALL, server="codex_apps", tool="firecrawl.firecrawl_credit_usage"),
                      dict(CALL, id="mail", server="codex_apps", tool="gmail.search_emails"),
                      dict(CALL, id="cloud", server="codex_apps", tool="automations.peek"),
                      dict(CALL, id="mail2", server="codex_apps", tool="gmail_search_emails"),
                      dict(CALL, id="pre", started=START_SECOND - 1),
                      dict(CALL, id="end", started=STOP_SECOND)])
        self.capture([dict(CALL,server="bailian-websearch",tool="bailian_web_search")], "winter_internship")
        self.capture([dict(CALL,server="netease-mail-mcp",tool="search_emails")], "interview_inbox")
        report = self.report()
        self.assertEqual(len(report["tasks"]), 5)
        self.assertEqual(report["total"]["calls"], 4)
        self.assertEqual(set(report["tools"]), {"firecrawl/firecrawl_credit_usage",
                                                "gmail/search_emails", "automations/peek"})
        self.assertEqual(report["providers"]["gmail"]["calls"], 2)
        extra = self.report("--all-tasks")
        self.assertEqual(extra["total"]["calls"], 6)
        self.assertEqual(extra["tasks"]["winter_internship"]["calls"], 1)
        self.assertEqual(extra["providers"]["bailian"]["calls"], 1)
        self.assertEqual(extra["providers"]["netease"]["calls"], 1)

    def test_reject_private_fields_and_rollback(self):
        self.capture([CALL])
        next_row = dict(CALL, id="another")
        for fields in (dict(argumentsPreview="must-remain-private"), dict(result={}),
                       dict(status="must-remain-private"), dict(server="someone@example.org"),
                       dict(id="https://private.invalid"), dict(tool="gmail.mail()"),
                       dict(started=True), dict(started=START_SECOND * 1000),
                       dict(tool="different")):
            self.capture([next_row, dict(CALL, **fields)], expected=1)
        self.capture({"calls": [CALL]}, expected=1)
        self.capture([], task="outside", expected=2)
        self.assertEqual(self.report()["total"]["calls"], 1)
        self.cli("report", "--since", UNTIL, "--until", SINCE, expected=2)
