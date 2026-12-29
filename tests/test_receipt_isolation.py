"""Failure classifications. Real dispatch + disposable stores, no sockets or host calls."""
from contextlib import closing
from datetime import datetime,timedelta
from pathlib import Path
import json,sqlite3,sys,tempfile,unittest
from unittest.mock import patch,MagicMock
from psm import retrieval as gateway,research_lane, research_scope
from psm.evidence_store import EvidenceStore
from psm.periodic_capture import stage

TASK="high_match_job_scan"
OTHER="bank_and_cmb_internship"
SCOPE={"run":"cycle1","subject":"one"}
GOOD=dict(title="Notice",url="https://example.org/a",summary="Public")
BAD=dict(title="NEVER_CACHE",url="https://example.org/b/123456789012345678",summary="rejected")
class Capture(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"temp.db"
        self.now=datetime.now(gateway.CST)
        guard=patch("socket.socket.connect",side_effect=AssertionError("no network"))
        guard.start();self.addCleanup(guard.stop)

    def sql(self,sql):
        with closing(sqlite3.connect(self.db)) as c:return c.execute(sql).fetchall()

    def issue(self,task=TASK,label="A",scope=SCOPE):
        return gateway.dispatch(dict(op="begin",task=task,provider="web",tool="search",
            research_scope=scope,params={"search_query":[{"q":label}]}),self.db,self.now)

    def settle(self,ticket,status="unknown",**extra):
        return gateway.dispatch(dict(op="end",id=ticket["id"],status=status,**extra),self.db,self.now)

    def part(self,ticket,items,**extra):
        q=dict(id=ticket["id"],part=0,total=1,chunk=json.dumps(dict(items=items)))
        q.update(extra)
        return stage(self.db,TASK,research_scope.resolve(TASK,SCOPE),q)

    def write_fault(self,ticket):
        with patch.object(EvidenceStore,"put",side_effect=OSError("disk")),self.assertRaises(OSError):
            self.part(ticket,[GOOD])

    def test_write_failure_isolated_from_service_and_no_replay(self):
        for i in range(2):
            t=self.issue(label=str(i));self.write_fault(t)
            self.assertEqual(self.settle(t,capture_scope=SCOPE,capture_failure="archive_error")["status"],"unknown")
            self.assertEqual(self.issue(label=str(i),scope=dict(run="next",subject="different"))["reason"],"unresolved_request")
            self.assertEqual(self.issue(label=str(i),scope=None)["reason"],"unresolved_request")
        self.assertEqual(self.sql("SELECT * FROM circuits"),[])
        self.assertEqual(self.sql("SELECT * FROM outages"),[])
        self.assertEqual(self.issue(OTHER,"fresh")["status"],"running")

    def test_scope_label_alone_is_not_a_witness(self):
        t=self.issue()
        self.settle(t,capture_scope=SCOPE,capture_failure="archive_error",_write_witness=True)
        self.assertEqual(self.issue(OTHER,"other")["status"],"blocked")
        self.assertEqual(self.sql("SELECT reason FROM circuits"),[("unknown",)])

    def test_foreign_scope_and_real_timeout_remain_protected(self):
        t=self.issue();self.write_fault(t)
        self.settle(t,capture_scope=dict(SCOPE,subject="two"),capture_failure="archive_error")
        self.assertEqual(self.sql("SELECT reason FROM circuits"),[("unknown",)])
        self.now+=timedelta(minutes=2)
        t=self.issue(label="second");self.write_fault(t)
        self.settle(t,"timeout",capture_scope=SCOPE,capture_failure="archive_error")
        self.assertEqual(self.sql("SELECT reason FROM circuits"),[("timeout",)])
        self.assertTrue(self.sql("SELECT * FROM outages"))

    def test_local_write_preserves_concurrent_true_hold(self):
        live=self.issue();real=self.issue(OTHER,"independent")
        self.settle(real,"restricted")
        before=self.sql("SELECT * FROM circuits")
        self.write_fault(live)
        self.settle(live,capture_scope=SCOPE,capture_failure="archive_error")
        self.assertTrue(before)
        self.assertEqual(self.sql("SELECT * FROM circuits"),before)

    def test_fragment_loss_and_rejected_source_positions(self):
        t=self.issue()
        self.assertEqual(self.part(t,[BAD,GOOD]),dict(stored=1,excluded_indices=[0]))
        self.assertEqual(self.sql("SELECT locator FROM ev_calls"),[("items[1]",)])
        self.assertNotIn("NEVER_CACHE",self.sql("SELECT document FROM ev_versions")[0][0])
        self.settle(t,"partial",payload=dict(items=[BAD,GOOD]))
        next_t=self.issue(label="other")
        with self.assertRaises(ValueError):self.part(next_t,[GOOD],part=1,total=2)
        self.settle(next_t,capture_scope=SCOPE,capture_failure="archive_error")
        self.assertEqual(self.sql("SELECT reason FROM circuits"),[("unknown",)])

    def test_baidu_and_tavily_post_response_faults_keep_reservation(self):
        for op in ("find","tavily"):
            with patch.object(research_lane,"archive",side_effect=ValueError("mock disk")),self.assertRaises(RuntimeError):
                research_lane.public(self.db,TASK,op,"public term",lambda *_:dict(items=[GOOD]),scope=SCOPE)
            self.assertEqual(research_lane.public(self.db,TASK,op,"public term",lambda *_:self.fail(),scope=SCOPE)["reason"],
                             "unresolved_request")
        self.assertEqual(self.sql("SELECT sum(claimed),sum(units) FROM search_reservations"),[(2,2)])
        self.assertEqual(self.sql("SELECT status FROM calls"),[("unknown",),("unknown",)])
        self.assertEqual(self.sql("SELECT * FROM circuits"),[])

    def test_real_fetch_unknown_not_locally_exempted(self):
        def fetch(*a):raise TimeoutError()
        with self.assertRaises(RuntimeError):research_lane.public(self.db,TASK,"find","example",fetch,scope=SCOPE)
        self.assertEqual(self.sql("SELECT reason FROM circuits"),[("unknown",)])

    def test_baidu_tavily_filter_before_url_cleanup(self):
        mocks={k:MagicMock() for k in ("mcp","mcp.server","mcp.server.stdio","mcp.server.lowlevel",
                                      "httpx","search_api","search_credentials")}
        with patch.dict(sys.modules,mocks),patch.object(sys,"path",list(sys.path)):
            import search_mcp
            for p,tool in (("baidu","baidu_web_search"),("tavily","tavily_search")):
                data=dict(results=[BAD,dict(BAD,url="https://example.org/a?access_token=fake"),
                                   dict(BAD,url="https://www.zhihu.com/1"),GOOD])
                for legacy in (True,False):
                    result=search_mcp.rows(p,tool,data,TASK,preserve=not legacy)
                    self.assertTrue(result["partial"])
                    self.assertEqual([x["title"] for x in result["items"]],["Notice"])
                    if not legacy:
                        self.assertEqual(result["candidates"],dict(received=4,accepted=1))
                        self.assertEqual(result["items"][0]["position"],3)
