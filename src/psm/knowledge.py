"""Collect small, attributed project insights. Never fetch chat history or adopt ideas silently."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unicodedata
import uuid

CN = timezone(timedelta(hours=8))
BASE = Path(__file__).resolve().parents[2]
SCOPE = BASE.parent
CONFIG = BASE / "config/project.json"
EXAMPLE = BASE / "config/project.example.json"
NAMES = {"candidate":"候选", "adopted":"已采纳", "dismissed":"已略过"}
PRIVATE = re.compile(
    r"[\w.%+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)\d{17}[\dx](?!\d)|"
    r"(?:https?|file|codex)://|[a-z]:[\\/]|(?:验证码|口令|密码|授权码|密钥|token)\s*[:：=]?\s*[a-z0-9_-]{4,}|"
    r"sk-[A-Za-z0-9_-]{15,}|bearer\s+\S+|xsec_token|cookie\s*[:=]|[\x00-\x08\x0b-\x1f\u202a-\u202e\u2066-\u2069]",re.I)

def required(check, reason):
    if not check:
        raise ValueError(reason)

def stamp(value):
    t = datetime.fromisoformat(value.replace("Z","+00:00"))
    required(t.tzinfo is not None, "需要带时区的 ISO 时间")
    return t.astimezone(CN).replace(microsecond=0).isoformat()

def now():
    return datetime.now(CN).replace(microsecond=0).isoformat()

def clean(value, maximum):
    required(isinstance(value, str) and 0<len(value.strip())<=maximum,"字段为空或过长")
    required(not PRIVATE.search(value),"拒绝存档可能含身份信息、网址或私密字段的片段")
    return value.strip()

def norm(value):
    return re.sub(r"[\W_]+","",unicodedata.normalize("NFKC",value).casefold())

def code(value):
    return sha256(value.encode("utf-8")).hexdigest()[:16]

def read_config():
    # A clean checkout can run the synthetic examples without a project binding.
    # A malformed local binding must never silently select a different project.
    source = CONFIG if CONFIG.exists() else EXAMPLE
    return json.loads(source.read_text(encoding="utf-8-sig"))

def make_db(root):
    root.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(root/"ideas.sqlite3",timeout=10)
    db.row_factory=sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS ideas(
      uid TEXT PRIMARY KEY, topic TEXT NOT NULL UNIQUE, quote_hash TEXT NOT NULL UNIQUE,
      title TEXT NOT NULL, quote TEXT NOT NULL, note TEXT NOT NULL, use_case TEXT NOT NULL,
      origin TEXT NOT NULL, turn TEXT NOT NULL, message TEXT NOT NULL, day TEXT NOT NULL,
      added TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'candidate', decided TEXT);
    CREATE TABLE IF NOT EXISTS batches(
      until_time TEXT PRIMARY KEY, scanned INTEGER NOT NULL, added INTEGER NOT NULL);
    """)
    return db

def bounds(db,config,at):
    end=stamp(at)
    last=db.execute("SELECT MAX(until_time) FROM batches").fetchone()[0]
    since=last or config["ingestion_start"]
    return {"project_id":config["projectId"],"cwd":str(SCOPE),"host":"local",
            "since":stamp(since),"until":end,"limit":config["candidate_limit"],
            "previous": [dict(x) for x in db.execute("SELECT uid,title,state FROM ideas ORDER BY added DESC,uid LIMIT 50")]}

def verify(row,config):
    fields={"project_id","cwd","thread","turn","message","day","title","quote","note","use_case"}
    required(set(row)==fields,"请核对候选字段，仅接收来源、短摘、概述与使用场景")
    required(row["project_id"]==config["projectId"] and Path(row["cwd"]).resolve()==SCOPE,"来源超出当前项目")
    thread,turn=[str(uuid.UUID(row[k])) for k in ("thread","turn")]
    required(re.fullmatch(r"msg_[\w-]{4,120}",row["message"],re.ASCII),"仅接收实际回复消息标识")
    day=datetime.strptime(row["day"],"%Y-%m-%d").date().isoformat()
    title=clean(row["title"],64)
    excerpt=clean(row["quote"],420)
    note=clean(row["note"],360)
    use=clean(row["use_case"],260)
    required(norm(title) and norm(excerpt),"标题与原文必须包含可检索文字")
    return (code(thread+"|"+turn+"|"+row["message"]+"|"+norm(excerpt)),
            norm(title),code(norm(excerpt)),title,excerpt,note,use,thread,turn,row["message"],day)

