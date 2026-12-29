"""Offline ledger of *public* observations. No account access, network or sending.

PYTHONPATH=src python -m psm.signals --db runtime/signals.sqlite3 ingest scan.json
One scan: {"task":"bank_and_cmb_internship","status":"ok","items":[
  {"kind":"progress","key":"bank/2027/tech/medical","title":"同岗有人收到体检",
   "url":"https://example.org/note/1","comment_id":"c3","source":"report"}]}

Supply one stable key per object/event including branch, city, intake and round.
Do not put dates that can change or scanner IDs into it. 'change' is an optional
material revision label, not a new summary every time. Only submit relevant,
redacted observations. Source authority and relevance are caller assertions.
"""
import argparse
import datetime as dt
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

CST = dt.timezone(dt.timedelta(hours=8))
TASKS = {
    "bank_and_cmb_internship": {"progress", "job"},
    "hainan666": {"redemption", "sale"},
    "state_owned_recruitment": {"job", "progress"},
    "high_match_job_scan": {"job"},
    "sichuan_talent_introduction": {"job", "progress"},
    "winter_internship": {"internship"},
    "phd_admissions": {"phd"},
}
SCOPE = {
    "progress": "公开进度，不代表本人状态",
    "job": "公开岗位，个人资格需另核实",
    "redemption": "持卡兑换，个人余票需在应用内核实",
    "sale": "售卡信息，不触发兑换提醒",
    "internship": "实习线索，空缺、到岗条件与联系渠道需核实",
    "phd": "博士招生线索，资格、名额和导师意向需另核实",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
 id INTEGER PRIMARY KEY, task TEXT NOT NULL, at TEXT NOT NULL,
 status TEXT NOT NULL, result TEXT, error TEXT, new_items INTEGER, alerts INTEGER);
CREATE TABLE IF NOT EXISTS evidence(
 id INTEGER PRIMARY KEY, object_id TEXT NOT NULL, kind TEXT, key TEXT,
 title TEXT, summary TEXT, url TEXT, comment_id TEXT, source TEXT,
 published_at TEXT, deadline TEXT, change TEXT, first_seen TEXT, first_run INTEGER REFERENCES runs(id),
 fingerprint TEXT NOT NULL UNIQUE);
CREATE INDEX IF NOT EXISTS evidence_object ON evidence(object_id);
CREATE TABLE IF NOT EXISTS hits(
 run_id INTEGER REFERENCES runs(id), evidence_id INTEGER REFERENCES evidence(id),
 PRIMARY KEY(run_id,evidence_id));
CREATE TABLE IF NOT EXISTS watch_receipts(
 ticket TEXT, task TEXT NOT NULL, note_id TEXT NOT NULL, object_id TEXT NOT NULL,
 run_id INTEGER NOT NULL REFERENCES runs(id), PRIMARY KEY(ticket,object_id));
CREATE TABLE IF NOT EXISTS current(
 object_id TEXT PRIMARY KEY, selected INTEGER REFERENCES evidence(id), valid_until TEXT, revision TEXT);
