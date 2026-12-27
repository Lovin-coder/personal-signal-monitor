"""Local public research check-in. Never reads mail, calls providers, or writes a business ledger."""
import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from psm import periodic_run as run
from psm.signals import require,CST

def read(path):
    require(path.is_file() and not path.is_symlink(),"missing local state")
    return json.loads(path.read_text("utf-8"))

def ro(path):
    require(path.is_file() and not path.is_symlink(),"missing source")
    c=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    c.execute("BEGIN")
    return c

def binding(folder,task,home,now):
    b=read(folder/"binding.json")
    require(b["task"]==task,"wrong binding")
    with closing(ro(home/"sqlite"/"codex.db")) as c:
        r=c.execute("SELECT * FROM automations WHERE id=?",(b["id"],)).fetchone()
        require(r and r["kind"]=="heartbeat" and r["status"]=="ACTIVE" and
                r["target_thread_id"]==b["target"] and r["rrule"]==b["rrule"] and
                sha256(r["prompt"].encode()).hexdigest()==b["digest"],"check current configuration")
        require(r["last_run_at"] and r["last_run_at"]>b["previous"],"no new trigger")
        return run.planned(datetime.fromtimestamp(r["last_run_at"]/1000,CST),now,b["hours"],b["minute"])

def snapshot(rt,task):
    with closing(ro(rt/"retrieval.sqlite3")) as c:
        seq=c.execute("SELECT coalesce(max(rowid),0) FROM calls WHERE task=?",(task,)).fetchone()[0]
        pending=[r[0] for r in c.execute("SELECT id FROM calls WHERE task=? AND status IN ('running','unknown')",(task,))]
    # The interview task has no access to the inbox or the business side from this command.
    row,uncertain=0,0
    if task!=run.PREP:
        with closing(ro(rt/"signals.sqlite3")) as c:
            row=c.execute("SELECT coalesce(max(id),0) FROM runs WHERE task=?",(task,)).fetchone()[0]
            uncertain=c.execute("""SELECT count(*) FROM alerts a JOIN evidence e ON e.id=a.evidence_id
                JOIN runs r ON r.id=e.first_run WHERE r.task=? AND a.state IN ('claimed','uncertain')""",(task,)).fetchone()[0]
    return dict(seq=seq,last=row,pending=[sha256(t.encode()).hexdigest() for t in pending],uncertain=uncertain)

def metrics(rt,task,before):
    with closing(ro(rt/"retrieval.sqlite3")) as c:
        rows=c.execute("""SELECT c.*,p.run_key FROM calls c LEFT JOIN research_receipts p ON c.id=p.call_id
                          WHERE c.task=? AND c.rowid>?""",(task,before["seq"])).fetchall() if c.execute(
            "SELECT 1 FROM sqlite_master WHERE name='research_receipts'").fetchone() else [
            dict(r,run_key=None) for r in c.execute("SELECT * FROM calls WHERE task=? AND rowid>?",(task,before["seq"]))]
        docs=[]
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='ev_versions'").fetchone():
            docs=c.execute("""SELECT DISTINCT v.eid,json_extract(v.document,'$.coverage.kind') kind,
                              json_extract(v.document,'$.coverage.partial') partial,
                              json_extract(v.document,'$.coverage.body_available') body
                 FROM ev_versions v JOIN ev_calls e ON v.eid=e.eid AND e.scope=v.scope
                 JOIN calls c ON e.call_id=c.id JOIN research_receipts r ON c.id=r.call_id
                 WHERE v.scope=? AND c.task=? AND c.rowid>? AND c.status='success'""",(task,task,before["seq"])).fetchall()
    live=[r for r in rows if r["status"] not in ("blocked","busy","cache","stale")]
    scans,added=0,0
    if task!=run.PREP:
        with closing(ro(rt/"signals.sqlite3")) as c:
            scans,added=c.execute("SELECT count(*),coalesce(sum(new_items),0) FROM runs WHERE task=? AND id>?",
                                 (task,before["last"])).fetchone()
    return dict(calls=len(rows),attempts=len(live),bound=sum(bool(r["run_key"]) for r in rows),
        cached=sum(r["status"]=="cache" for r in rows),captured=len(docs),
        details=sum(r["kind"]=="detail" and not r["partial"] for r in docs),
        web_bodies=sum(r["kind"]=="web" and not r["partial"] and r["body"]==1 for r in docs),
        usable=sum(r["status"] in ("success","cache") for r in rows),scans=scans,new_items=added,
        unresolved=sum(r["status"] in ("unknown","running") for r in rows),
        duplicates=len(live)-len({r["cache_key"] for r in live}),
        violations=sum(r["provider"] in ("xhs","zhihu") and task in (run.SOE,run.FIT) for r in rows))

def command(rt,home,task,op,key=None,report=None,now=None):
    require(task in run.PERIODIC_TASKS,"outside public rollout")
    folder=rt/"periodic"/task
    path=folder/"state.json"
    s=read(path)
    require(s["task"]==task,"wrong state")
    if op=="status":
        return {k:s[k] for k in ("task","mode","accepted_run","reason","passed","first_verified") if k in s} | {
            "phase":s.get("current",{}).get("phase"),"run":s.get("current",{}).get("run")}
    ts=now or datetime.now(CST)
    slot=binding(folder,task,home,ts)
    require(op=="begin" or slot==key,"wrong scheduled window")
    with closing(sqlite3.connect(folder/"guard.sqlite3",timeout=5)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        s=read(path)
        base=snapshot(rt,task)
        legacy=read(folder/"binding.json")["prior_unknown"]
        unresolved=set(base["pending"])-set(legacy)
        if op=="begin":
            if unresolved or base["uncertain"]:return dict(action="RECONCILE",reason="unsettled")
            action=run.start(s,slot,base)
        else:
            require(s["current"]["run"]==slot and s["mode"]!="stopped","old window")
            m=metrics(rt,task,s["current"]["before"])
            if op=="stop":action=run.stop(s,report)
            elif unresolved or base["uncertain"] or m["unresolved"]:action=run.stop(s,"receipt")
            elif m["violations"]:action=run.stop(s,"permission")
            elif m["duplicates"]:action=run.stop(s,"duplicate")
            elif op=="checkpoint":
                action=run.stop(s,"write_uncertain") if m["scans"] else run.checkpoint(s,slot)
            elif op=="finish":action=run.finish(s,slot,report,m)
            else:raise ValueError("unknown transition")
        with tempfile.NamedTemporaryFile(dir=folder,delete=False) as temp:
            temp.write(json.dumps(s,ensure_ascii=False,indent=2).encode("utf8"))
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name,path)
        return dict(action=action,run=slot,phase=s["current"]["phase"],mode=s["mode"],
                    missing=sorted(run.CRITERIA[task]-set(s.get("passed",[]))))

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("task",choices=sorted(run.PERIODIC_TASKS))
    parser.add_argument("op",choices=("begin","checkpoint","finish","stop","status"))
    parser.add_argument("key",nargs="?")
    parser.add_argument("reason",nargs="?")
    args=parser.parse_args()
    try:
        report=json.loads(sys.stdin.buffer.read().decode("utf-8-sig")) if args.op=="finish" else args.reason
        print(json.dumps(command(ROOT/"runtime",Path(os.environ.get("CODEX_HOME") or Path.home()/".codex"),
                             args.task,args.op,args.key,report)))
    except Exception as e:
        print(json.dumps(dict(action="RECONCILE",error=type(e).__name__)))
        sys.exit(1)
