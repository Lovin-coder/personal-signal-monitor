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

    def test_sync_script_resolves_from_nested_review_page(self):
        from unittest.mock import patch
        from urllib.parse import urljoin
        root = self.page.parent / "project"
        page = self.page.parent / "output/pdf/寒假 批次/review.html"
        page.parent.mkdir(parents=True)
        page.write_bytes(self.page.read_bytes())
        with patch.object(w, "ROOT", root):
            w.sync(page, self.db, profile={})
        src = page.read_text("utf8").split(' src="')[1].split('"')[0]
        self.assertEqual(urljoin(page.as_uri(), src),
                         (root / "runtime/review-sync-winter.js").as_uri())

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

    def test_local_topic_resume_uses_a_pdf_basename(self):
        config = self.page.with_suffix(".json")
        resource = {"href": "reports/details.html", "label": "课题分析",
                    "resume": {"topic": "智能体工作流", "filename": "智能体（个人项目版）.pdf"}}
        settings = {"page": str(self.page), "profile": dict.fromkeys(w.PROFILE_FIELDS, ""),
                    "resources": {"PSMWIN1": resource}}
        config.write_text(w.json.dumps(settings), encoding="utf8")
        self.assertEqual(w.review_settings(config)[1]["resources"]["PSMWIN1"], resource)
        resource["resume"]["filename"] = "../other.pdf"
        config.write_text(w.json.dumps(settings), encoding="utf8")
        with self.assertRaises(ValueError):
            w.review_settings(config)

    def test_inline_research_survives_regeneration(self):
        config = self.page.with_suffix(".json")
        note = {"title": "课题分析", "summary": "合成数据 <示例>",
                "sections": [["可复用", "回放"]], "links": [["公开章程", "https://example.org/rules"]],
                "chapters": [{"title": "验收", "sections": [["步骤", "测试 <文本>"]],
                              "links": [["公开示例", "https://example.org/test"]]}]}
        comparison = {"title": "课题对比", "summary": "按同一口径比较",
                      "rows": [["PSMWIN1", "示例岗", "回放", "实验", "期限"]],
                      "sections": []}
        settings = {"page": str(self.page), "profile": dict.fromkeys(w.PROFILE_FIELDS, ""),
                    "researchNotes": {"PSMWIN1": note}, "researchComparison": comparison}
        config.write_text(w.json.dumps(settings), encoding="utf8")
        _, profile = w.review_settings(config)
        self.observe(ROLE)
        w.sync(self.page, self.db, profile=profile)
        html = self.page.read_text(encoding="utf8")
        start = html.split('<script type="application/json" id="winter-profile">', 1)[1]
        rendered = w.json.loads(start.split("</script>", 1)[0])
        self.assertEqual(rendered["researchNotes"]["PSMWIN1"], note)
        self.assertEqual(rendered["researchComparison"], comparison)
        self.assertNotIn("合成数据 <示例>", html)
        self.assertNotIn("测试 <文本>", html)
        self.assertFalse(w.sync(self.page, self.db, check=True, profile=profile)["changed"])
        note["chapters"][0]["links"] = [["无效来源", "javascript:alert(1)"]]
        config.write_text(w.json.dumps(settings), encoding="utf8")
        with self.assertRaises(ValueError):
            w.review_settings(config)
        del note["chapters"]
        note["links"] = [["危险入口", "javascript:alert(1)"]]
        config.write_text(w.json.dumps(settings), encoding="utf8")
        with self.assertRaises(ValueError):
            w.review_settings(config)


if __name__ == "__main__":
    unittest.main()