CREATE TABLE IF NOT EXISTS alerts(
 id INTEGER PRIMARY KEY, object_id TEXT, evidence_id INTEGER REFERENCES evidence(id),
 reason TEXT, state TEXT, updated_at TEXT, receipt TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending ON alerts(object_id) WHERE state='pending';
CREATE TABLE IF NOT EXISTS suppressions(
 alert_id INTEGER PRIMARY KEY REFERENCES alerts(id),
 basis TEXT NOT NULL CHECK(basis IN ('cloud','local','baseline')), reference TEXT NOT NULL);
"""

def require(ok, message):
    if not ok:
        raise ValueError(message)

def timestamp(value=None, *, deadline=False):
    if value is None:
        return dt.datetime.now(CST).isoformat(timespec="seconds")
    require(isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ]|$)",value),
            "日期需为 ISO 日期或时间")
    if deadline and len(value)==10:
        value += "T23:59:59"
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=CST)
    return stamp.astimezone(CST).isoformat(timespec="seconds")

def field(obj, name, required=False):
    value = obj.get(name,"")
    require(isinstance(value,str) and len(value)<=2048, f"无效字段 {name}")
    value = value.strip()
    require(value or not required, f"缺少字段 {name}")
    decoded = unquote(value)
    require(not re.search(r"[\x00-\x1f]|@|(?<![a-z0-9])1[3-9]\d{9}(?![a-z0-9])"
                          r"|(?:token|password|sessionid|signature|secret|api_key|cookie|authorization)\s*[:=]",
                          decoded, re.I), "只接受脱敏的公开文字和无凭据链接")
    return value

def public_url(value):
    p = urlsplit(value)
    require(p.scheme in ("https","http") and p.hostname and "." in p.hostname
            and not p.username and not p.password and not re.search(r"[\s\\]",value)
            and not p.hostname.endswith((".local",".localhost")), "需可定位的公开 HTTP(S) 来源")
    try:
        addr = ipaddress.ip_address(p.hostname)
    except ValueError:
        pass
    else:
        require(addr.is_global, "不支持本机和局域网地址")
    query = [(k,v) for k,v in parse_qsl(p.query,keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in {"gclid","fbclid"}]
    return urlunsplit((p.scheme,p.netloc.lower(),p.path or "/",urlencode(query),p.fragment))

def normalize(item, task):
    require(isinstance(item,dict), "每条观察须为 JSON 对象")
    kind = field(item,"kind",True)
    require(kind in TASKS[task], "该任务不支持此类观察")
    key = unicodedata.normalize("NFKC",field(item,"key",True)).strip()
    source = field(item,"source") or "report"
    require(source in {"official","report"}, "source 应为 official 或 report")
    if "clear_deadline" in item:
        require(item["clear_deadline"] is True and task=="sichuan_talent_introduction"
                and kind=="job" and source=="official" and not item.get("deadline")
                and field(item,"change") and isinstance(item.get("details"),dict)
                and item["details"].get("application_period")=="额满即止",
                "仅经核实的四川岗位期限更正可撤销原截止")
    # A post may be locatable by platform, title and date even without a public URL.
    link=field(item,"url")
    locator=field(item,"locator")
    if not link:
        require(source=="report" and len(locator)>=8 and "://" not in locator,
                "无链接时须提供可定位的平台、原题与日期，只作为待核实线索")
    return dict(object_id=f"{kind}:{key}", kind=kind, key=key, source=source,
                title=field(item,"title",True), summary=field(item,"summary"),
                url=public_url(link) if link else "线索出处："+locator, comment_id=field(item,"comment_id"),
                published_at=timestamp(item["published_at"]) if item.get("published_at") else None,
                deadline=timestamp(item["deadline"],deadline=True) if item.get("deadline") else None,
                change=field(item,"change"))

def observe(db, run_id, item, now, *, clear_deadline=False):
    """Preserve evidence even when it cannot advance the current public view."""
    obj = item["object_id"]
    digest = hashlib.sha256(json.dumps(item,sort_keys=True).encode()).hexdigest()
    exists = db.execute("SELECT id FROM evidence WHERE fingerprint=?", (digest,)).fetchone()
    if exists:
        db.execute("INSERT OR IGNORE INTO hits VALUES (?,?)",(run_id,exists[0]))
        return 0
    old = db.execute("SELECT e.*,c.valid_until,c.revision FROM current c JOIN evidence e ON c.selected=e.id "
                     "WHERE c.object_id=?", (obj,)).fetchone()
    cursor = db.execute("""INSERT INTO evidence(object_id,kind,key,title,summary,url,comment_id,
        source,published_at,deadline,change,first_seen,first_run,fingerprint)
        VALUES (:object_id,:kind,:key,:title,:summary,:url,:comment_id,:source,:published_at,
                :deadline,:change,:first_seen,:first_run,:fingerprint)""",dict(item,first_seen=now,first_run=run_id,fingerprint=digest))
    eid = cursor.lastrowid
    db.execute("INSERT INTO hits VALUES (?,?)",(run_id,eid))

    reason = "首次线索"
    due = item["deadline"]
    if old:
        if old["source"]=="official" and item["source"]!="official":
            # An announcement does not disprove a *different* candidate report.
            # Avoid mutating the confirmed fact. Use a distinct event key for the new lead.
            return 1
        upgraded = old["source"]!="official" and item["source"]=="official"
        if not upgraded and old["published_at"] and item["published_at"] and item["published_at"]<old["published_at"]:
            return 1
        if upgraded:
            reason = "官方升级"
        elif (due and due!=old["valid_until"]) or (clear_deadline and old["valid_until"]):
            reason = "截止变化"
        elif item["change"] and item["change"]!=old["revision"]:
            reason = "实质更新"
        elif item["comment_id"]:
            prev = db.execute("""SELECT summary,title FROM evidence WHERE object_id=? AND url=?
                AND comment_id=? AND id<? ORDER BY id DESC LIMIT 1""",
                (obj,item["url"],item["comment_id"],eid)).fetchone()
            if prev and (prev["summary"] or prev["title"]) == (item["summary"] or item["title"]):
                return 1
            reason = "评论修订" if prev else "新增评论"
        else:
            return 1
        if not clear_deadline:
            due = due or old["valid_until"]

    revision = item["change"] or (old["revision"] if old else "")
    db.execute("INSERT OR REPLACE INTO current VALUES (?,?,?,?)",(obj,eid,due,revision))
    db.execute("UPDATE alerts SET state='superseded',updated_at=? WHERE object_id=? AND state='pending'",
               (now,obj))
    if item["kind"]=="sale" or (due and due<=now):
        return 1
    db.execute("""INSERT INTO alerts(object_id,evidence_id,reason,state,updated_at)
                  VALUES (?,?,?,'pending',?)""",(obj,eid,reason,now))
    return 1

def ingest(db, scan, now, *, run=None, replay_time=False):
    """Check the write authority here so library and CLI callers share the same gate."""
    from . import scan_guard
    require(isinstance(scan,dict), "需要一次扫描记录")
    task = field(scan,"task",True)
    folder = scan_guard.location(db, task)
    if folder is None:
        require(run is None, "该台账或任务没有匹配的定时许可")
        if not db.in_transaction and db.isolation_level is not None:
            db.execute("BEGIN IMMEDIATE")
        return _record_scan(db,scan,now)
    require(not replay_time, "正式定时任务不接受 --at 回放时间")
    return scan_guard.write_once(db,folder,task,run,scan,_record_scan)


def _record_scan(db, scan, now):
    task, status = field(scan,"task",True), field(scan,"status",True)
    require(task in TASKS, "未知任务")
    require(status in {"ok","partial","failed"}, "status 应为 ok、partial 或 failed")
    items = scan.get("items",[] if status=="failed" else None)
    require(isinstance(items,list), "items 应为数组")
    error = field(scan,"error")
    require(not (error and status=="ok"), "来源异常不能标为 ok")
    require(not(status=="failed" and items), "有结果但覆盖不足应标为 partial")
    run = db.execute("INSERT INTO runs(task,at,status,error) VALUES (?,?,?,?)",
                     (task,now,status,error)).lastrowid
    added = 0
    for raw in items:
        item = normalize(raw,task)
        if "watch_ticket" in raw:
            ticket = raw["watch_ticket"]
            require(isinstance(ticket,str) and re.fullmatch("[a-f0-9]{32}",ticket), "复查编号无效")
            match = re.fullmatch(r"https://(?:www\.)?xiaohongshu\.com/explore/([0-9a-f]{24})",item["url"])
            require(task in ("bank_and_cmb_internship","winter_internship") and match,
                    "复查入账需使用原笔记公开链接")
            ref = db.execute("SELECT * FROM watch_receipts WHERE ticket=? LIMIT 1",(ticket,)).fetchone()
            if ref:
                require(ref["task"]==task and ref["note_id"]==match[1], "复查来源不一致")
                prior=db.execute("SELECT run_id FROM watch_receipts WHERE ticket=? AND object_id=?",
                                 (ticket,item["object_id"])).fetchone()
                if prior:
                    # A replay after a crash must not manufacture another alert from reworded text.
                    db.execute("""INSERT OR IGNORE INTO hits SELECT ?,h.evidence_id FROM hits h
                               JOIN evidence e ON e.id=h.evidence_id WHERE h.run_id=? AND e.object_id=?""",
                               (run,prior[0],item["object_id"]))
                    continue
            db.execute("INSERT INTO watch_receipts VALUES(?,?,?,?,?)",
                       (ticket,task,match[1],item["object_id"],run))
        added += observe(db,run,item,now,clear_deadline=raw.get("clear_deadline",False))
    alerts = db.execute("""SELECT COUNT(*) FROM alerts a JOIN evidence e ON e.id=a.evidence_id
                           WHERE e.first_run=? AND a.state='pending'""", (run,)).fetchone()[0]
    result = {"failed":"failed","partial":"partial_success"}.get(status,"new_evidence" if added else "no_update")
    db.execute("UPDATE runs SET result=?,new_items=?,alerts=? WHERE id=?",(result,added,alerts,run))
    return {"run_id":run,"result":result,"new_items":added,"alerts":alerts}

def records(db, action, now):
    if action=="runs":
        return [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY id DESC")]
    if action=="history":
        return [dict(row) for row in db.execute("SELECT * FROM evidence ORDER BY id DESC")]
    if action=="deliveries":
        rows = db.execute("""SELECT a.*,s.basis,s.reference FROM alerts a
            LEFT JOIN suppressions s ON s.alert_id=a.id ORDER BY a.id DESC""")
        return [dict(row) for row in rows]
    select = "a.id AS alert_id,a.reason," if action=="pending" else ""
    join = "JOIN alerts a ON a.evidence_id=e.id AND a.state='pending'" if action=="pending" else ""
    rows = db.execute(f"""SELECT {select} e.id AS evidence_id,e.kind,e.key,e.title,e.summary,
        e.url,e.comment_id,e.source,e.published_at,e.first_seen,c.valid_until AS deadline,c.revision,
        (SELECT group_concat(DISTINCT r.task) FROM hits h JOIN runs r ON h.run_id=r.id
         JOIN evidence x ON x.id=h.evidence_id WHERE x.object_id=c.object_id) AS tasks
        FROM current c JOIN evidence e ON c.selected=e.id {join}
        ORDER BY c.valid_until IS NULL,c.valid_until,e.source='official' DESC,e.id DESC""")
    output = []
    for row in rows:
        obj = dict(row)
        obj["tasks"] = sorted(obj["tasks"].split(","))
        obj["scope"] = SCOPE[obj["kind"]]
        obj["confidence"] = "官方" if obj["source"]=="official" else "待核实"
        obj["expired"] = bool(obj["deadline"] and obj["deadline"]<=now)
        if action!="pending" or not obj["expired"]:
            output.append(obj)
    return output

def delivery(db, action, alert_id, receipt, now):
    row = db.execute("""SELECT a.*,c.selected,c.valid_until FROM alerts a
        JOIN current c USING(object_id) WHERE a.id=?""",(alert_id,)).fetchone()
    require(row, "找不到提醒编号")
    if action=="claim":
        require(row["state"]=="pending" and row["selected"]==row["evidence_id"], "已占用或已失效")
        require(not row["valid_until"] or row["valid_until"]>now, "已截止")
        state = "claimed"
    elif action=="uncertain":
        require(row["state"] in ("claimed","uncertain"), "请核对当前状态")
        state = "uncertain"
    else:
        receipt = field({"receipt":receipt},"receipt",True)
        require(row["state"] in ("claimed","uncertain") or
                (row["state"]=="acknowledged" and row["receipt"]==receipt), "请先占用或核对既有回执")
        state = "acknowledged"
    if row["state"]!=state:
        db.execute("UPDATE alerts SET state=?,receipt=?,updated_at=? WHERE id=?",
                   (state,receipt,now,alert_id))
    return {"alert_id":alert_id,"state":state}

def suppress(db, alert_id, basis, reference, now):
    """Record verified prior coverage of this revision, never a delivery receipt."""
    require(basis in ("cloud","local","baseline"), "未知去重依据")
    reference = field({"reference":reference}, "reference", True)
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}", reference),
            "仅接受 1–96 位脱敏编号，勿使用原文或链接")
    result = db.execute("""UPDATE alerts SET state='suppressed', updated_at=?
        WHERE id=? AND state='pending' AND receipt IS NULL
        AND EXISTS (SELECT 1 FROM current c WHERE c.object_id=alerts.object_id
            AND c.selected=alerts.evidence_id AND (c.valid_until IS NULL OR c.valid_until>?))""",
        (now, alert_id, now))
    require(result.rowcount==1, "只可对当前有效、未占用且无回执的待发提醒去重")
    db.execute("INSERT INTO suppressions(alert_id,basis,reference) VALUES (?,?,?)",
               (alert_id, basis, reference))
    return {"alert_id":alert_id, "state":"suppressed", "basis":basis, "reference":reference}

def main(argv=None):
    parser = argparse.ArgumentParser(description="本地公开线索台账。只记录，不发送。")
    parser.add_argument("--db", type=Path, default=Path("runtime/signals.sqlite3"))
    parser.add_argument("--at", help="离线回放时间，默认当前北京时间")
    cmds = parser.add_subparsers(dest="action",required=True)
    ingest_cmd = cmds.add_parser("ingest")
    ingest_cmd.add_argument("file",help="UTF-8 JSON 文件，- 表示标准输入")
    ingest_cmd.add_argument("--run",help="受管入账须用本次 begin 返回的运行号")
    for name in ("pending","list","runs","history","deliveries"):
        report=cmds.add_parser(name)
        if name in ("pending","list"):
            report.add_argument("--task",choices=sorted(TASKS))
    for name in ("claim","uncertain","ack"):
        sub = cmds.add_parser(name)
        sub.add_argument("id",type=int)
        if name=="ack":
            sub.add_argument("--receipt",required=True)
    skip = cmds.add_parser("suppress",help="已核实其他记录覆盖此提醒，保留去重依据，不记为已发")
    skip.add_argument("id",type=int)
    skip.add_argument("--basis",required=True,choices=("cloud","local","baseline"))
    skip.add_argument("--reference",required=True,help="脱敏的运行 ID、PSM 提醒编号或基线编号")
    args = parser.parse_args(argv)
    try:
        now = timestamp(args.at)
        if args.action=="ingest":
            raw = sys.stdin.read() if args.file=="-" else Path(args.file).read_text(encoding="utf-8-sig")
            scan = json.loads(raw.lstrip("\ufeff"))
        args.db.parent.mkdir(parents=True,exist_ok=True)
        db = sqlite3.connect(args.db,timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(SCHEMA)
            with db:
                if args.action=="ingest":
                    result = ingest(db,scan,now,run=args.run,replay_time=args.at is not None)
                elif args.action in ("claim","ack","uncertain","suppress"):
                    db.execute("BEGIN IMMEDIATE")
                    if args.action=="suppress":
                        result = suppress(db,args.id,args.basis,args.reference,now)
                    else:
                        result = delivery(db,args.action,args.id,getattr(args,"receipt",None),now)
                else:
                    result = records(db,args.action,now)
                    if getattr(args,"task",None):
                        result = [r for r in result if args.task in r["tasks"]]
        finally:
            db.close()
        print(json.dumps(result,ensure_ascii=False))
        return 0
    except (OSError,sqlite3.Error,ValueError,OverflowError) as exc:
        print(json.dumps({"error":str(exc) if type(exc) is ValueError else type(exc).__name__},
                         ensure_ascii=False),file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
