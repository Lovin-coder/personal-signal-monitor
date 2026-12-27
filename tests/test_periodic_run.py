"""Synthetic heartbeat, evidence and business windows. Does not use any installed account."""
from contextlib import closing
from datetime import datetime,timedelta
import hashlib,json,sqlite3,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from psm import periodic_run as pr, retrieval, signals, job_review, winter_review
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import periodic, research

class Window(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir=Path(d.name)
        self.now=datetime(2032,5,9,10,56,tzinfo=signals.CST)
        self.home=self.dir/"app"
        (self.home/"sqlite").mkdir(parents=True)
        self.gate=self.dir/"retrieval.sqlite3"
        self.ledger=self.dir/"signals.sqlite3"
        retrieval.dispatch(dict(op="status"),self.gate,self.now)
        with closing(sqlite3.connect(self.home/"sqlite/codex.db")) as c,c:
            c.execute("CREATE TABLE automations(id,kind,status,target_thread_id,rrule,prompt,last_run_at)")
            c.execute("INSERT INTO automations VALUES('demo','heartbeat','ACTIVE','fixture','demo','fixture',?)",
                      (self.now.timestamp()*1000,))
        guard=patch('socket.socket.connect',side_effect=AssertionError("offline"))
        guard.start()
        self.addCleanup(guard.stop)

    def seed(self,task):
        folder=self.dir/"periodic"/task
        folder.mkdir(parents=True)
        b=dict(id="demo",task=task,target="fixture",rrule="demo",hours=[11,18],minute=0,
               previous=0,prior_unknown=[],digest=hashlib.sha256(b'fixture').hexdigest())
        (folder/"binding.json").write_text(json.dumps(b))
        (folder/"state.json").write_text(json.dumps(dict(task=task,mode="trial")))
        if task!=pr.PREP:
            with closing(sqlite3.connect(self.ledger)) as c:c.executescript(signals.SCHEMA)

    def add(self,task,items):
        data=dict(task=task,status="ok",items=items)
        with closing(sqlite3.connect(self.ledger)) as c,c:
            c.row_factory=sqlite3.Row
            result=signals.ingest(c,data,self.now.isoformat())
        return data,result

    def test_all_windows_use_real_ledger_and_recover(self):
        for task in pr.CRITERIA:
            with self.subTest(task=task):
                self.seed(task)
                def call(op,key=None,report=None):
                    return periodic.command(self.dir,self.home,task,op,key,report,self.now)
                state=call('begin')
                self.assertEqual((state['action'],state['run'][-4:]),("TRIAL","1100"))
                run=state['run']
                self.assertEqual(call('begin')['action'],'RESUME')
                url='https://example.org/'+task
                scope=dict(run=run,subject='subject')
                ticket=retrieval.dispatch(dict(op="begin",provider="web",task=task,tool="open",
                    params=dict(open=[dict(ref_id=url)]),research_scope=scope),self.gate,self.now)
                research.handle(dict(task=task,op="_public_part",id=ticket["id"],scope=scope,part=0,total=1,
                    chunk=json.dumps(dict(items=[dict(title="公开",url=url,summary="模拟笔试")]))),self.gate)
                retrieval.dispatch(dict(op="end",id=ticket["id"],status="success",
                    payload=dict(items=[dict(url=url,title="公开")])),self.gate,self.now)
                self.assertEqual(call('checkpoint',run)['action'],'ONCE')
                with self.assertRaises(ValueError):call('checkpoint',run)
                if task!=pr.PREP:self.add(task,[])
                report=dict(outcome="ok",checks={k:'pass' for k in pr.CRITERIA[task]})
                result=call("finish",run,report)
                self.assertEqual(result["action"],"ACCEPTED" if task==pr.PREP else
                    "INSUFFICIENT" if task in (pr.BANK,pr.WINTER) else "NEXT_WINDOW")
                self.assertEqual(call("begin")["action"],"SKIP")

    def test_new_path_after_acceptance_and_only_fault_rolls_back(self):
        for task,criteria in pr.CRITERIA.items():
            s=dict(task=task,mode="trial")
            metrics=dict(usable=1,duplicates=0,violations=0,scans=int(task!=pr.PREP),unresolved=0,
                         details=1,web_bodies=1,captured=1,new_items=0)
            for slot in ["cycle-1","cycle-2"]:
                pr.start(s,slot,{})
                pr.checkpoint(s,slot)
                pr.finish(s,slot,dict(outcome="ok",checks=dict.fromkeys(criteria,"pass")),metrics)
            self.assertEqual(pr.start(s,"cycle-3",{}),"LONG_TERM")
            pr.stop(s,"wrong_entry")
            self.assertEqual(pr.start(s,"cycle-3",{}),"RECONCILE")
            self.assertEqual(pr.start(s,"cycle-4",{}),"LEGACY")

    def test_soe_attachment_and_fit_identity(self):
        self.seed(pr.SOE)
        page=self.dir/"jobs.html"
        def ingest(task,items):
            data,res=self.add(task,items)
            job_review.sync(page,self.ledger,data)
            self.assertFalse(job_review.sync(page,self.ledger,data,check=True)["changed"])
            rows=json.loads(page.read_text("utf8").split(job_review.START)[1].split('</script>')[0])
            return rows,res['alerts']
        table="甲分行,成都,R1,系统开发,硕士\n乙分行,绵阳,R1,系统开发,硕士"
        rows=[]
        for line in table.splitlines():
            org,city,code,name,degree=line.split(',')
            rows.append(dict(kind='job',key='/'.join([org,'2032校招',city,code]),title=name,source="official",
               url="https://example.org/notice",details=dict(job_code=code,degree=degree,headcount="两地共享2人，各地未单列"),
               review=dict(entry_kind="direct",entry="https://example.org/"+city+"/"+code)))
        first,n=ingest(pr.SOE,rows)
        self.assertEqual(n,2)
        self.assertNotEqual(first[0]["extra"]["entry"],first[1]["extra"]["entry"])
        self.assertNotEqual(first[0]["idx"],first[1]["idx"])
        self.assertEqual(ingest(pr.FIT,rows[::-1])[1],0)
        detail=dict(rows[0],details=dict(rows[0]["details"],duties="后台开发"))
        self.assertEqual(ingest(pr.FIT,[detail])[1],0)
        update=dict(detail,change="学历改为博士",details=dict(detail["details"],degree="博士"))
        later,n=ingest(pr.FIT,[update])
        self.assertEqual((n,later[0]["idx"],later[0]["details"]["degree"]),(1,first[0]["idx"],"博士"))
        self.assertEqual(later[1]["details"]["degree"],"硕士")

    def test_winter_terms_and_channel(self):
        self.seed(pr.WINTER)
        page=self.dir/"review.html"
        page.write_text("before"+winter_review.START+"[]</script>"+winter_review.END+"winterInit();filter()after",encoding="utf8")
        row=dict(kind="internship",key="示例/寒假/成都/数据",title="数据实习",source="official",url="https://example.org/news",
                 review=dict(channel="official",entry="https://example.org/jobs/8",pay="住宿自理，餐补待核",conditions="每周四天"))
        def sync(x):
            scan,_=self.add(pr.WINTER,[x])
            winter_review.sync(page,self.ledger,scan)
            return json.loads(page.read_text('utf8').split(winter_review.START)[1].split('</script>')[0])[0]
        first=sync(row)
        later=sync(dict(row,review=dict(row["review"],pay="提供住宿，不含餐"),change="更正住宿条件"))
        self.assertEqual((first['idx'],first['entry']),(later['idx'],later['entry']))
        self.assertIn("住宿自理",str(first))
        self.assertIn("提供住宿",str(later))

    def test_backup_integrity_and_prep_isolation(self):
        self.seed(pr.PREP)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(periodic.snapshot(self.dir,pr.PREP)['last'],0)
        self.assertFalse(self.ledger.exists())
        with closing(sqlite3.connect(self.gate)) as src,closing(sqlite3.connect(self.dir/"copy.db")) as dest:
            src.backup(dest)
            self.assertEqual(dest.execute("PRAGMA quick_check").fetchone()[0],"ok")
            self.assertEqual(src.execute("select count(*) from calls").fetchone(),dest.execute("select count(*) from calls").fetchone())
