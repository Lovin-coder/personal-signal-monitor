"""Independent business expectations for both real JS entry points and generated job HTML."""
import json
from pathlib import Path
import subprocess
import sys
import unittest


class OfflineComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runner = Path(__file__).resolve().parents[1]/"examples"/"sc_replay.py"
        cls.result = json.loads(subprocess.check_output(
            [sys.executable,"-B","-I","-X","utf8",str(runner),"--json"], encoding="utf8", timeout=120))
        cls.cases = {c["name"]:c for c in cls.result["scoped"]["cases"]}

    def test_costs_and_receipt_progress(self):
        self.assertEqual(self.result["cutover"], [3,0,3,5])
        for mode in ("legacy","scoped"):
            report = self.result[mode]
            self.assertEqual(report["review"], "done")
            totals = report["totals"]
            self.assertEqual([totals[k] for k in ("outbound","reserved","claimed")], [52,52,52])
            self.assertEqual(totals["calls"], 58 if mode == "legacy" else 55)
            self.assertEqual([c["alerts"] for c in report["cases"]],
                             [1,0,0,0,0,1,1,1,1,0,0,1,0,0,1,0,1,2,0,1])
            n = 0
            for case in report["cases"]:
                n += case["alerts"]
                self.assertEqual(set(case["receipts"]), {f"mock-{i+1}" for i in range(n)})
                self.assertEqual(case["jobs"][0]["idx"], "JOB1")
                self.assertEqual(case["jobs"][0]["key"], "示例研究院/2030春季第一批/成都市/系统开发岗")
                self.assertNotIn("99人", json.dumps(case["jobs"], ensure_ascii=False))
                self.assertNotIn("2030-12-31", json.dumps(case["jobs"]))
        scoped = self.result["scoped"]
        reads = sum(c["stats"]["reads"] for c in scoped["cases"])
        self.assertEqual((reads, scoped["historical"]["reads"]), (139,8))
        self.assertEqual(scoped["totals"]["reads"], reads + scoped["historical"]["reads"])
        self.assertEqual(scoped["totals"]["verify"], 52)
        self.assertFalse({"calls","outbound","reserved","claimed"} & scoped["historical"].keys())
        self.assertEqual(self.cases["同轮重启"]["states"].count("recorded"), 3)
        self.assertFalse(self.cases["同轮重启"]["stats"].get("calls"))
        self.assertEqual(self.cases["跨轮缓存"]["states"], ["cache"]*3)
        self.assertEqual(self.cases["过期重观"]["states"], ["discovery","unchanged","unchanged"])
        self.assertIn("changed", self.cases["调序和转载"]["states"])

    def test_rolling_deadline_and_qualified_direct_action(self):
        for name in ("原公告","同轮重启","跨轮缓存","过期重观","调序和转载"):
            job, = self.cases[name]["jobs"]
            self.assertEqual(job["details"]["headcount"], "两人")
            self.assertNotIn("job_code", job["details"])
            self.assertIsNone(job["due"])
            self.assertEqual(job["details"]["application_period"], "额满即止")
            self.assertTrue(job["official"])
            self.assertEqual(job["extra"]["entry_kind"], "direct")
            self.assertEqual(job["extra"]["entry"], "https://apply.example.org/entry")
            self.assertEqual(job["extra"]["entry_source"], job["url"])
            self.assertEqual(job["details"]["evidence"].count("ev_"), 2)
            self.assertEqual(job["alert"], "PSMSC1")

    def test_single_field_revisions_and_priority_of_amendments(self):
        for field, name, before, after in (
            ("degree","学历收紧","调序和转载","硕士及以上"),
            ("major","专业收紧","学历收紧","计算机技术(085404)"),
            ("graduation","届别收紧","专业收紧","仅2030届"),
        ):
            new = self.cases[name]["jobs"][0]["details"]
            old = self.cases[before]["jobs"][0]["details"]
            self.assertEqual(new[field], after)
            self.assertEqual({k for k in new if new[k] != old[k]} - {"evidence"}, {field})
        amended = self.cases["更正名额和期限"]["jobs"][0]
        self.assertEqual(amended["details"]["headcount"], "一人")
        self.assertEqual(amended["due"], "2030-03-01T23:59:59+08:00")
        self.assertEqual(amended["extra"]["entry_kind"], "instructions")
        self.assertIn("现场提交", amended["extra"]["method"])
        self.assertEqual(amended["url"], amended["extra"]["entry"])
        self.assertEqual(self.cases["乱序旧稿"]["jobs"][0], amended)
        conflict = self.cases["截止冲突"]["jobs"][0]
        self.assertEqual(conflict["fp"], amended["fp"])
        self.assertEqual(conflict["due"], amended["due"])
        self.assertIn("冲突", conflict["extra"]["verify"])
        self.assertNotIn("entry", conflict["extra"])
        self.assertEqual(conflict["details"]["evidence"].count("ev_"), 2)
        latest = self.cases["更正为额满即止"]["jobs"][0]
        self.assertIsNone(latest["due"])
        for name in ("部分更正","仅搜索候选"):
            self.assertEqual(self.cases[name]["jobs"][0], latest)
            self.assertEqual(self.cases[name]["status"], "partial_success")

    def test_traceable_pending_and_distinct_table_rows(self):
        reports = [self.cases[n]["jobs"][-1] for n in ("转载线索","重复转载")]
        self.assertFalse(reports[0]["official"])
        self.assertEqual(reports[0]["idx"], reports[1]["idx"])
        missing = self.cases["附件缺页"]["jobs"][-1]
        self.assertIn("附件", missing["extra"]["verify"])
        self.assertNotIn("degree", missing["details"])
        for job in [*reports, missing, self.cases["平台对象不符"]["jobs"][-1]]:
            self.assertIn("入口待核", job["extra"]["verify"])
            self.assertFalse({"entry","entry_kind","entry_source"} & job["extra"].keys())
        for name in ("同名异岗","附件行调序"):
            rows = self.cases[name]["jobs"][-2:]
            self.assertEqual([(r["details"]["job_code"],r["loc"],r["details"]["headcount"]) for r in rows],
                             [("R1","成都市","两人"),("R2","绵阳市","三人")])
            self.assertTrue(all("https://sc.example.org/table" in r["details"]["evidence"] for r in rows))
        self.assertEqual(len({r["idx"] for r in self.cases["平台对象不符"]["jobs"]}), 6)
