"""CLI regression tests. Synthetic observations and disposable SQLite only."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from psm import signals

BANK = "bank_and_cmb_internship"
JOBS = "state_owned_recruitment"
BASE = {"key":"demo/2027/tech/medical","kind":"progress","title":"同岗有人收到体检",
        "url":"https://example.org/note/1","source":"report"}

class LedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name)/"nested"/"signals.db"
        self.scan = Path(temp.name)/"观察.json"
        self.at = "2026-12-15T09:00:00+08:00"

    def cli(self,*args,error=False):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = signals.main(["--db",str(self.db),"--at",self.at,*map(str,args)])
        self.assertEqual(code, int(error), buf.getvalue())
        return json.loads(buf.getvalue())

    def add(self,*items,task=BANK,status="ok",error=False):
        self.scan.write_text(json.dumps(dict(task=task,status=status,items=items),
                                        ensure_ascii=False), encoding="utf-8-sig")
        return self.cli("ingest",self.scan,error=error)

    def test_cross_task_and_repeated_scan(self):
        job = dict(BASE,kind="job",key="org/2027/成都/J701/1")
        self.assertEqual(self.add(job,task=JOBS)["alerts"],1)
        other = "high_match_job_scan"
        self.assertEqual(self.add(dict(job,url=job["url"]+"?utm_source=abc"),
                                  task=other)["result"],"no_update")
        self.add(dict(job,url="https://example.org/2",title="另一入口"),task=other)
        first, = self.cli("pending")
        self.assertEqual(first["tasks"],sorted([JOBS,other]))
        self.assertEqual(len(self.cli("history")),2)
        self.add(dict(job,key="org/2027/重庆/J701/1"),task=JOBS)
        self.assertEqual(len(self.cli("pending")),2)

    def test_comments_and_authority(self):
        self.add(BASE)
        old, = self.cli("pending")
        self.assertEqual(old["confidence"],"待核实")
        self.assertIn("不代表本人",old["scope"])
        comment = dict(BASE,comment_id="c1",summary="同岗出现补录")
        self.assertEqual(self.add(comment,comment)["new_items"],1)
        self.assertEqual(self.cli("pending")[0]["reason"],"新增评论")
        self.add(dict(comment,summary="作者更正为第二批"))
        self.assertEqual(self.cli("pending")[0]["reason"],"评论修订")
        self.add(dict(BASE,source="official",url="https://example.org/news"))
        self.add(dict(BASE,comment_id="c2",summary="未经证实的推测"))
        latest, = self.cli("pending")
        self.assertEqual(latest["reason"],"官方升级")
        self.assertEqual(latest["confidence"],"官方")
        self.cli("claim",old["alert_id"],error=True)
        self.assertEqual(len(self.cli("history")),5)

    def test_deadline_direct_and_inherited(self):
        closed = dict(BASE,deadline="2026-12-14")
        self.add(closed)
        self.assertEqual(self.cli("pending"),[])
        self.add(dict(BASE,comment_id="c1"))
        self.assertTrue(self.cli("list")[0]["expired"])
        self.add(dict(BASE,deadline="2026-12-15T04:00:00Z"))
        self.add(dict(BASE,source="official"))
        change, = self.cli("pending")
        self.assertEqual(change["deadline"],"2026-12-15T12:00:00+08:00")
        self.at = "2026-12-15T12:00"
        self.assertEqual(self.cli("pending"),[])
        self.cli("claim",change["alert_id"],error=True)

    def test_sale_does_not_trigger_inventory_and_priority(self):
        card = dict(BASE,key="plus/2027/01",kind="sale",title="权益卡开售")
        self.add(card,task="hainan666")
        self.assertEqual(self.cli("pending"),[])
        self.add(dict(card,kind="redemption",title="兑换窗口"),task="hainan666")
        self.add(dict(BASE,key="org/1",kind="job",deadline="2026-12-15"),
                 task="sichuan_talent_introduction")
        self.assertEqual([r["kind"] for r in self.cli("pending")], ["job","redemption"])
        self.assertIn("余票需",self.cli("pending")[1]["scope"])

    def test_source_failures(self):
        self.assertEqual(self.add(status="failed")["result"],"failed")
        self.assertEqual(self.add(BASE,status="partial")["result"],"partial_success")
        self.assertEqual(self.add()["result"],"no_update")
        self.assertEqual(len(self.cli("runs")),3)
        self.assertEqual(len(self.cli("pending")),1)

    def test_missing_receipt_across_reopen(self):
        self.add(BASE)
        n = self.cli("pending")[0]["alert_id"]
        self.cli("ack",n,"--receipt","demo-1",error=True)
        self.cli("claim",n)
        self.cli("claim",n,error=True)
        self.assertEqual(self.cli("pending"),[])
        self.assertEqual(self.cli("deliveries")[0]["state"],"claimed")
        self.cli("uncertain",n)
        self.add(BASE)
        self.assertEqual(self.cli("pending"),[])
        self.cli("ack",n,"--receipt","",error=True)
        self.cli("ack",n,"--receipt","demo-1")
        self.cli("ack",n,"--receipt","demo-1")
        self.cli("ack",n,"--receipt","demo-2",error=True)
        self.assertEqual(self.cli("deliveries")[0]["state"],"acknowledged")
        self.add(dict(BASE,source="official"))
        self.assertEqual(len(self.cli("pending")),1)

    def test_directed_lead_first(self):
        lead=dict(BASE,kind="phd",key="2027/lab/a",title="博士春季补充信息",
                  url="",locator="示例平台 原帖《补充通知》 12月15日")
        self.add(lead,task="phd_admissions")
        self.add(dict(BASE,kind="internship"),task="winter_internship")
        alert,=self.cli("pending","--task","phd_admissions")
        self.assertEqual(alert["confidence"],"待核实")
        self.assertIn("示例平台",alert["url"])
        self.assertEqual(len(self.cli("pending","--task","winter_internship")),1)
        self.add(dict(lead,source="official"),task="phd_admissions",error=True)
        self.add(dict(lead,url="https://example.org/post",source="official"),task="phd_admissions")
        self.assertEqual(self.cli("pending","--task","phd_admissions")[0]["reason"],"官方升级")

    def test_invalid_inputs_rollback(self):
        for bad in ("", "file:///tmp/source","http://localhost/test",
                    "https://example.org/page?xsec_token=FAKE"):
            self.add(BASE,dict(BASE,url=bad),error=True)
        self.add(BASE,task="personal_assessment",error=True)
        self.assertEqual(self.cli("runs"),[])
        self.assertEqual(self.cli("history"),[])

if __name__=="__main__":
    unittest.main()
