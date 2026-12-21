"""Manual review inbox. Read synchronized decisions without mutating the pages."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4

from .review_config import BINDINGS

ROOT = Path(__file__).resolve().parents[2] / "runtime"
PAGES = {
    "jobs": ("岗位投递_审核同步.json", "job-review/1", "psm-jobs-v1"),
    "winter": ("寒假实习_审核同步.json", "winter-review/1", BINDINGS["winter_batch"]),
    "phd": ("申博审核_本机同步.json", BINDINGS["phd_version"], "full"),
}
FIELDS = {"state": "待审核", "txt": "", "materials": ""}
PHD_FIELDS = {"stage": "待审核", "contentReview": "待审核", "note": "", "star": False,
              "contact": False, "contactAt": "", "follow": "", "revisit": False,
              "subject": "", "body": "", "recheck": False}
SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions(
 seq INTEGER PRIMARY KEY, page TEXT NOT NULL, item TEXT NOT NULL,
 fields TEXT NOT NULL, ticket TEXT UNIQUE NOT NULL, status TEXT NOT NULL,
 started TEXT NOT NULL, finished TEXT, result TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_claim ON decisions(page,item) WHERE status='running';
CREATE INDEX IF NOT EXISTS decision_idx ON decisions(page,item,seq);
"""


def read_page(root, page):
    path = root / PAGES[page][0]
    if path.is_symlink() or path.stat().st_size > 8_000_000:
        raise ValueError("同步文件路径或大小异常")
    return parse_page(page, json.loads(path.read_text("utf-8-sig")))


def parse_page(page, data):
    _, version, batch = PAGES[page]
    phd = page == "phd"
    keys = ("version", "kind", "review") if phd else ("format", "batch", "reviews")
    if (not isinstance(data, dict) or (data.get(keys[0]), data.get(keys[1])) != (version, batch)
            or not isinstance(data.get(keys[2]), list) or phd and data.get("choiceModel") != 2):
        raise ValueError("页面或版本不符")
    rows = {}
    defaults = PHD_FIELDS if phd else FIELDS
    for row in data[keys[2]]:
        ident = row.get("id") if isinstance(row, dict) else None
        if (not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,90}", ident)
                or ident in rows or page == "jobs" and not re.fullmatch(r"JOB\d+", ident)):
            raise ValueError("编号缺失、重复或来源不符")
        required = ("stage", "contentReview", "note") if phd else ("state", "txt")
        if not all(k in row for k in required):
            raise ValueError("审核字段不完整")
        values = {}
        for k, default in defaults.items():
            value = row.get(k, default)
            if type(value) is not type(default):
                raise ValueError("审核字段类型异常")
            values[k] = value.replace("\r\n", "\n").replace("\r", "\n") if isinstance(value, str) else value
        rows[ident] = values
    explicit_materials = {r["id"] for r in data[keys[2]] if "materials" in r}
    return data.get("updated") or data.get("created"), rows, explicit_materials


def fingerprint(values):
    # Store decisions and field digests only. Free text stays in the source mirror.
    return {k: (sha256(v.encode()).hexdigest() if k in ("txt","note","body","subject") else v)
            for k,v in values.items()}


def scan(db, root, pages, now, action, ids=(), *, snapshot=None):
    report = {}
    for page in pages:
        try:
            stamp, rows, explicit_materials = (read_page(root, page) if snapshot is None
                                               else parse_page(page, snapshot))
        except (ValueError, OSError) as exc:
            report[page] = {"error": type(exc).__name__, "pending": []}
            continue
        latest = {}
        for row in db.execute("""SELECT * FROM decisions WHERE page=?
                AND status IN ('done','waiting','running') ORDER BY seq""", (page,)):
            latest[row["item"]] = row
        result = {"updated": stamp, "count": len(rows), "pending": [], "running": [],
                  "waiting": {}, "missing": sorted(latest.keys() - rows.keys())}
        report[page] = result
        for ident, values in rows.items():
            if ids and ident not in ids:
                continue
            prior = latest.get(ident)
            fields = fingerprint(values)
            before = json.loads(prior["fields"]) if prior else fingerprint(PHD_FIELDS if page == "phd" else FIELDS)
            changed = [k for k in fields if fields[k] != before.get(k)]
            if prior and prior["status"] == "running":
                result["running"].append({"id": ident, "since": prior["started"], "changed":changed})
                continue
            retry = action == "retry"
            if retry and (not prior or prior["status"] != "waiting" or changed):
                continue
            if not changed and not retry:
                if prior and prior["status"] == "waiting":
                    result["waiting"][ident] = prior["result"]
                continue
            entry = {"id":ident, "kind":"modified" if prior else "new", "changed":changed,
                     "values":{k:v for k,v in values.items() if k not in ("subject","body")}}
            if prior:
                entry["before"] = {k:before.get(k) for k in changed if k not in ("txt","note","subject","body")}
            if retry:
                entry.update(kind="retry", remaining=prior["result"])
            if page != "phd" and "materials" in changed:
                entry["material_field_present"] = ident in explicit_materials
            if action in ("claim","retry"):
                ticket = uuid4().hex
                db.execute("""INSERT INTO decisions(page,item,fields,ticket,status,started)
                              VALUES(?,?,?,?,'running',?)""",
                           (page, ident, json.dumps(fields,ensure_ascii=False),ticket,now))
                entry["ticket"] = ticket
            result["pending"].append(entry)
    return report