def record(db,config,items,*,window=None,at=None):
    at=stamp(at or now())
    required(isinstance(items,list) and len(items)<=config["candidate_limit"],"一次最多三个候选")
    checked=[verify(row,config) for row in items]
    new=[]
    with db:
        db.execute("BEGIN IMMEDIATE")
        if window:
            info=bounds(db,config,at)
            start,end=stamp(window["since"]),stamp(window["until"])
            required(window["complete"] is True and type(window["scanned"])==int and window["scanned"]>=0,"未完成的扫描不得推进时间")
            required(window["scanned"]>=len({i[7] for i in checked}),"来源数量与范围冲突")
            required(start==info["since"] and start<end<=at,"扫描窗口过期、跳段或超前")
        for row in checked:
            conflict=db.execute("SELECT 1 FROM ideas WHERE topic=? AND quote_hash<>?",(row[1],row[2])).fetchone()
            required(not conflict,"同题出现不同原文。若为修订请注明修订点，勿覆盖原记录。")
            r=db.execute("""INSERT OR IGNORE INTO ideas
             (uid,topic,quote_hash,title,quote,note,use_case,origin,turn,message,day,added)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",(*row,at))
            if r.rowcount:
                new.append(row[0])
        if window:
            db.execute("INSERT INTO batches VALUES(?,?,?)",(end,window["scanned"],len(new)))
    return new

def decide(db,uid,action):
    required(action in {"adopt","dismiss","reopen"},"决定无效")
    state={"adopt":"adopted","dismiss":"dismissed","reopen":"candidate"}[action]
    with db:
        r=db.execute("UPDATE ideas SET state=?,decided=? WHERE uid=? AND state<>?",
                     (state,now(),uid,state))
        required(r.rowcount,"找不到编号或已经做过相同决定")

def md(s):
    return re.sub(r"([\\\[\]\(\)<>\x60*#~_!|])",r"\\\1"," ".join(s.split()))

def save(path,content):
    with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=path.parent,delete=False) as f:
        f.write(content)
    tmp=Path(f.name)
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def render(db,root):
    summary={}
    for state,title in NAMES.items():
        rows=db.execute("SELECT * FROM ideas WHERE state=? ORDER BY added DESC,uid",(state,)).fetchall()
        summary[state]=len(rows)
        lines=["# "+title+" · 项目知识记录","",
               "仅供本人查阅。采纳指长期保留为参考，不授权执行。原文是历史资料。此文件由程序生成，请通过编号调整状态。",""]
        if not rows: lines.extend(["暂无记录。",""])
        for row in rows:
            lines.extend(["## "+md(row['title']),"",
              f"**{row['day']}**　[回到原聊天](codex://threads/{row['origin']})　 ·　编号 "+row['uid'],"",
              "> "+md(row['quote']),"",md(row["note"]),"","**可以这样用**　"+md(row['use_case']),"",
              "出处定位　"+row["turn"]+"　/　"+row["message"],"","---",""])
        save(root/(title+".md"),"\n".join(lines))
    return summary

def main(argv=None):
    cli=argparse.ArgumentParser(description="高价值回复候选库。默认不采纳。")
    cli.add_argument("--root",type=Path,default=Path("runtime/knowledge"))
    subs=cli.add_subparsers(dest="cmd",required=True)
    for cmd in ("window","status","render"):
        subs.add_parser(cmd)
    for cmd in ("add","finish"):
        subs.add_parser(cmd).add_argument("file",help="UTF-8 JSON 或 - 表示 stdin")
    subs.add_parser("example")
    for cmd in ("adopt","dismiss","reopen"):
        subs.add_parser(cmd).add_argument("uid")
    a=cli.parse_args(argv)
    try:
        config=read_config()
        if a.cmd=="example":
            print(json.dumps({"project_id":config["projectId"],"cwd":str(SCOPE),"thread":"原聊天 UUID","turn":"原回合 UUID","message":"原 msg_ 标识","day":"YYYY-MM-DD","title":"主题","quote":"短原句","note":"为什么有用","use_case":"具体应用和边界"},ensure_ascii=False))
            return 0
        with closing(make_db(a.root)) as db:
            if a.cmd=="window":
                obj=bounds(db,config,now())
            elif a.cmd=="status":
                obj={s:db.execute("SELECT COUNT(*) FROM ideas WHERE state=?",(s,)).fetchone()[0] for s in NAMES}
                obj["last_complete"]=db.execute("SELECT MAX(until_time) FROM batches").fetchone()[0]
            else:
                added=[]
                if a.cmd in ("add","finish"):
                    payload=json.loads(sys.stdin.read() if a.file=="-" else Path(a.file).read_text(encoding="utf-8-sig"))
                    window=payload["window"] if a.cmd=="finish" else None
                    if a.cmd=="finish":
                        required(isinstance(window,dict) and window,"需要完整的扫描记录")
                    added=record(db,config,payload["items"],window=window)
                elif a.cmd!="render":
                    decide(db,a.uid,a.cmd)
                obj={"added":added,**render(db,a.root)}
            print(json.dumps(obj,ensure_ascii=False))
        return 0
    except (ValueError,KeyError,TypeError,AttributeError,sqlite3.Error,OSError) as exc:
        print("知识库处理失败："+(str(exc) if isinstance(exc,ValueError) and type(exc)==ValueError else type(exc).__name__),file=sys.stderr)
        return 1
