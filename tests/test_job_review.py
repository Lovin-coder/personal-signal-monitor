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

    def test_regenerated_page_keeps_review_editor_viewport(self):
        self.add(SC, ONE)
        jobs.sync(self.page, self.db)
        self.add(SC, dict(ONE, source="official", change="延期", deadline="2030-02-01"))
        self.assertTrue(jobs.sync(self.page, self.db)["updated"])
        html = self.page.read_text(encoding="utf8")
        self.assertIn("function reviewEditorViewport(field)", html)
        self.assertIn("sameRecord?reviewEditorViewport(memo):null", html)
        self.assertIn("if(sameRecord)restoreReviewEditorViewport(memo,position)", html)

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

    def test_application_instructions_and_fallback_update_same_job(self):
        scan = self.add(SC, ONE)
        original_db = self.db.read_bytes()
        review = {"entry_kind": "instructions", "entry": "https://example.org/notice#apply",
                  "entry_source": "https://example.org/campaign",
                  "method": "打开公告的报名章节，按指定渠道提交"}
        scan["items"][0] = dict(ONE, review=review)
        jobs.sync(self.page, self.db, scan)
        first, = self.read()
        self.assertEqual(first["extra"], review)

        for invalid in (dict(review, entry_kind="other"), dict(review, method=""),
                        dict(review, entry=""), dict(review, entry_source="javascript:1")):
            scan["items"][0]["review"] = invalid
            with self.assertRaises(ValueError):
                jobs.sync(self.page, self.db, scan)

        scan["items"][0]["review"] = {"entry": "https://example.org/portal?job=7",
                                      "entry_kind": "direct"}
        self.assertEqual(jobs.sync(self.page, self.db, scan)["updated"], [first["idx"]])
        scan["items"][0]["review"] = {"verify": "入口待核，旧链接失效"}
        self.assertEqual(jobs.sync(self.page, self.db, scan)["updated"], [first["idx"]])
        latest, = self.read()
        self.assertEqual(latest["extra"], {"verify": "入口待核，旧链接失效"})
        self.assertEqual(latest["url"], ONE["url"])
        self.assertEqual(self.db.read_bytes(), original_db)

    def test_detail_only_scan_preserves_entry_and_does_not_cross_evidence_versions(self):
        review = {"entry": "https://example.org/apply", "priority": "P1"}
        scan = self.add(SC, dict(ONE, review=review))
        jobs.sync(self.page, self.db, scan)
        first, = self.read()
        original_db = self.db.read_bytes()
        details = {"degree": "硕士及以上", "headcount": "需求表1人，正式名额待核",
                   "graduation": "2027届双证时限待核", "job_code": "J1"}
        scan["items"] = [dict(ONE, details=details)]
        result = jobs.sync(self.page, self.db, scan)
        self.assertEqual(result["added"], [])
        self.assertEqual(result["updated"], [first["idx"]])
        latest, = self.read()
        self.assertEqual(latest["details"], details)
        self.assertEqual(latest["extra"], review)
        self.assertEqual(latest["fp"], first["fp"])
        self.assertFalse(jobs.sync(self.page, self.db, scan, check=True)["changed"])
        self.assertFalse(jobs.sync(self.page, self.db)["changed"])
        self.assertEqual(self.db.read_bytes(), original_db)
        scan["items"][0]["details"] = {"assessment": "材料筛选后面试"}
        jobs.sync(self.page, self.db, scan)
        enriched, = self.read()
        self.assertEqual(enriched["details"], dict(details, assessment="材料筛选后面试"))
        self.assertEqual(enriched["extra"], review)
        before = self.page.read_bytes()
        scan["items"][0]["details"] = dict(details, undocumented="bad")
        with self.assertRaises(ValueError):
            jobs.sync(self.page, self.db, scan)
        self.assertEqual(self.page.read_bytes(), before)
        self.add(SC, dict(ONE, source="official", change="资格变更"))
        jobs.sync(self.page, self.db)
        latest, = self.read()
        self.assertEqual(latest["idx"], first["idx"])
        self.assertNotIn("details", latest)
        self.assertEqual(latest["extra"], {})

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

    def test_official_reference_does_not_supply_an_application_entry(self):
        review = {"official_reference": "https://example.org/campus", "verify": "同岗入口待核"}
        scan = self.add(SC, dict(ONE, review=review))
        jobs.sync(self.page, self.db, scan)
        job, = self.read()
        self.assertEqual(job["extra"], review)
        self.assertNotIn("entry", job["extra"])
        self.assertEqual(job["url"], ONE["url"])
        scan["items"][0]["review"]["official_reference"] = "javascript:alert(1)"
        with self.assertRaises(ValueError):
            jobs.sync(self.page, self.db, scan)
