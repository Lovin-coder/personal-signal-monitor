"""Versioned public notes, task-specific review cadence and recoverable change tickets."""
import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4

from .retrieval_safe import clean_text
from .signals import CST, require

BANK = "bank_and_cmb_internship"
WINTER = "winter_internship"
INTERVALS = {BANK: {"P0": 2, "P1": 8, "P2": 48}, WINTER: {"P0": 4, "P1": 12, "P2": 48}}
SLOTS = {
    BANK: [(650, "体检与复检"), (770, "签约、录用与放弃"), (890, "二批与递补"),
           (1010, "分支与科技岗进度"), (1130, "招行实习笔面与录用"), (1250, "当日遗漏与旧帖更正")],
    WINTER: [(615, "企业官网与高校岗位"), (855, "远程与冬令营"),
             (1095, "小团队直招、继任与临时补招"), (1335, "遗漏、临期与历史岗位状态")],
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS notes(
 note_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, title_hash TEXT, body_hash TEXT,
 core_hash TEXT, title TEXT, body_excerpt TEXT, tail TEXT, cues TEXT, published_at TEXT,
 first_seen_at TEXT, last_seen_at TEXT, last_changed_at TEXT, comment_count INTEGER,
 last_call TEXT);
CREATE TABLE IF NOT EXISTS note_watch(
 task TEXT, note_id TEXT, priority TEXT, reason TEXT, depth TEXT, status TEXT,
 last_reviewed_revision INTEGER DEFAULT 0, next_review_at TEXT, unchanged_count INTEGER DEFAULT 0,
 last_checked_at TEXT, hint TEXT, prior_excerpt TEXT, PRIMARY KEY(task,note_id));
CREATE INDEX IF NOT EXISTS watches_due ON note_watch(task,status,next_review_at);
CREATE TABLE IF NOT EXISTS note_reviews(
 seq INTEGER PRIMARY KEY, ticket TEXT NOT NULL UNIQUE, task TEXT, note_id TEXT, revision INTEGER,
 origin TEXT, kind TEXT, observed_at TEXT, detail TEXT, decision TEXT, decided_at TEXT,
 UNIQUE(task,note_id,origin));
CREATE INDEX IF NOT EXISTS reviews_pending ON note_reviews(task,decision,note_id,seq);
"""


def valid(note):
    return isinstance(note, str) and bool(re.fullmatch("[0-9a-f]{24}", note))


def after(task, level, clock):
    return (clock + dt.timedelta(hours=INTERVALS[task][level])).isoformat()


def watch(db, task, note):
    return db.execute("SELECT * FROM note_watch WHERE task=? AND note_id=?", (task, note)).fetchone()


def configure(db, task, note, priority, reason, depth, clock, *, seed=False):
    require(task in INTERVALS and valid(note), "无效任务或笔记号")
    require(priority in INTERVALS[task] and depth in ("first","deep"), "检查级别和深度")
    why = clean_text(reason, 100)
    require(why and why != "[链接]", "需要脱敏关注理由")
    old = watch(db, task, note)
    if old and seed:
        return {"seeded": False, "note": note}
    known = db.execute("SELECT title,last_seen_at FROM notes WHERE note_id=?", (note,)).fetchone()
    latest = db.execute("""SELECT c.finished,k.data FROM calls c LEFT JOIN cache k ON k.origin=c.id
        WHERE c.note=? AND c.task=? AND c.status IN ('success','partial')
        ORDER BY c.finished DESC LIMIT 1""", (note,task)).fetchone()
    require(known or latest or old, "仅可追踪已核对过的笔记")
    hint = known["title"] if known else ""
    prior = ""
    if not hint and latest and latest["data"]:
        rows = json.loads(latest["data"]).get("items", [])
        hint = clean_text(rows[0].get("title"), 160) if rows else ""
        prior = clean_text(rows[0].get("summary"), 520) if rows else ""
    last = old["last_checked_at"] if old else (latest["finished"] if latest else None)
    due = after(task, priority, dt.datetime.fromisoformat(last)) if last else clock.isoformat()
    if old and (old["status"] != "active" or (old["depth"]=="first" and depth=="deep")):
        due = clock.isoformat()
    if seed and priority=="P0":
        due = min(clock.isoformat(),due)
    db.execute("""INSERT INTO note_watch(task,note_id,priority,reason,depth,status,next_review_at,hint,prior_excerpt)
        VALUES(?,?,?,?,?,'active',?,?,?) ON CONFLICT(task,note_id) DO UPDATE SET
        priority=excluded.priority,reason=excluded.reason,depth=excluded.depth,status='active',
        next_review_at=excluded.next_review_at,unchanged_count=0""",
        (task,note,priority,why,depth,due,hint,prior))
    return dict(watch(db,task,note))


def snapshot(row):
    return {k:row[k] for k in ("title","body_excerpt","tail","cues","revision","published_at")}


def current_cache(db, note, data):
    """Only the matching version may be served from another depth's cache."""
    if not note:
        return True
    current = db.execute("SELECT revision FROM notes WHERE note_id=?", (note,)).fetchone()
    return not current or data.get("note_revision") == current["revision"]


def enqueue(db, task, note, revision, origin, kind, stamp, detail):
    token = uuid4().hex
    db.execute("""INSERT INTO note_reviews(ticket,task,note_id,revision,origin,kind,observed_at,detail)
                  VALUES(?,?,?,?,?,?,?,?)""",
               (token,task,note,revision,origin,kind,stamp,json.dumps(detail,ensure_ascii=False)))
    return token


def changed_comments(db, note, rows, *, cached=False):
    from .retrieval import digest
    result = []
    for c in rows:
        known = db.execute("SELECT digest FROM comments WHERE note=? AND cid=?", (note,c["id"])).fetchone()
        same = bool(known and known[0]==digest(c["text"]+"\n"+c["parent_id"]))
        if same == cached:
            result.append(c)
    return result


def quiet_check(level, previous):
    if previous < 2:
        return level, previous+1, "active"
    if level == "P2":
        return level, 0, "paused"
    return {"P0":"P1","P1":"P2"}[level], 0, "active"


def adopt_cached(db, task, note, origin, data, clock):
    if not note or task not in INTERVALS or watch(db, task, note) or not data.get("note_revision"):
        return
    row = db.execute("SELECT * FROM notes WHERE note_id=?", (note,)).fetchone()
    if not row or row["revision"] != data["note_revision"]:
        return
    configure(db,task,note,"P1","首次跨任务核对","deep" if task==BANK else "first",clock)
    if task==WINTER or data.get("note_depth")=="deep":
        fetched=dt.datetime.fromisoformat(row["last_seen_at"])
        db.execute("UPDATE note_watch SET last_checked_at=?,next_review_at=? WHERE task=? AND note_id=?",
                   (fetched.isoformat(),after(task,"P1",fetched),task,note))
    comments=changed_comments(db,note,data["comments"],cached=True)
    return enqueue(db,task,note,row["revision"],origin,"baseline",row["last_seen_at"],
                   {"after":snapshot(row),"comments":comments,
                    "partial":data["partial"] or len(comments)!=len(data["comments"])})


def observe(db, call, data, meta, clock):
    """Called inside the same transaction as the comment cursor, before delta()."""
    note, task = call["note"], call["task"]
    if not note or not valid(note):
        return None
    if not meta:
        # A missing body is not a deletion. Preserve new replies even if the
        # note is image-only or a session still uses the previous bridge.
        result = {"kind":"unavailable"}
        changes = changed_comments(db,note,data["comments"])
        if not changes or data["items"][0].get("id")!=note:
            return result
        saved = db.execute("SELECT * FROM notes WHERE note_id=?", (note,)).fetchone()
        after_note = snapshot(saved) if saved else {"title":data["items"][0]["title"],"revision":0}
        if task in INTERVALS and not watch(db,task,note):
            db.execute("""INSERT INTO note_watch(task,note_id,priority,reason,depth,status,next_review_at,hint)
                       VALUES(?,?,'P1','正文未获得，核对回复','first','active',?,?)""",
                       (task,note,clock.isoformat(),after_note["title"]))
        for owner, in db.execute("SELECT task FROM note_watch WHERE note_id=? AND status='active'",(note,)).fetchall():
            ticket = enqueue(db,owner,note,after_note["revision"],call["id"],"comments",clock.isoformat(),
                             {"after":after_note,"partial":True,"body_missing":True,
                              "comments":data["comments"],"changed_comments":[c["id"] for c in changes]})
            if task==owner:
                result["ticket"]=ticket
        return result
    require(isinstance(meta,dict) and all(isinstance(meta.get(k),str) and
            re.fullmatch(r"[0-9a-f]{64}",meta[k]) for k in ("title_hash","body_hash","core_hash")),
            "无效笔记指纹")
    item = data["items"][0]
    require(item.get("id")==note, "笔记编号不符")
    old = db.execute("SELECT * FROM notes WHERE note_id=?", (note,)).fetchone()
    stamp = clock.isoformat()
    if old and dt.datetime.fromisoformat(call["started"]) < dt.datetime.fromisoformat(old["last_seen_at"]):
        raise ValueError("旧响应不能覆盖新版本")
    fields = [k for k in ("title","body") if old and old[k+"_hash"]!=meta[k+"_hash"]]
    kind = ("baseline" if not old else "unchanged" if not fields else
            "cosmetic" if old["core_hash"]==meta["core_hash"] else "changed")
    revision = (old["revision"] if old else 0) + int(kind in ("baseline","changed"))
    updated = stamp if kind in ("baseline","changed") else old["last_changed_at"]
    db.execute("""INSERT INTO notes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(note_id) DO UPDATE SET revision=excluded.revision,
        title_hash=excluded.title_hash,body_hash=excluded.body_hash,core_hash=excluded.core_hash,
        title=excluded.title,body_excerpt=excluded.body_excerpt,tail=excluded.tail,cues=excluded.cues,
        published_at=coalesce(notes.published_at,excluded.published_at),
        last_seen_at=excluded.last_seen_at,last_changed_at=excluded.last_changed_at,
        comment_count=excluded.comment_count,last_call=excluded.last_call""",
        (note,revision,meta["title_hash"],meta["body_hash"],meta["core_hash"],item["title"],
         item["summary"],clean_text(meta.get("tail"),240),clean_text(meta.get("cues"),160),
         str(item["date"]) if item.get("date") else None,stamp,stamp,updated,item.get("comment_count"),call["id"]))
    row = db.execute("SELECT * FROM notes WHERE note_id=?", (note,)).fetchone()
    data["note_revision"] = revision
    data["note_depth"] = "deep" if meta.get("deep") is True else "first"
    result = {"kind":kind,"revision":revision,"fields":fields,"after":snapshot(row),
              "excerpt_only":meta.get("long") is True}
    if old and fields:
        result["before"] = snapshot(old)
    fresh = task in INTERVALS and not watch(db,task,note)
    if fresh:
        configure(db,task,note,"P1","首次读取，待判断","deep" if task==BANK else "first",clock)
    # Compare all newly visible comments, including replies, without treating absence as deletion.
    differences = changed_comments(db,note,data["comments"])
    ids = {c["id"] for c in differences} | {c["parent_id"] for c in differences if c["parent_id"]}
    changes = [c for c in data["comments"] if c["id"] in ids]
    for sub in db.execute("SELECT * FROM note_watch WHERE note_id=? AND status='active'",(note,)).fetchall():
        owner, level = sub["task"], sub["priority"]
        full_depth = sub["depth"]=="first" or meta.get("deep") is True
        countable = full_depth and not data["partial"] and stamp >= sub["next_review_at"]
        baseline = kind=="baseline" or (fresh and task==owner)
        if baseline or kind=="changed" or differences:
            cause = "baseline" if baseline else "changed" if kind=="changed" else "comments"
            detail = {"after":result["after"],"fields":fields,"partial":data["partial"],
                      "depth":data["note_depth"],"countable":countable and not baseline,
                      "excerpt_only":result["excerpt_only"],"changed_comments":[c["id"] for c in differences],
                      "comments":data["comments"] if baseline else changes}
            if old and fields:
                detail["before"]=result["before"]
            elif baseline and sub["prior_excerpt"]:
                detail["legacy"]={"title":sub["hint"],"excerpt":sub["prior_excerpt"]}
            ticket=enqueue(db,owner,note,revision,call["id"],cause,stamp,detail)
            if task==owner:
                result["ticket"]=ticket
        if not full_depth:
            continue
        quiet = sub["unchanged_count"]
        state = "active"
        pending = db.execute("""SELECT 1 FROM note_reviews WHERE task=? AND note_id=?
                                AND decision IS NULL""",(owner,note)).fetchone()
        if not pending and countable:
            level,quiet,state = quiet_check(level,quiet)
        due = after(owner,level,clock)
        db.execute("""UPDATE note_watch SET priority=?,status=?,last_checked_at=?,next_review_at=?,
                      unchanged_count=? WHERE task=? AND note_id=?""",
                   (level,state,stamp,due,quiet,owner,note))
    return result


def plan(db, task, clock, candidates=()):
    from .retrieval import XHS_WINDOW, XHS_TASK_LIMIT, XHS_SHARED_LIMIT
    require(task in INTERVALS, "仅支持银行与寒假实习")
    require(isinstance(candidates,(list,tuple)) and len(candidates)<=200 and all(map(valid,candidates)),
            "候选只传笔记编号")
    slot,focus=min(SLOTS[task],key=lambda row: abs(row[0]-clock.hour*60-clock.minute))
    bank=task==BANK
    pending=[dict(r) for r in db.execute("""SELECT ticket,note_id,revision,kind,observed_at
        FROM note_reviews WHERE task=? AND decision IS NULL ORDER BY seq""",(task,))]
    subs={r["note_id"]:dict(r) for r in db.execute("""SELECT w.note_id,w.priority,w.reason,w.depth,w.status,
        w.next_review_at,coalesce(n.title,w.hint) AS title FROM note_watch w
        LEFT JOIN notes n ON w.note_id=n.note_id WHERE w.task=? ORDER BY w.priority,w.next_review_at,w.note_id""",(task,))}
    due=[s for s in subs.values() if s["status"]=="active" and s["next_review_at"]<=clock.isoformat()]
    ids=list(dict.fromkeys(candidates))
    total,own=db.execute("""SELECT count(*),coalesce(sum(task=?),0) FROM calls WHERE provider='xhs'
           AND started>? AND status NOT IN ('cache','busy','blocked','stale')""",
           (task,(clock-dt.timedelta(seconds=XHS_WINDOW)).isoformat())).fetchone()
    remaining=max(0,min(XHS_SHARED_LIMIT-total,XHS_TASK_LIMIT-own))
    # Keep overdue items visible even if the suggested number of requests is zero.
    return {"task":task,"slot":f"{slot//60:02d}:{slot%60:02d}","focus":focus,
            "sources":(["官网核规则","小红书与牛客核进度","知乎补历史","百炼补公告"]
                       if bank else ["百炼、网页定位","官方原件","知乎补经验","小红书直招与未决细节"]),
            "xhs_remaining":remaining, "suggested_max":min(max(0,(7 if bank else 5)-own),remaining),
            "pending":pending,"due":due,
            "screen":[i for i in ids if i not in subs],
            "already_tracked":[i for i in ids if i in subs]}


def proof(path,row):
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='watch_receipts'").fetchone():
            return None
        entry=db.execute("""SELECT w.run_id FROM watch_receipts w JOIN runs r ON w.run_id=r.id
            WHERE w.ticket=? AND r.task=? AND w.note_id=?""",
            (row["ticket"],row["task"],row["note_id"])).fetchone()
        return entry[0] if entry else None


def resolve(db,task,ticket,decision,clock,signals_path):
    row=db.execute("SELECT * FROM note_reviews WHERE ticket=? AND task=?",(ticket,task)).fetchone()
    require(row and decision in ("material","ignore","close"),"检查任务、编号和处理结论")
    if row["decision"]:
        require(row["decision"]==decision,"已确认的结论不能被覆盖")
        return {"ticket":ticket,"decision":decision,"replay":True}
    note=row["note_id"]
    require(not db.execute("""SELECT 1 FROM note_reviews WHERE task=? AND note_id=?
          AND seq<? AND decision IS NULL""",(task,note,row["seq"])).fetchone(),"请按笔记的时间顺序处理")
    run=proof(signals_path,row)
    require((run is not None)==(decision=="material"),"重要变化须先入账，已入账的变化只能确认 material")
    db.execute("UPDATE note_reviews SET decision=?,decided_at=?,detail=NULL WHERE ticket=?",
               (decision,clock.isoformat(),ticket))
    db.execute("""UPDATE note_watch SET last_reviewed_revision=max(last_reviewed_revision,?),
                  prior_excerpt=NULL WHERE task=? AND note_id=?""",
               (row["revision"],task,note))
    if decision=="material":
        db.execute("""UPDATE note_watch SET priority='P0',unchanged_count=0,status='active',
                    next_review_at=min(next_review_at,?) WHERE task=? AND note_id=?""",
                   (after(task,"P0",clock),task,note))
    if decision=="ignore" and json.loads(row["detail"]).get("countable"):
        sub=watch(db,task,note)
        if sub["status"]=="active" and sub["last_checked_at"]==row["observed_at"]:
            level,quiet,state=quiet_check(sub["priority"],sub["unchanged_count"])
            db.execute("""UPDATE note_watch SET priority=?,unchanged_count=?,status=?,next_review_at=?
                          WHERE task=? AND note_id=?""",
                       (level,quiet,state,after(task,level,dt.datetime.fromisoformat(row["observed_at"])),task,note))
    if decision=="close":
        db.execute("UPDATE note_watch SET status='closed' WHERE task=? AND note_id=?",(task,note))
    return {"ticket":ticket,"decision":decision,"run_id":run}


def main(argv=None):
    from .retrieval import DB,SCHEMA as FULL_SCHEMA
    cli=argparse.ArgumentParser(description="小红书复查与修订待办，仅处理本地记录")
    cli.add_argument("--db",type=Path,default=DB)
    cli.add_argument("--signals",type=Path)
    cli.add_argument("--task",required=True,choices=tuple(INTERVALS))
    cmds=cli.add_subparsers(dest="action",required=True)
    for op in ("plan","list","pending","show","resolve","set","seed","close","pause"):
        p=cmds.add_parser(op)
        if op in ("show","resolve"):
            p.add_argument("ticket")
        if op=="resolve":
            p.add_argument("decision",choices=("material","ignore","close"))
        if op in ("set","seed","pause","close"):
            p.add_argument("note")
        if op in ("set","seed"):
            p.add_argument("priority",choices=("P0","P1","P2"))
            p.add_argument("depth",choices=("first","deep"))
            p.add_argument("reason")
    a=cli.parse_args(argv)
    task=a.task
    path=a.signals or a.db.with_name("signals.sqlite3")
    try:
        a.db.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(a.db,timeout=10)) as db,db:
            db.row_factory=sqlite3.Row
            db.executescript(FULL_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            clock=dt.datetime.now(CST)
            if a.action=="plan":
                out=plan(db,task,clock)
            elif a.action=="list":
                out=[dict(r) for r in db.execute("""SELECT w.*,n.title,n.revision FROM note_watch w
                     LEFT JOIN notes n USING(note_id) WHERE w.task=? ORDER BY priority,next_review_at""",(task,))]
            elif a.action in ("pending","show"):
                out=[]
                for r in db.execute("""SELECT * FROM note_reviews WHERE task=? AND decision IS NULL
                        ORDER BY seq""",(task,)):
                    if a.action=="show" and r["ticket"]!=a.ticket:
                        continue
                    val=dict(r)
                    details=json.loads(val.pop("detail"))
                    val["recorded_run"]=proof(path,r)
                    val["title"]=details["after"]["title"]
                    if a.action=="show":
                        val["detail"]=details
                    out.append(val)
                if a.action=="show":
                    require(out,"未找到该任务的待处理记录")
                    out=out[0]
            elif a.action in ("set","seed"):
                out=configure(db,task,a.note,a.priority,a.reason,a.depth,clock,seed=a.action=="seed")
            elif a.action=="resolve":
                out=resolve(db,task,a.ticket,a.decision,clock,path)
            else:
                require(watch(db,task,a.note),"未关注该笔记")
                db.execute("UPDATE note_watch SET status=? WHERE task=? AND note_id=?",
                           ("closed" if a.action=="close" else "paused",task,a.note))
                out=dict(watch(db,task,a.note))
        print(json.dumps(out,ensure_ascii=False))
        return 0
    except (ValueError,OSError,sqlite3.Error,TypeError,KeyError) as exc:
        print(json.dumps({"error":str(exc) if type(exc) is ValueError else type(exc).__name__},
                         ensure_ascii=False),file=sys.stderr)
        return 1
