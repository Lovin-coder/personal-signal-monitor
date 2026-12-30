"""Offline P1 fixtures. Real scoped calls, checkpoints, guarded scans, finishes and v2."""
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/k) for k in ("src","tools","tests","examples")]
import periodic, research
from psm import ops_readonly as ops, periodic_run as pr, retrieval, signals
from sc_trial import trial as sc
from test_ops_readonly import DAY, HOUR, MINUTE, ms, save, TRAP

CASES=("winter_partial","bank_gap","complete","blocked","empty","all_filtered")


class Fixture:
    def __init__(self,root):
        self.rt=Path(root)/"runtime"
        self.home=Path(root)/"host"
        self.gate=self.rt/"retrieval.sqlite3"
        self.ledger=self.rt/"signals.sqlite3"
        self.host=self.home/"sqlite/codex.db"
        self.host.parent.mkdir(parents=True)
        self.rt.mkdir()
        self.clock=DAY+MINUTE
        self.as_of=DAY+8*MINUTE
        self.actions={}

    def __enter__(self):
        self.stack=ExitStack()
        enter=self.stack.enter_context
        enter(patch.dict(os.environ,CODEX_HOME=str(self.home)))
        enter(patch("socket.socket.connect",side_effect=AssertionError("offline")))
        enter(patch("psm.scan_guard.datetime",wraps=datetime)).now.side_effect=lambda zone:self.clock.astimezone(zone)
        enter(patch("time.time",side_effect=lambda:self.clock.timestamp()))
        dispatch=retrieval.dispatch
        def gate(req,path,clock=None):
            assert path==self.gate
            return dispatch(req,path,clock or self.clock)
        enter(patch.object(retrieval,"dispatch",gate))
        retrieval.dispatch(dict(op="status"),self.gate)
        with closing(sqlite3.connect(self.ledger)) as c:c.executescript(signals.SCHEMA)
        folder=self.rt/"l37-sc"
        for key,value in dict(HERE=folder,GATE=self.gate,ARCHIVE=folder/"evidence.sqlite3",HOST=self.host,
                              MIRROR=folder/"mock",LEDGER=self.ledger,STATE=folder/"state.json",now=lambda:self.clock).items():
            enter(patch.object(sc,key,value))
        with closing(sqlite3.connect(self.host)) as db,db:
            db.execute("""CREATE TABLE automations(id,status,kind,last_run_at,next_run_at,next_run_nominal_at,
                       rrule,prompt,target_thread_id,name,model,reasoning_effort,notification_policy)""")
            for i,task in enumerate(ops.TASKS):
                first=DAY if i else DAY.replace(hour=9,minute=15)
                nxt=first+(6 if i else 7)*HOUR
                rule=f"FREQ=DAILY;BYHOUR={first.hour},{nxt.hour};BYMINUTE={first.minute};BYSECOND=0"
                key=f"sample{i}"
                db.execute("INSERT INTO automations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (key,"ACTIVE","heartbeat",ms(first),ms(nxt),ms(nxt),rule,TRAP,"demo","sample",None,None,None))
                b,s=ops.paths(self.rt,i)
                digest=sha256(TRAP.encode()).hexdigest()
                if i:
                    save(b,dict(id=key,task=task,rrule=rule,hours=[first.hour,nxt.hour],minute=0,
                                previous=0,prior_unknown=[],digest=digest,target="demo"),first-HOUR)
                    save(s,dict(task=task,mode="trial"),first-HOUR)
                else:
                    save(b,dict(id=key),first-HOUR)
                    save(s,dict(first=sc.stamp(first),mode="trial",rounds=[],missed=[]),first-HOUR)
                    save(folder/"backup/original.json",dict(automation=dict(id=key,name="sample",status="ACTIVE",
                         target_thread_id="demo",kind="heartbeat",rrule=rule,model=None,reasoning_effort=None,
                         notification_policy=None,next_run_nominal_at=ms(first))),first-HOUR)
                    sc.MIRROR.write_text("fixture",encoding="utf8")
                    save(folder/"baseline.json",dict(task=task,target="demo",snapshot=sc.snapshot(),
                                                    prompt_hash=digest),first-HOUR)
        return self

    def __exit__(self,*args):self.stack.close()

    def state(self,task):
        return json.loads(ops.paths(self.rt,ops.TASKS.index(task))[1].read_bytes())

    def write(self,task,key,items=(),status="ok",notify=False):
        with closing(sqlite3.connect(self.ledger)) as db,db:
            db.row_factory=sqlite3.Row
            scan=dict(task=task,status=status,items=list(items))
            result=signals.ingest(db,scan,self.clock.isoformat(),run=key)
            if notify:
                assert result["alerts"]==1
                alert=db.execute("SELECT id FROM alerts WHERE state='pending'").fetchone()[0]
                signals.delivery(db,"claim",alert,None,self.clock.isoformat())
                signals.delivery(db,"ack",alert,"SYNTHETIC",self.clock.isoformat())
            return result

    def command(self,task,op="begin",key=None,report=None):
        return periodic.command(self.rt,self.home,task,op,key,report,self.clock)

    def collect(self,task,key,kind,n=1,keep=1,subject="case",term="0",status=None):
        self.clock+=timedelta(seconds=3)
        scope=dict(run=key,subject=subject)
        detail=kind=="detail"
        url=f"https://example.org/{task}/{term}"
        note=sha256(url.encode()).hexdigest()[:24]
        tool="get_feed_detail" if detail else kind
        provider="xhs" if detail or kind=="search_feeds" else "web"
        params={"feed_id":note,"load_all_comments":True} if detail else (
            {"open":[{"ref_id":url}]} if kind=="open" else {"keyword":url} if provider=="xhs" else {"search_query":[{"q":url}]})
        ticket=retrieval.dispatch(dict(op="begin",task=task,provider=provider,tool=tool,
                                      params=params,research_scope=scope),self.gate)
        if ticket["status"]!="running":return ticket
        cid=ticket["id"]
        end=dict(op="end",id=cid,status=status or ("success" if keep==n else "partial"))
        if status in ("unknown","error","timeout","login","restricted","quota"):
            return retrieval.dispatch(end,self.gate)
        rows=[dict(url=url+"/"+str(i) if kind=="search" else url,title="sample",summary="public") for i in range(keep)]
        body=dict(items=rows,partial=end["status"]=="partial")
        if detail:
            rows[0].update(id=note,url="https://www.xiaohongshu.com/explore/"+note,comment_count=2)
            body.update(comments=[dict(id="root",text="question"),dict(id="reply",text="answer",parent_id="root")])
            if body["partial"]:body["comments"].pop()
            digest=sha256(b"public").hexdigest()
            end.update(note_meta=dict(body_hash=digest,title_hash=digest,core_hash=digest,deep=True,long=False,tail="",cues=""))
        if provider=="xhs":
            research.handle(dict(task=task,scope=scope,id=cid,op="_capture",kind="detail" if detail else "search",**body),self.gate)
        else:
            raw=rows+[dict(url="https://example.org/123456789012345678",title="rejected") for _ in range(n-keep)]
            reply=research.handle(dict(op="_public_part",task=task,scope=scope,id=cid,part=0,total=1,
                    chunk=json.dumps(dict(items=raw,partial=bool(status=="partial")))),self.gate)
            assert reply["stored"]==keep
        if kind in ("search","search_feeds"):end.update(candidates=dict(received=n,accepted=keep))
        return retrieval.dispatch(dict(end,payload=body),self.gate)

    def finish(self,task,key,checks=None,delta=False,ledger="ok",report="ok"):
        action=self.command(task,"checkpoint",key)
        if action["action"]!="ONCE":return action
        if task!=pr.PREP:
            items=[dict(kind="progress",key="demo",title="test",url="https://example.org/progress",source="report")] if delta else []
            self.write(task,key,items,ledger,delta)
        return self.command(task,"finish",key,dict(outcome=report,checks=dict.fromkeys(pr.CRITERIA[task],"pass") if checks is None else checks))

    def scenario(self,task,name):
        key=self.command(task)["run"]
        checks=dict.fromkeys(pr.CRITERIA[task],"pass")
        if name=="winter_partial":
            for i,keep in enumerate((8,8,7)):self.collect(task,key,"search",10,keep,term=str(i))
        elif name=="all_filtered":self.collect(task,key,"search",10,0)
        elif name=="empty":
            self.collect(task,key,"search_feeds",0,0)
            checks.update(terms="unknown",housing="unknown",channel="unknown")
        elif name=="blocked":self.collect(task,key,"search",status="unknown")
        else:
            if name=="bank_gap":
                checks["reply"]="gap"
                for i in range(5):self.collect(task,key,"search",term=str(i))
            self.collect(task,key,"detail" if task in (pr.WINTER,pr.BANK) else "open",term="body")
        return self.finish(task,key,checks,delta=name=="bank_gap")

    def sichuan(self):
        self.clock=DAY.replace(hour=9,minute=18)
        key=sc.main(["begin"])["run"]
        sc.bound(key,dict(task=sc.TASK,scope=dict(run=key,subject="notice"),op="open",value="https://example.org/sc"),
                 lambda p,k,a:dict(items=[dict(title="sample",summary="confirmed body",url=a["url"])]))
        report=dict(observations=dict(jobs=0,checked=0,fields=1,cited=1,omitted=0,incorrect=0,misattributed=0,
                    wrong_entry=0,repeated_alerts=0),coverage=sorted(sc.CITIES),checks=dict(original="pass",review="pass",entry="pass"),
                    critical=[],gaps=[])
        with sc.edit() as state:assert sc.prewrite(state,key,report)["action"]=="ONE_SCAN"
        self.write(sc.TASK,key)
        with sc.edit() as state:assert sc.postwrite(state,key)["action"]=="CHECK_DELIVERY_ONCE"
        with sc.edit() as state:sc.finish(state,key,"ok")
        self.clock=DAY+MINUTE


def build(name):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as f:
        f.sichuan()
        # Run the genuine unknown last. Its provider hold must not contaminate the controls.
        order=ops.TASKS[1:4]+(pr.PREP,pr.WINTER) if name=="blocked" else ops.TASKS[1:]
        for task in order:
            selected=(task==pr.WINTER and name in ("winter_partial","empty","all_filtered","blocked")
                      or task==pr.BANK and name=="bank_gap")
            f.actions[task]=f.scenario(task,name if selected else "complete")
        packet=ops.export_v2(f.rt,f.host,f.as_of)
        assert TRAP not in json.dumps(packet)
        affected=3 if name=="bank_gap" else 4 if name in ("blocked","winter_partial","all_filtered") else None
        assert [i for i,r in enumerate(packet["records"]) if r["phase"]!="closed"]==([] if affected is None else [affected])
        return packet

if __name__=="__main__":
    for name in CASES:
        packet=build(name)
        row=packet["records"][3 if name=="bank_gap" else 4]
        print(name,row["phase"],row["evidence"],row["business"],row["isolation"])
        if sys.argv[1:]==["--handoff"]:
            dest=ROOT.parent/"exchange/psm"
            assert dest.is_dir() and not dest.is_symlink() and (ROOT.parent/"contract/README.md").is_file()
            tmp=dest/(name+".tmp")
            tmp.write_bytes((json.dumps(packet,ensure_ascii=False,indent=2)+"\n").encode())
            os.replace(tmp,dest/(name+".json"))
