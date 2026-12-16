"""Sync the local winter review page from the public ledger. No network or mail."""
import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit

from . import signals
from .signals import require, field

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/local.winter.json"
PROFILE_FIELDS = {"heading", "greeting", "subjectSuffix", "emailClosing", "dmClosing"}
DB = ROOT / "runtime/signals.sqlite3"
START = '<script type="application/json" id="winter-psm">'
END = '<!-- /winter-psm -->'
TASK = "winter_internship"
CHANNELS = {"platform": "平台投递", "official": "官网投递", "email": "邮件投递",
            "dm": "私信咨询", "verify": "入口待核"}
PLATFORMS = {"shixiseng.com": "实习僧", "nowcoder.com": "牛客", "zhipin.com": "BOSS直聘",
             "zhaopin.com": "智联招聘", "51job.com": "前程无忧"}
LABELS = {**PLATFORMS, "xiaohongshu.com": "小红书"}
META = {"channel", "entry", "method", "author", "post", "resume", "fit", "conditions", "pay",
        "mode", "program", "team", "proof"}


def domain(link, labels):
    host = urlsplit(link).hostname or ""
    return next((name for d, name in labels.items() if host == d or host.endswith("." + d)), "")


def public_link(value):
    if not value or value.startswith("线索出处："):
        return ""
    url = signals.public_url(value)
    host = urlsplit(url).hostname or ""
    require(not re.search(r"(?i)(?:xsec_token|token|cookie|signature|sessionid|password|api_key)=",
                          unquote(url)), "入口含凭据，请换成公开链接")
    if host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com"):
        url = url.split("?")[0].split("#")[0]
    return url


def scan_details(scan):
    """Review fields cannot promote a stale repost over the selected evidence."""
    if scan is None:
        return {}
    require(isinstance(scan, dict) and scan.get("task") == TASK, "只允许寒假实习输入")
    result = {}
    for raw in scan.get("items", []):
        require(isinstance(raw, dict), "不支持的线索格式")
        if "review" not in raw:
            continue
        item = signals.normalize(raw, TASK)
        fp = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
        result[fp] = metadata(raw["review"])
    return result


def metadata(values):
    require(isinstance(values, dict) and values.keys() <= META, "审核补充字段无效")
    data = {k: field(values, k) for k in sorted(values) if values[k]}
    if "channel" in data:
        require(data["channel"] in CHANNELS, "不支持的投递渠道")
    require(data.get("mode","unknown") in {"remote","hybrid","possible","onsite","unknown"},
            "实习方式无效")
    require(data.get("program","internship") in {"internship","camp","project"}, "实习类别无效")
    if "entry" in data:
        data["entry"] = public_link(data["entry"])
    return data


def make_row(rec, extra):
    src = public_link(rec["url"])
    entry = extra.get("entry") or src
    platform = domain(entry, PLATFORMS)
    channel = extra.get("channel")
    if not channel:
        if platform and (platform != "实习僧" or "/intern/inn_" in urlsplit(entry).path):
            channel = "platform"
        else:
            channel = "verify"
    if channel in ("platform", "official"):
        require(entry and not (channel == "official" and platform), "核对直投岗位网址与渠道")
    name, _, loc, role = (rec["key"].split("/", 3) + [""] * 3)[:4]
    if not role:
        name, loc, role = rec["title"], "地点待核", rec["title"]
    ids = sorted(int(n) for n in rec["numbers"].split(","))
    return dict(idx="PSMWIN" + str(ids[0]), key=rec["key"], codes=["PSMWIN" + str(n) for n in ids],
                code="PSMWIN" + str(rec["latest"]), winter=True,
                closed=rec["revision"]=="recruitment_closed",
                name=(name + " · " + role if name != role else name), role=role, loc=loc,
                title=rec["title"], summary=rec["summary"], channel=channel, label=CHANNELS[channel],
                source=src, locator=rec["url"] if not src else "", entry=entry,
                site=domain(entry, LABELS) or urlsplit(entry).hostname or "",
                confidence="官方" if rec["source"] == "official" else "待核实",
                published=rec["published_at"], due=rec["valid_until"], seen=rec["first_seen"],
                reason=rec["reason"], fp=rec["fingerprint"], extra=extra)


