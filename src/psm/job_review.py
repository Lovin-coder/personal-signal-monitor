"""Build an offline desktop job shortlist from the public ledger. No delivery access."""
import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile

from . import signals
from .job_mail import MATERIALS, prepare_packets
from .signals import field, require
from .winter_review import public_link

TASKS = {"sichuan_talent_introduction": "SC", "state_owned_recruitment": "SOE",
         "high_match_job_scan": "FIT"}
PAGE = Path("runtime/岗位投递审核.html")
START = '<script type="application/json" id="job-data">'
FIELDS = {"entry", "entry_kind", "entry_source", "official_reference",
          "method", "fit", "conditions", "priority", "verify"}
DETAIL_FIELDS = {
    "job_code", "role_name", "employment", "headcount", "duties", "degree", "major", "graduation",
    "requirements", "assessment", "availability", "application_period", "materials",
    "pay", "evidence", "history_notice", "history_report", "history_context",
    "exam_reports", "practice", "competition", "choice_limit", "results_url", "offer_url",
}


def metadata(data):
    require(isinstance(data, dict) and data.keys() <= FIELDS, "岗位审核字段不支持")
    extra = {k: field(data, k) for k in sorted(data) if data[k]}
    for name in ("entry", "entry_source", "official_reference"):
        if name in extra:
            extra[name] = public_link(extra[name])
            require(extra[name], "须提供公开的报名链接或办理依据")
    if "entry_kind" in extra:
        require(extra["entry_kind"] in ("direct", "instructions"), "不支持的报名入口类型")
        require("entry" in extra, "已核实的入口类型需提供公开链接")
        if extra["entry_kind"] == "instructions":
            require("method" in extra, "投递说明需注明公开办理步骤")
    if "entry_source" in extra:
        require("entry" in extra, "待核线索的来源请填写在岗位证据中")
    if "priority" in extra:
        require(extra["priority"] in ("P0", "P1", "P2"), "优先级无效")
    return extra


def detail_fields(data):
    require(isinstance(data, dict) and data.keys() <= DETAIL_FIELDS, "岗位详情字段不支持")
    result = {k: field(data, k) for k in sorted(data) if data[k]}
    for name in ("history_notice", "history_report", "history_context", "results_url", "offer_url"):
        if name in result:
            result[name] = public_link(result[name])
            require(result[name], "往届来源须为公开链接")
    return result


def scan_details(scan):
    if scan is None:
        return {}
    require(isinstance(scan, dict) and scan.get("task") in TASKS, "只接受三类岗位扫描")
    result = {}
    for raw in scan.get("items", []):
        if raw.get("kind") != "job" or not ({"review", "details"} & raw.keys()):
            continue
        item = signals.normalize(raw, scan["task"])
        fp = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
        fields = result.setdefault(fp, {})
        if "review" in raw:
            fields["extra"] = metadata(raw["review"])
        if "details" in raw:
            fields.setdefault("details", {}).update(detail_fields(raw["details"]))
    return result


def collect(db, prior, scan):
    supplied = scan_details(scan)
    # The first evidence number stays stable even for a job first seen after expiry.
    rows = db.execute("""
        WITH scope AS (
          SELECT e.object_id, group_concat(DISTINCT r.task) AS tasks,
                 min(e.id) AS first_id, min(e.first_seen) AS seen
          FROM hits h JOIN runs r ON r.id=h.run_id JOIN evidence e ON e.id=h.evidence_id
          WHERE e.kind='job' AND r.task IN (?,?,?) GROUP BY e.object_id
        )
        SELECT e.key,e.title,e.url,e.summary,e.source,e.published_at,e.first_seen,
               e.fingerprint,c.valid_until,c.revision,s.tasks,s.first_id,s.seen,
               (SELECT a.id FROM alerts a WHERE a.evidence_id=e.id ORDER BY a.id DESC LIMIT 1) AS alert,
               (SELECT r.task FROM runs r WHERE r.id=e.first_run) AS origin
        FROM scope s JOIN current c USING(object_id) JOIN evidence e ON e.id=c.selected
        WHERE e.kind='job' ORDER BY s.first_id
    """, tuple(TASKS))
    jobs = []
    for r in rows:
        fp = r["fingerprint"]
        previous, current = prior.get(fp, {}), supplied.get(fp, {})
        extra = metadata(current.get("extra", previous.get("extra", {})))
        details = detail_fields({**previous.get("details", {}), **current.get("details", {})})
        source = public_link(r["url"])
        org, batch, city, role = (r["key"].split("/", 3) + [""] * 3)[:4]
        tasks = [code for task, code in TASKS.items() if task in r["tasks"].split(",")]
        alert = ("PSM" + TASKS[r["origin"]] + str(r["alert"])
                 if r["alert"] and r["origin"] in TASKS else "")
        job = dict(idx="JOB" + str(r["first_id"]), key=r["key"], org=org, batch=batch,
                   loc=city, role=role, name=org + " · " + r["title"], title=r["title"],
                   tasks=tasks, alert=alert, summary=r["summary"], official=r["source"]=="official",
                   url=source, locator="" if source else r["url"], published=r["published_at"],
                   due=r["valid_until"], seen=r["seen"], updated=r["first_seen"],
                   revision=r["revision"], fp=fp, extra=extra)
        if details:
            job["details"] = details
        jobs.append(job)
    return jobs


