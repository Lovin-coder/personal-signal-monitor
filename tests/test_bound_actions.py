"""Synthetic public operations. No host state, network or real browser."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json, sqlite3, base64, io, sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import research
from psm import research_policy as policy, retrieval

URL="https://example.org/notice.pdf"
TASK="high_match_job_scan"
SCOPE=dict(run="cycle",subject="notice")

class BoundActions(TestCase):
    def setUp(self):
        d=TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db=Path(d.name)/"fake.db"
        p=patch("socket.socket.connect",side_effect=AssertionError("offline"))
        p.start()
        self.addCleanup(p.stop)

    def begin(self,tool,params,scope=SCOPE,provider="web",task=TASK,**extras):
        return retrieval.dispatch(dict(op="begin",task=task,provider=provider,tool=tool,
                                  params=params,research_scope=scope,**extras),self.db)

    def local(self,op,cid,**kw):
        return research.handle(dict(op=op,task=TASK,scope=SCOPE,id=cid,**kw),self.db)

    def test_policy(self):
        for task in policy.SEARCH_TASKS:
            for tool in ("find","click","screenshot"):
                self.assertTrue(policy.periodic_source(task,"web",tool))
        for task in ("public_search_manual","phd_admissions","hainan666"):
            self.assertFalse(policy.allowed(task,"web","screenshot"))
        for t in (TASK,"state_owned_recruitment","sichuan_talent_introduction"):
            self.assertEqual(self.begin("user_profile",{},provider="xhs",task=t)["status"],"skipped")
        with self.assertRaises(ValueError):
            self.begin("user_profile",dict(user_id="a"*24,tab="note"),provider="xhs",task="winter_internship")
        with self.assertRaises(ValueError):
            self.begin("screenshot",dict(url=URL,page=0,parent="f"*32),scope=None)

    def test_pages_guard(self):
        def doc(n):
            return self.begin("firecrawl_scrape",dict(url=f"https://example.org/{n}.pdf",document=True,pages=1),
                              provider="firecrawl",scope=dict(SCOPE,subject="job"+str(n)))
        for n in range(2):
            ticket=doc(n)
            self.assertEqual(ticket["status"],"running")
            retrieval.dispatch(dict(op="end",id=ticket["id"],status="success",payload={"items":[]}),self.db)
        self.assertEqual(doc(2).get("reason"),"period_page_limit")
        with self.assertRaises(ValueError):
            self.begin("firecrawl_scrape",dict(url=URL,document=True,pages=8),provider="firecrawl")

    def test_image_integrity_and_scope(self):
        from PIL import Image
        import research
        buf=io.BytesIO()
        Image.new("RGB",(29,41),"white").save(buf,"PNG")
        def capture(cid,data):
            self.local("_public_part",cid,part=0,total=1,chunk=json.dumps(data))
            retrieval.dispatch(dict(op="end",id=cid,status="success",payload=dict(items=data["items"])),self.db)
        parent=self.begin("open",dict(open=[dict(ref_id=URL)]))["id"]
        capture(parent,dict(items=[dict(url=URL,title="PDF",summary="Page 1")]))
        params=dict(url=URL,parent=parent,page=0,public=True)
        cid=self.begin("screenshot",params)["id"]
        capture(cid,dict(items=[dict(url=URL)],action=params,pixels=base64.b64encode(buf.getvalue()).decode()))
        panel=self.local("page",cid)
        key=panel["documents"][0]["key"]
        self.assertEqual(panel["parent"]["id"],parent)
        with self.assertRaises(ValueError):self.local("excerpt",cid,key=key)
        with self.assertRaises(ValueError):
            research.handle(dict(op="image",task=TASK,scope=dict(SCOPE,run="later"),id=cid,key=key),self.db)
        self.assertEqual(self.local("image",cid,key=key)["coverage"]["height"],41)
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("UPDATE ev_page_images SET png=?",(b"damaged",))
        with self.assertRaises(ValueError):self.local("image",cid,key=key)

    def test_foreign_request(self):
        parent=self.begin("open",dict(open=[dict(ref_id=URL)]))["id"]
        self.local("_public_part",parent,part=0,total=1,chunk=json.dumps(dict(items=[
            dict(title="Notice",url=URL,summary="Text",links=[dict(id=2,url="https://example.org/apply")])])))
        retrieval.dispatch(dict(op="end",id=parent,status="success",payload={"items":[]}),self.db)
        for changes in [dict(run="another"),dict(subject="another")]:
            with self.assertRaises(ValueError):self.begin("find",dict(url=URL,pattern="text",parent=parent),dict(SCOPE,**changes))
        for params in [dict(url=URL,page=-1,public=True),dict(url=URL,page=1,public=False),dict(url=URL+"x",page=1,public=True)]:
            with self.assertRaises(ValueError):self.begin("screenshot",dict(params,parent=parent))
        with self.assertRaises(ValueError):
            self.begin("click",dict(parent=parent,url=URL,link=1,target="https://example.org/apply"))
        self.assertEqual(self.begin("click",dict(parent=parent,url=URL,link=2,target="https://zhihu.com/"))["status"],"skipped")
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM calls").fetchone()[0],1)
