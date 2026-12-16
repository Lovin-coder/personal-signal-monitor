"""Offline checks for the adapter. Never launch the installed skill or MCP."""

import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from psm import inbox


KEY = "0123456789abcdefabcd"


class InboxAdapterTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name) / "test home #1"
        self.base = home / "Local"
        app = self.base / "CodexMail163"
        self.python = app / "venv" / "Scripts" / "python.exe"
        self.server = app / "server.py"
        self.script = home / ".codex" / "skills" / "interview-inbox" / "scripts" / "inbox.py"
        self.db = self.base / "CodexInterviewInbox" / "inbox.db"
        for file in (self.python, self.server, self.script):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        for mocked in (
            patch.dict(os.environ, LOCALAPPDATA=str(self.base)),
            patch.object(Path, "home", return_value=home),
        ):
            mocked.start()
            self.addCleanup(mocked.stop)
        runner = patch.object(inbox.subprocess, "run", autospec=True)
        self.run_child = runner.start()
        self.addCleanup(runner.stop)
        self.run_child.return_value.returncode = 0

    def diagnostic(self, action, expected=0):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(inbox.main([action]), expected)
        self.run_child.assert_not_called()
        return json.loads(output.getvalue())

    def test_all_original_actions_have_fixed_argv_and_no_shell(self):
        expected = [str(self.python), "-E", "-s", "-X", "utf8", str(self.script)]
        for action in "scan take sending sent skip local uncertain release".split():
            with self.subTest(action=action):
                argv = [action] if action == "scan" else [action, KEY]
                self.assertEqual(inbox.main(argv), 0)
                self.run_child.assert_called_once_with(
                    expected + argv, shell=False, stdin=subprocess.DEVNULL, check=False
                )
                self.run_child.reset_mock()
        self.assertFalse(self.db.parent.exists())

    def test_invalid_commands_never_reach_skill(self):
        for argv in (
            [], ["send_email", KEY], ["batch_send", KEY], ["send", KEY],
            ["take"], ["sent", ""], ["release", KEY.upper()], ["take", KEY + "0"],
            ["sending", KEY[:-1]], ["take", KEY + "\n"], ["take", "a" * 18 + ";&"],
            ["take", KEY, "--extra"], ["scan", KEY], ["status", KEY], ["doctor", KEY],
        ):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                inbox.main(argv)
            self.assertEqual(error.exception.code, 2)
        self.run_child.assert_not_called()
        self.assertFalse(self.db.parent.exists())

    def test_transition_failure_is_passed_through_without_retry(self):
        self.run_child.return_value.returncode = 17
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(inbox.main(["sending", KEY]), 17)
        self.assertEqual(output.getvalue(), "")
        self.run_child.assert_called_once()

    def test_doctor_does_not_create_state_or_connect(self):
        result = self.diagnostic("doctor")
        self.assertTrue(result["ok"])
        self.assertFalse(result["state_exists"])
        self.assertFalse(self.db.parent.exists())
        self.server.unlink()
        result = self.diagnostic("doctor", expected=1)
        self.assertFalse(result["mcp_server"])
        self.assertFalse(result["ok"])
        self.assertIn("error", self.diagnostic("scan", expected=1))

    def test_status_reads_only_aggregate_counts_in_existing_database(self):
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE queue (k TEXT, state TEXT)")
            db.executemany("INSERT INTO queue VALUES (?, ?)", [
                ("private-a", "new"), ("private-b", "new"), ("private-c", "uncertain")
            ])
            db.commit()
        before = self.db.read_bytes()
        with patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
            self.assertEqual(self.diagnostic("status"), {"new": 2, "uncertain": 1})
        connect.assert_called_once_with(self.db.as_uri() + "?mode=ro", uri=True, timeout=8)
        self.assertEqual(before, self.db.read_bytes())

    def test_status_does_not_create_or_repair_state(self):
        self.assertIn("error", self.diagnostic("status", expected=1))
        self.assertFalse(self.db.parent.exists())
        self.db.parent.mkdir()
        self.db.write_bytes(b"bad data")
        self.assertIn("error", self.diagnostic("status", expected=1))
        self.assertEqual(self.db.read_bytes(), b"bad data")

    def test_missing_interpreter_never_falls_back_to_path(self):
        self.python.unlink()
        self.assertIn("error", self.diagnostic("scan", expected=1))
        self.assertFalse(self.diagnostic("doctor", expected=1)["interpreter"])

    def test_missing_or_relative_state_path_is_rejected(self):
        for path in ("", "local"):
            with patch.dict(os.environ, LOCALAPPDATA=path):
                self.assertIn("error", self.diagnostic("scan", expected=1))
                self.assertIn("error", self.diagnostic("status", expected=1))


if __name__ == "__main__":
    unittest.main()