def asset(name):
    return Path(__file__).with_name(name).read_text(encoding="utf-8")


def sync(page, db_path, scan=None, check=False):
    if check:
        return render_page(page, db_path, scan, check=True)
    page.parent.mkdir(parents=True, exist_ok=True)
    # Serialize snapshots as well as replacements. A second writer must read
    # the first writer's review fields before incorporating its own scan.
    lock_path = page.with_suffix(".sync.sqlite3")
    with closing(sqlite3.connect(lock_path, timeout=10)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        return render_page(page, db_path, scan, check=False)


def render_page(page, db_path, scan, check):
    require(not page.is_symlink(), "审核页不能是符号链接")
    original = page.read_bytes() if page.exists() else None
    old = []
    if original is not None:
        text = original.decode("utf-8")
        require(text.count(START) == 1 and text.endswith("</html>\n"), "无法识别原审核页，未覆盖")
        old = json.loads(text.split(START)[1].split("</script>", 1)[0])
    prior = {r["fp"]: {"extra": r["extra"], "details": r.get("details", {})} for r in old}
    with closing(sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if (not check and isinstance(scan,dict) and
                str(scan.get("task","")).strip() in TASKS):
            from .scan_guard import receipt_matches
            require(receipt_matches(db,field(scan,"task",True),scan=scan),
                    "审核页未改动。请核对本轮入账回执并使用同一份扫描文件")
        jobs = collect(db, prior, scan)
    before = {r["idx"]: r for r in old}
    after = {r["idx"]: r for r in jobs}
    require(len(before) == len(old) and len(after) == len(jobs)
            and all(after.get(k, {}).get("key") == v["key"] for k, v in before.items()),
            "历史岗位缺失或编号冲突，未覆盖原页")
    data = json.dumps(jobs, ensure_ascii=False, sort_keys=True, separators=(",", ":")).replace("<", "\\u003c")
    packets, issues = prepare_packets(page, jobs)
    guides = {}
    guide_path = page.with_name("岗位备考与材料索引.json")
    if guide_path.is_file():
        entries = json.loads(guide_path.read_text("utf-8-sig"))
        for job in jobs:
            item = entries.get(job["idx"])
            if not item or item.get("fp") != job["fp"]:
                continue
            filename = item["file"]
            if Path(filename).name != filename or not filename.endswith(".html"):
                raise ValueError("本机材料说明须位于审核页同目录")
            if page.with_name(filename).is_file():
                guides[job["idx"]] = {"file": filename, "label": item["label"]}
    private_data = json.dumps({"packets": packets, "issues": issues, "guides": guides,
                               "materialsUri": MATERIALS.as_uri() + "/"}, ensure_ascii=False,
                              sort_keys=True).replace("<", "\\u003c")
    scripts = "\n".join(asset(name) for name in ("review-panel.js", "handoff.js", "jobs.js", "jobs-actions.js"))
    html = (asset("jobs.html.in").replace("/*SCRIPTS*/", scripts)
            .replace("<!--MAIL-DATA-->", '<script type="application/json" id="job-mail">'+private_data+'</script>'))
    new = (html.replace("<!--DATA-->", START+data+"</script>").rstrip()+"\n").encode("utf-8")
    now = signals.timestamp()
    result = dict(total=len(jobs), tasks=dict(Counter(t for r in jobs for t in r["tasks"])),
                  mail_ready=len(packets), mail_needs_review=list(issues),
                  expired=sum(bool(r["due"] and r["due"] <= now) for r in jobs),
                  added=[k for k in after if k not in before],
                  updated=[k for k in after if k in before and after[k] != before[k]],
                  changed=new != original, page=str(page.resolve()))
    if result["changed"] and not check:
        f = NamedTemporaryFile(dir=page.parent, delete=False)
        tmp = Path(f.name)
        try:
            with f:
                f.write(new)
            require((page.read_bytes() if page.exists() else None) == original,
                    "审核页被其他任务更新，请重跑本轮同步")
            os.replace(tmp, page)
        finally:
            tmp.unlink(missing_ok=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="同步本机岗位审核页，仅使用公开岗位")
    parser.add_argument("--scan", type=Path, help="已入账的本轮扫描 JSON")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        scan = json.loads(args.scan.read_text(encoding="utf-8-sig")) if args.scan else None
        result = sync(PAGE, Path("runtime/signals.sqlite3"), scan, args.check)
        print(json.dumps(result, ensure_ascii=False))
        return 2 if args.check and result["changed"] else 0
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        return 1