def collect(db, prior, scan=None):
    supplied = scan_details(scan)
    # Only selected observations which qualified for an alert. Delivery state is
    # private and independent of the applicant's decisions on the local page.
    rows = db.execute("""
        SELECT e.*, c.valid_until, c.revision, a.id AS latest, CASE WHEN a.evidence_id=e.id THEN a.reason ELSE '已截止' END AS reason,
               (SELECT group_concat(id) FROM alerts WHERE object_id=c.object_id) AS numbers
          FROM current c JOIN evidence e ON c.selected=e.id
          JOIN alerts a ON a.id=(SELECT max(id) FROM alerts WHERE object_id=c.object_id)
          JOIN runs r ON r.id=e.first_run
         WHERE r.task=? AND e.kind='internship'
         ORDER BY e.first_run DESC, c.valid_until IS NULL, c.valid_until, a.id
    """, (TASK,))
    out = []
    for rec in rows:
        fp = rec["fingerprint"]
        out.append(make_row(rec, supplied.get(fp, metadata(prior.get(fp, {})))))
    return out


def once(s, before, after):
    require(s.count(before) == 1, "原审核页结构有变化，停止覆盖并检查页面")
    return s.replace(before, after, 1)


def install(s):
    """Adapter for the original 24-job page. Keep its private data and localStorage key."""
    require('id="payload"' in s and 'const sentLog=' in s and 'const previews=' in s
            and 'const pdfPayloads=' in s and 'reviewLog=' in s and 'winter-psm' not in s,
            "找不到原审核页或页面结构不符")
    s = once(s, '<script type="application/json" id="payload">',
             START + '[]</script>' + END + '\n<script type="application/json" id="payload">')
    s = once(s, '<div class="sub">24 个岗位', '<div class="sub" id="review-totals">24 个岗位')
    s = once(s, '<div class="infobox"><div><strong>优先核对',
             '<div id="winter-nav" class="action"></div><details class="original-notes">'
             '<summary>原 24 岗审核说明及 12 月 15 日复查记录</summary>'
             '<div class="infobox"><div><strong>优先核对')
    s = once(s, '<nav class="bar"><input type="search"', '</details><nav class="bar"><input type="search"')
    s = once(s, 'visible=reviews.filter(r=>includeFit(r)&&',
             'visible=reviews.filter(r=>r.winter?winterMatch(r,k,term,f):includeFit(r)&&')
    s = once(s, "(!k||(k==='mail'", "(!k||k==='original'||(k==='mail'")
    s = once(s, ".length+' / 24';", ".length+' / '+reviews.length; winterCounts();")
    s = once(s, "visible.map(r=>'<button class=\"job ",
             "visible.map(r=>r.winter?winterButton(r):'<button class=\"job ")
    s = once(s, "selected=Number(b.dataset.idx);", "selected=Number(b.dataset.idx)||b.dataset.idx;")
    s = once(s, "let html='<div class=\"bar\"><span class=\"eyebrow\">'",
             "let html='';\n if(r.winter) html=winterDetail(r);\n else {\n html='<div class=\"bar\"><span class=\"eyebrow\">'")
    s = once(s, """html+='<div class="review" id="choice">""",
             """}\n html+='<div class="review" id="choice">""")
    s = once(s, "states.map(s=>", "(r.winter?[...states,'本人已投']:states).map(s=>")
    s = once(s, 'const words={auditAsk:',
             """if(r.winter)$('memo').placeholder='仅作本人记录，例如申请日期、平台进度、想核实的问题';\n const words=r.winter?winterWords(r):{auditAsk:""")
    s = once(s, "...reviews.map(r=>[no(r),get(r.idx).state",
             "...reviews.map(r=>r.winter?winterExport(r):[no(r),get(r.idx).state")
    s = once(s, "a.download='实习投递审核意见_20261214.txt'", "a.download='寒假实习_审核意见.txt'")
    s = once(s, "value='';filter()};filter()", "value='';filter()};winterInit();filter()")
    return s


def review_settings(path):
    settings = json.loads(path.read_text(encoding="utf-8-sig"))
    require(isinstance(settings, dict) and isinstance(settings.get("page"), str)
            and settings["page"].strip(), "请配置本机审核页路径")
    page = ROOT / settings["page"]
    require(page.suffix.lower() == ".html", "请核对本机审核页文件")
    profile = settings.get("profile")
    require(isinstance(profile, dict) and set(profile) == PROFILE_FIELDS
            and all(isinstance(v, str) for v in profile.values()), "请检查本机审核页文案")
    # A private report can be linked by stable row ID, independently of public
    # scan input. Only allow local relative paths, never a URL or a command.
    resources = settings.get("resources", {})
    require(isinstance(resources, dict), "本机资料索引无效")
    for key, item in resources.items():
        require(re.fullmatch(r"PSMWIN[1-9]\d*", key) and isinstance(item, dict)
                and set(item) == {"href", "label"}
                and all(isinstance(v, str) and v.strip() for v in item.values()),
                "本机资料编号或标签无效")
        raw = unquote(item["href"])
        require(raw == raw.strip() and not raw.startswith("/")
                and not re.search(r"""[:\\?#<>"'\x00-\x1f]""", raw)
                and raw.lower().endswith(".html"), "仅支持本机相对 HTML 路径")
    return page, dict(profile, resources=resources)