def page_progress(root, page, snapshot):
    """Read-only projection for one authenticated page and one exact mirror revision."""
    path = root / "review-progress.sqlite3"
    if path.is_symlink() or not path.is_file():
        raise ValueError("进度库不可用")
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        report = scan(db, root, [page], None, "pending", snapshot=snapshot)[page]
    if "error" in report:
        raise ValueError("同步记录不完整")
    # The client already has the snapshot. Never return tickets, free text or results.
    return dict(pending=[{k: v for k, v in item.items() if k in ("id","changed","before","kind")}
                         for item in report["pending"]],
                running=[row["id"] for row in report["running"]],
                waiting=list(report["waiting"]), missing=report["missing"])


def finish(db, root, tickets, status, result, now):
    if not result or len(result)>240 or re.search(r"@|1[3-9]\d{9}|https?://",result):
        raise ValueError("请提供脱敏处理摘要或本机编号")
    pages = {}
    records = []
    for ticket in tickets:
        row = db.execute("SELECT * FROM decisions WHERE ticket=? AND status='running'",(ticket,)).fetchone()
        if not row:
            raise ValueError("无此领取记录或已处理")
        page, item = row["page"], row["item"]
        outcome = status
        if status != "released":
            if page not in pages:
                pages[page] = read_page(root,page)[1]
            value = pages[page].get(item)
            if value is None or fingerprint(value) != json.loads(row["fields"]):
                outcome = "superseded"
        db.execute("UPDATE decisions SET status=?,finished=?,result=? WHERE ticket=?",
                   (outcome,now,result,ticket))
        records.append({"page":page,"id":item,"status":outcome})
    return records


def run(root, action, page=None, ids=(), tickets=(), status="done", result=""):
    root = root.absolute()
    if root.resolve()!=root:
        raise ValueError("请核对本机运行目录")
    path=root/"review-progress.sqlite3"
    if path.is_symlink():
        raise ValueError("进度库不能是符号链接")
    with closing(sqlite3.connect(path,timeout=10)) as db, db:
        db.row_factory=sqlite3.Row
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        now=datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
        if action=="history":
            return [dict(row) for row in db.execute("""SELECT page,item,status,started,finished,result,
                    CASE WHEN status='running' THEN ticket END AS ticket FROM decisions
                    WHERE (? IS NULL OR page=?) ORDER BY seq DESC""",(page,page))
                    if not ids or row["item"] in ids]
        if action=="finish":
            if status not in ("done","waiting","released") or not tickets:
                raise ValueError("需要指定处理结果及领取号")
            return finish(db,root,tickets,status,result,now)
        if action=="retry" and not (ids and page):
            raise ValueError("续办须明确指定页面和编号")
        if action not in ("pending","claim","retry") or ids and not page:
            raise ValueError("按编号筛选时须指定页面")
        return scan(db,root,[page] if page else PAGES,now,action,ids)


def main(argv=None):
    parser=argparse.ArgumentParser(description="按页面和编号核对最新审核意见，仅手动交接时运行")
    commands=parser.add_subparsers(dest="action",required=True)
    for name in ("pending","claim","history","retry"):
        cmd=commands.add_parser(name)
        cmd.add_argument("--page",choices=PAGES)
        cmd.add_argument("--ids",nargs="+")
    closing_cmd=commands.add_parser("finish")
    closing_cmd.add_argument("tickets",nargs="+")
    closing_cmd.add_argument("--status",choices=["done","waiting","released"],required=True)
    closing_cmd.add_argument("--result",required=True)
    try:
        report=run(ROOT,**vars(parser.parse_args(argv)))
        print(json.dumps(report,ensure_ascii=False))
        if isinstance(report,dict) and any(x.get("error") for x in report.values()):
            return 2
        return 0
    except (OSError,ValueError,sqlite3.Error) as exc:
        print(str(exc) if type(exc) is ValueError else type(exc).__name__,file=sys.stderr)
        return 1
