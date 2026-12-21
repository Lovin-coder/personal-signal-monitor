"""Local-only bindings must be optional for offline work and safe to render."""
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from psm import knowledge, signals, winter_review as winter
from psm.review_config import load_bindings


class LocalBindingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "settings.json"

    def test_project_precedence_and_invalid_binding(self):
        with patch.object(knowledge, "CONFIG", self.config):
            self.assertEqual(knowledge.read_config()["projectId"], "offline-example")
            self.config.write_text('{"projectId":"selected"}', encoding="utf8")
            self.assertEqual(knowledge.read_config()["projectId"], "selected")
            self.config.write_text("{", encoding="utf8")
            with self.assertRaises(ValueError):
                knowledge.read_config()

    def test_review_example_and_local_roots(self):
        root = self.config.parent
        config = root / "config"
        config.mkdir()
        settings = dict(winter_batch="synthetic", phd_version="sample",
                        materials_dir="runtime/materials", resumes_dir="runtime/resumes")
        (config / "review.example.json").write_text(json.dumps(settings), encoding="utf8")
        self.assertEqual(load_bindings(root)["materials_dir"], (root/"runtime/materials").resolve())
        local = config / "local.review.json"
        other = root / "examples with spaces"
        settings.update(winter_batch="local-only", resumes_dir=str(other))
        local.write_text(json.dumps(settings), encoding="utf8")
        self.assertEqual(load_bindings(root)["winter_batch"], "local-only")
        self.assertEqual(load_bindings(root)["resumes_dir"], other.resolve())
        for bad in ("", ".", root.anchor):
            local.write_text(json.dumps(dict(settings, materials_dir=bad)), encoding="utf8")
            with self.assertRaises(ValueError):
                load_bindings(root)

    def test_review_requires_explicit_settings(self):
        with patch.object(winter, "CONFIG", self.config), \
             patch.object(winter, "sync") as sync, redirect_stderr(io.StringIO()):
            self.assertEqual(winter.main(["--check"]), 1)
            sync.assert_not_called()

    def test_review_profile_is_data_and_refresh_is_idempotent(self):
        data = json.loads((winter.ROOT / "config/winter.example.json").read_text(encoding="utf8"))
        data["profile"]["greeting"] = "</script><script>notCode()</script>"
        data["resources"] = {"PSMWIN1": {"href": "../docs/example.html", "label": "示例报告"}}
        self.config.write_text(json.dumps(data), encoding="utf8")
        page, profile = winter.review_settings(self.config)
        self.assertEqual(page, winter.ROOT / "runtime/review.html")
        shell = (winter.START + "[]</script>" + winter.END + "winterInit();filter()").encode()
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(signals.SCHEMA)
            html, _ = winter.render(shell, db, profile=profile)
            second, _ = winter.render(html, db, profile=profile)
        self.assertEqual(html, second)
        self.assertNotIn(data["profile"]["greeting"].encode(), html)
        block = html.decode().split('id="winter-profile">')[1].split("</script>")[0]
        self.assertEqual(json.loads(block), profile)
        self.assertEqual(profile["resources"], data["resources"])

    def test_review_resource_requires_local_html(self):
        data = json.loads((winter.ROOT / "config/winter.example.json").read_text(encoding="utf8"))
        for href in ("https://example.org/a.html", "javascript:x.html", "//share/a.html",
                     "%2f%2fexample.org/a.html", "../demo.pdf"):
            data["resources"] = {"PSMWIN1": {"href": href, "label": "Example"}}
            self.config.write_text(json.dumps(data), encoding="utf8")
            with self.subTest(href=href), self.assertRaises(ValueError):
                winter.review_settings(self.config)
