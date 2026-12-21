"""Isolated decision histories for the three local review formats."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest

from psm.review_changes import PAGES, run


class ReviewChangesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for page in PAGES:
            self.write(page, [])

    def write(self, page, rows):
        filename, version, batch = PAGES[page]
        doc = (dict(version=version,kind=batch,choiceModel=2,review=rows)
               if page=="phd" else dict(format=version,batch=batch,reviews=rows))
        (self.root/filename).write_text(json.dumps(doc),encoding="utf8")

    def close(self, ticket, status="done"):
        return run(self.root,"finish",tickets=[ticket],status=status,result="核对样本")[0]["status"]

    def test_independent_pages_and_partial_processing(self):
        row = dict(id="JOB1",state="拟投",txt="样例",materials="准备投递材料")
        self.write("jobs",[row])
        self.write("winter",[dict(row,id="PSMWIN1")])
        self.write("phd",[dict(id="D001",stage="保留",note="",contentReview="需要修改",body="改稿")])
        batch = run(self.root,"claim")
        self.assertEqual([len(b["pending"]) for b in batch.values()],[1,1,1])
        self.assertNotIn("改稿",str(batch))
        self.close(batch["jobs"]["pending"][0]["ticket"])
        self.close(batch["winter"]["pending"][0]["ticket"],"waiting")
        self.close(batch["phd"]["pending"][0]["ticket"],"released")
        state = run(self.root,"pending")
        self.assertFalse(state["jobs"]["pending"])
        self.assertFalse(state["winter"]["pending"])
        self.assertIn("PSMWIN1",state["winter"]["waiting"])
        self.assertEqual(len(state["phd"]["pending"]),1)
        retry=run(self.root,"retry",page="winter",ids=["PSMWIN1"])
        self.assertEqual(retry["winter"]["pending"][0]["kind"],"retry")
        self.write("jobs",[dict(row,txt="")])
        self.assertEqual(run(self.root,"pending")["jobs"]["pending"][0]["changed"],["txt"])

    def test_claim_race_and_edit_during_work(self):
        row = dict(id="JOB2",state="拟投",txt="",materials="准备投递材料")
        self.write("jobs",[row])
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:run(self.root,"claim")["jobs"]["pending"],range(2)))
        self.assertEqual(sum(map(len,results)),1)
        ticket=next(x[0]["ticket"] for x in results if x)
        self.write("jobs",[dict(row,state="不投",materials="")])
        self.assertEqual(self.close(ticket),"superseded")
        replacement=run(self.root,"claim")["jobs"]["pending"][0]
        self.close(replacement["ticket"])
        self.assertFalse(run(self.root,"pending")["jobs"]["pending"])
        self.write("jobs",[dict(row,state="待审核",materials="")])
        self.assertEqual(run(self.root,"pending")["jobs"]["pending"][0]["changed"],["state"])

    def test_invalid_input_and_omissions(self):
        row=dict(id="JOB3",state="拟投",txt="备注")
        self.write("jobs",[row])
        self.close(run(self.root,"claim")["jobs"]["pending"][0]["ticket"])
        self.write("jobs",[row,row])
        self.assertIn("error",run(self.root,"pending")["jobs"])
        self.write("jobs",[])
        self.assertEqual(run(self.root,"pending")["jobs"]["missing"],["JOB3"])
        self.write("jobs",[row])
        self.assertFalse(run(self.root,"claim")["jobs"]["pending"])

    def test_phd_revisions_and_return_to_previous_decision(self):
        row=dict(id="D002",stage="保留",contentReview="待审核",note="",star=False)
        for value in (False,True,False):
            self.write("phd",[dict(row,star=value)])
            item=run(self.root,"claim")["phd"]["pending"][0]
            self.close(item["ticket"])
        self.write("phd",[dict(row,revision="new",cv="updated")])
        self.assertFalse(run(self.root,"pending")["phd"]["pending"])
        self.write("phd",[dict(row,body="新稿",follow="2026-12-21")])
        self.assertCountEqual(run(self.root,"pending")["phd"]["pending"][0]["changed"],["body","follow"])
