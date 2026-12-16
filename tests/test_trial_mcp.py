"""Synthetic retrieval data exercises the report without accessing connected tools."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / "tools/trial_mcp.py"
START = "2026-12-16T00:30:00+08:00"
END = "2026-12-23T00:30:00+08:00"
BANK = "bank_and_cmb_internship"
STATE = "state_owned_recruitment"


class TrialMcpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "临时 检索.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
          CREATE TABLE calls(id TEXT PRIMARY KEY, task TEXT, provider TEXT, tool TEXT,
            started TEXT, status TEXT, units REAL, unit TEXT, private TEXT);
          CREATE TABLE findings(call_id TEXT, event_hash TEXT, UNIQUE(call_id,event_hash));
        """)
        self.n = 0

    def call(self, status="success", task=BANK, provider="xhs", tool="search_feeds",
             at=START, cost=None, unit=None, events=()):
        self.n += 1
        uid = f"hidden-uid-{self.n}"
        self.db.execute("INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?)",
                        (uid, task, provider, tool, at, status, cost, unit, "不应打印的内容"))
        self.db.executemany("INSERT INTO findings VALUES (?,?)",
                            [(uid, "hidden-event-" + key) for key in events])

    def cli(self, *options, since=START, until=END, expected=0, path=None):
        self.db.commit()
        before = self.path.read_bytes()
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(TOOL), "--db", str(path or self.path),
             "--since", since, "--until", until, *options],
            capture_output=True, encoding="utf8",
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertEqual(before, self.path.read_bytes())
        for private in ("hidden-event-", "hidden-uid-", "不应打印的内容"):
            self.assertNotIn(private, result.stdout + result.stderr)
        if not expected:
            return result.stdout if "--markdown" in options else json.loads(result.stdout)

    def test_known_outcomes_only_in_success_denominator(self):
        states = ("success", "partial", "timeout", "verification", "quota", "error",
                  "restricted", "login", "unknown", "running", "cache", "blocked", "stale", "busy")
        for state in states:
            self.call(state)
        data = self.cli()
        row = data["providers"]["xhs"]
        self.assertEqual(row["calls"], 10)
        self.assertEqual(row["failed"], 6)
        self.assertEqual(row["finished"], 8)
        self.assertEqual(row["success_rate"], 0.125)
        self.assertEqual(row["states"], dict.fromkeys(states, 1))
        self.assertIsNone(row["units"])
        self.assertEqual(row["unmeasured_calls"], 10)
        self.assertIsNone(data["providers"]["firecrawl"]["success_rate"])
        self.assertEqual(len(data["tasks"]), 5)
        self.assertIn("12.5%", self.cli("--markdown"))

    def test_findings_counted_once_and_compared_with_web(self):
        self.call(events=("a", "b", "c"))
        self.call(events=("a", "b"))
        self.call("partial", task=STATE, tool="get_feed_detail", events=("b", "c"))
        self.call(provider="web", tool="run", task=STATE, events=("c", "d"))
        self.call("cache", provider="zhihu", events=("b", "f"))
        self.call("timeout", provider="zhihu", events=("a", "g"))
        data = self.cli()
        self.assertEqual(data["total"]["calls"], 5)
        self.assertEqual(data["total"]["findings"], 4)
        self.assertEqual(data["total"]["exclusive"], 3)
        self.assertEqual(data["providers"]["xhs"]["exclusive"], 2)
        self.assertEqual(data["providers"]["xhs"]["shared"], 1)
        self.assertEqual(data["providers"]["web"]["exclusive"], 1)
        self.assertEqual(data["providers"]["zhihu"]["findings"], 0)
        self.assertEqual(data["tools"]["xhs.search_feeds"]["exclusive"], 1)
        self.assertEqual(data["tasks"][BANK]["findings"], 3)
        self.assertEqual(data["tasks"][STATE]["shared"], 2)

    def test_quota_measurement_only_and_scope(self):
        self.call(provider="firecrawl", tool="scrape", cost=1, unit="credits")
        self.call(provider="firecrawl", tool="search", cost=0, unit="credits")
        self.call(provider="firecrawl", tool="search", cost=None, unit="credits")
        self.call("cache", provider="firecrawl", tool="search", cost=7, unit="credits")
        self.call(provider="zhihu", tool="search", cost=2, unit="credits")
        self.call(provider="zhihu", tool="search", cost=3, unit="queries")
        self.call(task="winter_internship", cost=4, unit="requests")
        self.call(task="interview_inbox", events=("interview",))
        data = self.cli()
        self.assertEqual(data["total"]["calls"], 5)
        self.assertEqual(data["total"]["units"],
                         {"firecrawl.credits": 1, "zhihu.credits": 2, "zhihu.queries": 3})
        self.assertEqual(data["providers"]["firecrawl"]["measured_calls"], 2)
        self.assertEqual(data["tools"]["firecrawl.search"]["unmeasured_calls"], 1)
        self.assertEqual(data["tools"]["firecrawl.search"]["units"], {"credits": 0})
        self.assertEqual(data["total"]["findings"], 0)
        full = self.cli("--all-tasks")
        self.assertEqual(full["total"]["calls"], 7)
        self.assertEqual(full["tasks"]["interview_inbox"]["findings"], 1)

    def test_empty_db_boundary_and_errors(self):
        self.call(at="2026-12-16T00:29:59.999999+08:00")
        self.call(at=END)
        self.assertIsNone(self.cli()["first_recorded"])
        self.call(at="2026-12-22T16:29:59.999999Z")
        self.call(at=START)
        data = self.cli(since="2026-12-15T16:30:00Z")
        self.assertEqual(data["first_recorded"], START)
        self.assertEqual(data["total"]["calls"], 2)
        self.cli(since=START[:-6], expected=2)
        self.cli(since=END, expected=2)
        missing = self.path.with_name("missing.db")
        self.cli(path=missing, expected=1)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