def render(original, db, scan=None, *, profile=None):
    s = original.decode("utf-8")
    if START not in s:
        s = install(s)
    require(s.count(START) == 1 and s.count(END) == 1 and "winterInit();filter()" in s,
            "审核页更新标记缺失或重复")
    head, rest = s.split(START)
    middle, tail = rest.split(END)
    if 'id="summary"' in head and 'mountReviewTransfer();' not in tail:
        # Upgrade the old self-contained form once, preserving the same path,
        # packet data, browser storage key and full export function.
        tail = once(tail, 'winterInit();filter()', 'winterInit();filter();mountReviewTransfer();')
        tail = tail.replace("if(st&&initial&&!st.txt&&initial[1])st.txt=initial[1];", "")
        tail = tail.replace("if(st&&initial&&!st.txt&&initial[1])st.txt=initial[1]", "")
        head = head.replace('>复制审核清单</button>', '>复制增量</button>')
        head = head.replace('>导出审核意见</button>', '>导出增量</button>')
    if "k==='original'||" in tail and "winterLegacyMode(r,k)" not in tail:
        tail = once(tail, "k==='original'||", "k==='original'||winterLegacyMode(r,k)||")
    old = json.loads(middle.split("</script>", 1)[0])
    prior = {row["fp"]: row["extra"] for row in old}
    rows = collect(db, prior, scan)
    keys = {row["idx"]: row["key"] for row in rows}
    require(len(rows) == len(keys) and all(keys.get(row["idx"]) == row["key"] for row in old),
            "台账与已收录的岗位不一致，未覆盖原审核页")
    code = "\n".join(Path(__file__).with_name(name).read_text(encoding="utf-8")
                     for name in ("winter.js", "handoff.js"))
    # Keep all external text out of executable script, including closing tags.
    data = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    if profile is None:
        _, profile = review_settings(ROOT / "config/winter.example.json")
    words = json.dumps(profile, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    updated = (head + START + data + '</script>\n<script type="application/json" id="winter-profile">'
               + words + "</script>\n<script>\n" + code + "</script>\n" + END + tail)
    counts = Counter(row["label"] for row in rows)
    changes = {row["idx"]:row for row in old}
    result = dict(total=len(rows), channels=dict(counts),
                  added=[r["code"] for r in rows if r["idx"] not in changes],
                  updated=[r["code"] for r in rows if r["idx"] in changes and r != changes[r["idx"]]])
    return updated.encode("utf-8"), result


def sync(page, db_path, scan=None, check=False, *, profile=None):
    require(page.is_file() and not page.is_symlink(), "原审核页不存在或是符号链接")
    original = page.read_bytes()
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        new, result = render(original, db, scan, profile=profile)
    result["changed"] = original != new
    if result["changed"] and not check:
        with NamedTemporaryFile(dir=page.parent, prefix=".winter-", delete=False) as tmp:
            path = Path(tmp.name)
        try:
            path.write_bytes(new)
            require(path.read_bytes() == new, "审核页临时文件校验失败")
            require(page.read_bytes() == original, "审核期间原页被修改，请重试")
            os.replace(path, page)
            require(page.read_bytes() == new, "审核页回读校验失败")
        finally:
            path.unlink(missing_ok=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="将寒假实习监控同步至原逐封审核页，不发送或投递")
    parser.add_argument("--scan", help="本次 signals ingest 的 JSON 文件，可含 review 补充信息")
    parser.add_argument("--check", action="store_true", help="仅检查；仍需更新时返回 2")
    args = parser.parse_args(argv)
    try:
        require(CONFIG.is_file(), "请先配置 config/local.winter.json 和兼容的本机审核页")
        page, profile = review_settings(CONFIG)
        scan = json.loads(Path(args.scan).read_text(encoding="utf-8-sig")) if args.scan else None
        result = sync(page, DB, scan, args.check, profile=profile)
        print(json.dumps(result, ensure_ascii=False))
        return 2 if args.check and result["changed"] else 0
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        print("审核页同步失败，" + (str(exc) if type(exc) is ValueError else type(exc).__name__),
              file=sys.stderr)
        return 1
