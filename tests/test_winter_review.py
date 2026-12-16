"""Synthetic ledger and review shell only. Do not use personal application data."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from psm import winter_review as w
from psm import signals

NOW = "2026-12-15T10:00:00+08:00"
ROLE = dict(kind="internship", key="示例/2027寒假/重庆/后端", title="后端实习",
            url="https://www.shixiseng.com/intern/inn_demo", summary="每周四天")


class WinterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.page = Path(tmp.name)/"review.html"
        self.db = Path(tmp.name)/"test.db"
        self.con = sqlite3.connect(self.db)
        self.addCleanup(self.con.close)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(signals.SCHEMA)
        self.page.write_text("before"+w.START+"[]</script>"+w.END+"winterInit();filter()after",
                             encoding="utf8")

    def observe(self, *items):
        scan = dict(task=w.TASK, status="ok", items=list(items))
        with self.con:
            signals.ingest(self.con, scan, NOW)
        return scan

    def content(self):
        text = self.page.read_text(encoding="utf8")
        self.assertTrue(text.startswith("before") and text.endswith("after"))
        return w.json.loads(text.split(w.START)[1].split("</script>")[0])

    def test_platform_repeat_upgrade_and_receipt(self):
        self.observe(ROLE, ROLE)
        self.assertTrue(w.sync(self.page, self.db, check=True)["changed"])
        self.assertEqual(self.content(), [])
        self.assertEqual(w.sync(self.page, self.db)["added"], ["PSMWIN1"])
        first, = self.content()
        self.assertEqual(first["label"], "平台投递")
        self.assertEqual(first["entry"], ROLE["url"])
        with self.con:
            signals.delivery(self.con, "claim", 1, None, NOW)
            signals.delivery(self.con, "ack", 1, "private-receipt", NOW)
        before = self.page.stat().st_mtime_ns
        self.assertFalse(w.sync(self.page, self.db)["changed"])
        self.assertEqual(before, self.page.stat().st_mtime_ns)
        self.assertNotIn("private-receipt", self.page.read_text(encoding="utf8"))
        newer = self.observe(dict(ROLE, source="official", url="https://example.org/job/42",
                                  review={"channel":"official", "method":"官网直投"}))
        self.assertEqual(w.sync(self.page,self.db,newer)["updated"], ["PSMWIN2"])
        updated, = self.content()
        self.assertEqual(updated["idx"], first["idx"])
        self.assertEqual(updated["codes"], ["PSMWIN1","PSMWIN2"])
        self.assertEqual(updated["label"], "官网投递")
        self.assertFalse(w.sync(self.page, self.db)["changed"])
        self.assertEqual(len(signals.records(self.con, "pending", NOW)), 1)

    def test_closure_and_reopen_keep_original_decision_id_and_prior_receipt(self):
        self.observe(ROLE)
        with self.con:
            signals.delivery(self.con,"claim",1,None,NOW)
            signals.delivery(self.con,"ack",1,"prior-receipt",NOW)
        for change,closed in [("recruitment_closed",True),("recruitment_reopened",False)]:
            self.observe(dict(ROLE,change=change))
            w.sync(self.page,self.db)
            row,=self.content()
            self.assertEqual(row["closed"],closed)
            self.assertEqual(row["idx"],"PSMWIN1")
            self.assertEqual(self.con.execute("SELECT receipt FROM alerts WHERE id=1").fetchone()[0],
                             "prior-receipt")
            self.assertFalse(w.sync(self.page,self.db)["changed"])

    def test_unsafe_markup_locator_and_different_cities(self):
        text = "</script><script>alert(1)</script>"
        other = dict(ROLE, key="示例/2027寒假/成都/后端", title=text,
                     url="https://example.org/post", review={"channel":"dm","method":text})
        hint = dict(ROLE, key="示例/2027寒假/昆明/后端", locator="示例公告，2026-12-15")
        del hint["url"]
        scan = self.observe(ROLE, other, hint, dict(ROLE, key="过期", deadline="2025-12-10"))
        w.sync(self.page,self.db,scan)
        data = self.content()
        self.assertEqual(len(data),3)
        self.assertEqual(data[1]["label"],"私信咨询")
        self.assertEqual(data[1]["extra"]["method"],text)
        self.assertNotIn(text,self.page.read_text(encoding="utf8"))
        self.assertEqual(data[2]["entry"],"")
        self.assertEqual(data[2]["label"],"入口待核")

    def test_fail_closed(self):
        scan = self.observe(dict(ROLE, review={"entry":"javascript:alert(1)"}))
        before = self.page.read_bytes()
        with self.assertRaises(ValueError):
            w.sync(self.page,self.db,scan)
        self.assertEqual(self.page.read_bytes(),before)
        w.sync(self.page,self.db)
        good = self.page.read_bytes()
        with self.con:
            self.con.execute("DELETE FROM current")
        with self.assertRaises(ValueError):
            w.sync(self.page,self.db)
        self.assertEqual(self.page.read_bytes(),good)
        with self.assertRaises(ValueError):
            w.render(b"other page",self.con)

    def test_platform_source_with_official_entry(self):
        scan = self.observe(dict(ROLE,review={"channel":"official","entry":"https://example.org/jobs"}))
        w.sync(self.page,self.db,scan)
        row, = self.content()
        self.assertEqual(row["label"],"官网投递")
        self.assertEqual(row["source"],ROLE["url"])
        self.assertEqual(row["entry"],"https://example.org/jobs")
        with self.assertRaises(ValueError):
            w.metadata({"entry":"https://example.org/abc?xsec_token=test"})
        with self.assertRaises(ValueError):
            w.metadata({"method":"test@example.org"})


if __name__ == "__main__":
    unittest.main()
