"""All inputs are synthetic and all writes go to a temporary directory."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from psm import outreach


class OutreachTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name).resolve()
        self.run_cli("demo")
        self.rows = self.read("targets.json")

    def run_cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return outreach.main([*map(str, args), "--out", str(self.out)])

    def read(self, name):
        return json.loads((self.out / name).read_text(encoding="utf-8"))

    def build(self):
        path = self.out / "targets.json"
        path.write_text(json.dumps(self.rows), encoding="utf-8")
        self.run_cli("build", path)

    def test_contact_verification_and_portal(self):
        html = (self.out / outreach.PAGE).read_text(encoding="utf-8")
        for text in ("实习", "申博", "秋招", "待核验", "多个岗位", "仅网申", "私信联系"):
            self.assertIn(text, html)
        for row in self.rows:
            self.run_cli("review", row["id"], "select")
        self.run_cli("export")
        self.assertEqual(self.read("draft-params.json"), {"intern-1": {
            "to": "jobs@example.org", "subject": self.rows[0]["subject"], "body": self.rows[0]["body"],
            "attachments": [str(self.out / "sample.pdf")], "save_to_mailbox": False}})
        self.rows[0]["verified"] = False
        self.build()
        self.assertEqual(self.read("draft-params.json"), {})
        self.run_cli("export")
        self.assertEqual(self.read("draft-params.json"), {})

    def test_only_changed_item_resets_and_notes_survive(self):
        self.run_cli("review", "intern-1", "select", "--note", "留存")
        self.run_cli("review", "phd-1", "hold")
        self.rows[0]["source"] = "https://example.org/new-source"
        self.rows.reverse()
        self.build()
        self.assertEqual(self.read("state.json")["reviews"]["intern-1"]["status"], "select")
        self.rows[-1]["body"] += "已修改"
        self.build()
        state = self.read("state.json")["reviews"]
        self.assertEqual(state["intern-1"]["note"], "留存")
        self.assertEqual(state["intern-1"]["status"], "pending")
        self.assertTrue(state["intern-1"]["changed"])
        self.assertEqual(state["phd-1"]["status"], "hold")

    def test_verification_needs_a_fresh_review(self):
        self.run_cli("review", "phd-1", "select")
        advisor = next(r for r in self.rows if r["id"]=="phd-1")
        advisor["verified"]=True
        self.build()
        self.assertEqual(self.read("state.json")["reviews"]["phd-1"]["status"], "pending")
        self.run_cli("export")
        self.assertEqual(self.read("draft-params.json"), {})

    def test_attachment_bytes_changed_before_export(self):
        self.run_cli("review", "intern-1", "select")
        self.run_cli("export")
        self.assertIn("intern-1", self.read("draft-params.json"))
        with (self.out / "sample.pdf").open("ab") as stream:
            stream.write(b"\n% synthetic update")
        with self.assertRaises(SystemExit):
            self.run_cli("review", "intern-1", "select")
        self.run_cli("export")
        self.assertEqual(self.read("draft-params.json"), {})
        self.assertEqual(self.read("state.json")["reviews"]["intern-1"]["status"], "pending")

    def test_refresh_keeps_only_unchanged_exports(self):
        self.rows[1]["verified"] = True
        self.build()
        for key in ("intern-1", "intern-2"):
            self.run_cli("review", key, "select")
        self.run_cli("export")
        previous = self.read("draft-params.json")
        self.assertEqual(set(previous), {"intern-1", "intern-2"})
        self.rows[1]["to"] = "second@example.org"
        self.build()
        self.assertEqual(self.read("draft-params.json"), {"intern-1": previous["intern-1"]})

    def test_import_only_current_review_and_escape(self):
        card = self.read("state.json")["reviews"]["intern-1"]
        path = self.out / "reviews.json"
        path.write_text(json.dumps([dict(id="intern-1", status="select", note='<b>"test"</b>',
                                         base=outreach._digest(card))]), encoding="utf-8")
        self.run_cli("import-reviews", path)
        self.assertEqual(self.read("state.json")["reviews"]["intern-1"]["status"], "select")
        self.assertIn("&lt;b&gt;&quot;test&quot;", (self.out / outreach.PAGE).read_text(encoding="utf-8"))
        with self.assertRaises(SystemExit):
            self.run_cli("import-reviews", path)

    def test_no_partial_publish_on_invalid_batch(self):
        before = (self.out / outreach.PAGE).read_bytes()
        self.rows[0]["subject"] = "changed"
        self.rows[-1]["id"] = self.rows[0]["id"]
        with self.assertRaises(SystemExit):
            self.build()
        self.assertEqual(before, (self.out / outreach.PAGE).read_bytes())
        self.rows.pop()
        self.rows[0]["source"] = "javascript:alert(1)"
        with self.assertRaises(SystemExit):
            self.build()
        self.assertEqual(before, (self.out / outreach.PAGE).read_bytes())


if __name__ == "__main__":
    unittest.main()
