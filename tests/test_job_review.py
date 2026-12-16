"""Offline public fixtures for the desktop shortlist."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from psm import signals, job_review as jobs

SC, SOE, FIT = jobs.TASKS
ONE = dict(kind="job", key="甲/2027/成都/J1", title="示例岗",
           url="https://example.org/jobs", source="report")
AT = "2026-12-16T16:00:00+08:00"


class JobReviewTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name)/"demo.db"
        self.page = self.db.with_suffix(".html")

    def add(self, task, *items):
        scan = dict(task=task, status="ok", items=list(items))
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            conn.executescript(signals.SCHEMA)
            with conn:
                signals.ingest(conn, scan, AT)
        return scan

    def read(self):
        html = self.page.read_text(encoding="utf8")
        return json.loads(html.split(jobs.START)[1].split("</script>", 1)[0])

    def test_scope_and_idempotence(self):
        self.add("bank_and_cmb_internship", dict(ONE, key="bank-only"))
        self.add(SC, ONE, dict(ONE, kind="progress"))
        self.add(FIT, ONE, dict(ONE, key="甲/2027/成都/J2", deadline="2020-01-01"))
        before = self.db.read_bytes()
        self.assertTrue(jobs.sync(self.page, self.db, check=True)["changed"])
        self.assertFalse(self.page.exists())
        result = jobs.sync(self.page, self.db)
        self.assertEqual((result["total"], result["expired"]), (2, 1))
        self.assertEqual(self.read()[0]["tasks"], ["SC", "FIT"])
        self.assertFalse(jobs.sync(self.page, self.db)["changed"])
        self.assertEqual(self.db.read_bytes(), before)

    def test_revision_keeps_identity_but_rechecks_entry(self):
        scan = self.add(SOE, dict(ONE, review={"entry":"https://example.org/apply", "priority":"P0"}))
        jobs.sync(self.page, self.db, scan)
        first, = self.read()
        self.assertEqual(first["extra"]["priority"], "P0")
        self.assertFalse(jobs.sync(self.page, self.db)["changed"])
        self.add(FIT, dict(ONE, source="official", change="延期", deadline="2030-02-01"))
        self.assertEqual(jobs.sync(self.page, self.db, scan)["updated"], [first["idx"]])
        latest, = self.read()
        self.assertEqual(latest["extra"], {})
        self.assertTrue(latest["official"])
        self.assertNotEqual(latest["alert"], first["alert"])
        self.assertEqual(latest["due"], "2030-02-01T23:59:59+08:00")

    def test_untrusted_input_and_recovery(self):
        text = "</script><script>alert(1)</script>"
        scan = self.add(SC, dict(ONE, title=text, url="", locator="平台及发布时间待核"))
        jobs.sync(self.page, self.db)
        original = self.page.read_bytes()
        self.assertNotIn(text.encode(), original)
        self.assertEqual(self.read()[0]["url"], "")
        for link in ["javascript:alert(1)", "https://example.org/?token=bad"]:
            scan["items"][0]["review"] = dict(entry=link)
            with self.assertRaises(ValueError):
                jobs.sync(self.page, self.db, scan)
        self.db = self.db.with_name("empty.db")
        self.add(SC)
        with self.assertRaises(ValueError):
            jobs.sync(self.page, self.db)
        self.assertEqual(self.page.read_bytes(), original)

    def test_concurrent_scans_preserve_both_sets_of_review_fields(self):
        scans = [
            self.add(SOE, dict(ONE, review={"entry":"https://example.org/apply/1"})),
            self.add(FIT, dict(ONE, key="甲/2027/成都/J2",
                               review={"entry":"https://example.org/apply/2"})),
        ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(jobs.sync, self.page, self.db, scan) for scan in scans]
            for future in futures:
                future.result(timeout=15)
        self.assertEqual([r["extra"]["entry"] for r in self.read()],
                         ["https://example.org/apply/1", "https://example.org/apply/2"])
