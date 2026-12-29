"""Synthetic v2 handoff. The only database paths are inside the temporary fixture."""
import json,sys,hashlib,os
from pathlib import Path
from contextlib import closing
import sqlite3
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/d) for d in ("src","tests","tools")]
from test_ops_readonly import ReadOnly, DAY, MINUTE, HOUR, make_state, save, TRAP
from psm import ops_readonly as ops,retrieval
from psm.evidence_store import EvidenceStore
import research

def build():
    t=ReadOnly()
    try:
        t.setUp()
        t.settled()
        t.ledger()
        save(t.rt/"l37-sc/baseline.json",dict(snapshot=dict(unknown={})),DAY)
        for i in range(1,6):
            p=ops.paths(t.rt,i)[0]
            save(p,dict(id=f"sample{i}",prior_unknown=[],task=ops.TASKS[i]),DAY)
        db=t.rt/"retrieval.sqlite3"
        def call(i,label,counts=None):
            scope=dict(run="cycle-20310301-1100",subject="sample")
            q=dict(op="begin",provider="web",tool="search",params={"search_query":[{"q":label}]},
                   task=ops.TASKS[i],research_scope=scope)
            start=DAY+(5 if label=='independent' else 1)*MINUTE
            issued=retrieval.dispatch(q,db,start)
            assert issued["status"]=="running"
            end=dict(op="end",id=issued["id"],status="unknown",capture_failure="archive_error")
            if counts:
                n,m=counts
                raw=[dict(title="Synthetic",url=f"https://example.org/{k}") for k in range(m)]
                raw.extend(dict(title="Rejected",url="https://example.org/123456789012345678") for _ in range(n-m))
                with patch("time.time",return_value=start.timestamp()+1):
                    reply=research.handle(dict(task=ops.TASKS[i],scope=scope,id=issued["id"],op="_public_part",
                        part=0,total=1,chunk=json.dumps(dict(items=raw))),db)
                excluded=set(reply.get("excluded_indices",[]))
                kept=[x for j,x in enumerate(raw) if j not in excluded]
                assert len(kept)==m==reply["stored"]
                end=dict(op="end",id=issued["id"],status="partial" if excluded else "success",
                         candidates=dict(received=len(raw),accepted=len(kept)),payload=dict(items=kept))
            if counts is None:
                end["capture_scope"]=scope
                with patch.object(EvidenceStore,"put",side_effect=OSError("synthetic write failure")),patch("time.time",return_value=start.timestamp()+1):
                    try:
                        research.handle(dict(task=ops.TASKS[i],scope=scope,id=issued["id"],op="_public_part",
                            part=0,total=1,chunk='{"items":[{"url":"https://example.org/news"}]}'),db)
                    except OSError:pass
                    else:raise AssertionError("expected synthetic failure")
            retrieval.dispatch(end,db,start+MINUTE)
            return issued["id"]
        for i in range(5):
            call(i,"sample"+str(i),(0,0))
            state=make_state(i,DAY)
            rec=state["current"] if i else state["rounds"][0]
            rec["before"]["seq" if i else "high"]=0
            t.set_state(i,state)
        def packet():
            result=ops.export_v2(t.rt,t.db,t.at)
            assert TRAP not in json.dumps(result)
            return result
        out={}
        for name,counts in (("empty",(0,0)),("mixed",(9,7)),("all_filtered",(9,0)),("blocked",None)):
            with closing(sqlite3.connect(db)) as c:
                seq=c.execute("SELECT max(rowid) FROM calls").fetchone()[0]
            cid=call(5,name,counts)
            failed=counts is None
            state=make_state(5,DAY,"failed" if failed else "ok" if name=="empty" else "partial")
            record=state["current"]
            record["before"]["seq"]=seq
            record["metrics"].update(unresolved=int(failed),attempts=1,usable=int(not failed),captured=int(not failed))
            if failed:record.update(phase="failed",incomplete=["interrupted_before_write"],reconciled_through=record["run"])
            t.set_state(5,state)
            out[name]=packet()
        t.at=DAY+7*HOUR
        t.heartbeat(5,DAY+6*HOUR,DAY+24*HOUR)
        out["blocked_next"]=packet()
        save(ops.paths(t.rt,5)[0],dict(id="sample5",task=ops.TASKS[5],
             prior_unknown=[hashlib.sha256(cid.encode()).hexdigest()]),DAY)
        out["isolated_next"]=packet()
        t.at=DAY+3*HOUR
        t.heartbeat(5)
        out["isolated"]=packet()
        call(5,"independent")
        out["new_block"]=packet()
        return out
    finally:
        t.doCleanups()

if __name__=="__main__":
    with patch("socket.socket.connect",side_effect=AssertionError("offline only")):
        samples=build()
    if sys.argv[1:]==["--handoff"]:
        dest=ROOT.parent/"exchange"/"psm"
        assert (ROOT.parent/"contract/README.md").is_file() and dest.is_dir() and not dest.is_symlink()
        for name,packet in samples.items():
            tmp=dest/(name+".tmp")
            tmp.write_bytes((json.dumps(packet,ensure_ascii=False,indent=2)+"\n").encode())
            os.replace(tmp,dest/(name+".json"))
    for key,value in samples.items():
        row=value["records"][-1]
        print(key,row["phase"],row["isolation"])
