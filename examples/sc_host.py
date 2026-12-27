"""Stand-in for the desktop host, deliberately limited to the frozen Chinese notice grammar."""
import re
from datetime import date

from sc_notices import OFFICE, PORTAL, PRESS

# Synthetic applicant for relevance only. Unknown conditions stay in review.
PROFILE = {"学历":"硕士", "专业":"计算机技术", "届别":"2030届"}


def permitted(url):
    # Frozen publisher decisions: the office, its named platform, and traceable reports.
    return url.startswith((OFFICE, PORTAL, PRESS))


def fields(text):
    result = {}
    for key, value in re.findall(r"([^。:]+):([^。]+)。", text):
        if key in result and result[key] != value:
            raise ValueError("同一资料字段冲突")
        result[key] = value
    count = re.search(r"招聘([一二两三四五六七八九十\d]+)人。", text)
    if count:
        result["人数"] = count[1] + "人"
    return result


def same(a, b, names):
    return all(a.get(k) and a[k] == b.get(k) for k in names)


def channel(doc, raw, platforms, official):
    if not official:
        return dict(verify="入口待核，仅见转载，未核到本批原公告"), None
    method = raw.get("报名方式", "")
    if ("本批即日起受理。" in doc.text and method.startswith("持报名表到") and method.endswith("现场提交")):
        return dict(entry_kind="instructions", entry=doc.url, method="报名方式章节，" + method), None
    if method == "通过青禾平台报名":
        for landing in platforms:
            identity = ["用人单位", "招聘批次", "工作地点", "岗位名称", "报名期限"]
            if raw.get("岗位编号"):
                identity.append("岗位编号")
            if same(raw, fields(landing.text), identity) and "正在受理,点击提交报名表。" in landing.text:
                return dict(entry_kind="direct", entry=landing.url, entry_source=doc.url), landing
    return dict(verify="入口待核，未核到同批同岗的受理操作"), None


def parse(materials, gaps):
    """Parse only fetched text. No per-round switch or inferred public job number."""
    tables = [d for d in materials if d.url.startswith(OFFICE) and d.text.startswith("岗位表。")]
    platforms = [d for d in materials if d.url.startswith(PORTAL) and d.text.startswith("青禾平台。")]
    for doc in materials:
        official = doc.url.startswith(OFFICE) and doc.text.startswith(("招聘公告。","更正公告。"))
        if not official and not (doc.url.startswith(PRESS) and doc.text.startswith("转载。")):
            continue
        notice = fields(doc.text)
        table_name = notice.get("资格见附件")
        basis = [doc]
        rows = [notice]
        gap = ""
        if table_name:
            tables_for_notice = [t for t in tables
                if same(notice, fields(t.text.split("岗位行。")[0]), ("用人单位", "招聘批次"))
                and fields(t.text.split("岗位行。")[0]).get("附件名") == table_name]
            if len(tables_for_notice) != 1:
                gap = "岗位表附件缺失或归属待核"
            else:
                table, = tables_for_notice
                basis.append(table)
                rows = []
                for line in table.text.split("岗位行。")[1:]:
                    entry = fields(line)
                    if all(notice[k] == entry.get(k) for k in ("岗位名称","岗位编号","工作地点") if k in notice):
                        rows.append({**notice, **entry})
                if not rows:
                    rows = [notice]
                    gap = "岗位表未核到对应行"
        for raw in rows:
            if not all(raw.get(k) for k in ("工作地点","用人单位","招聘批次","岗位名称","发布日期")):
                gaps.append("无法定位具体岗位，待核原文或附件 " + doc.url)
                continue
            if any(raw.get(k, "").startswith("仅") and condition not in raw[k]
                   for k, condition in PROFILE.items()):
                continue
            yield job(doc, raw, official, basis, platforms, gap)


def job(doc, raw, official, basis, platforms, gap):
    title = raw["岗位名称"]
    role = raw.get("岗位编号") or title
    key = "/".join((raw["用人单位"], raw["招聘批次"], raw["工作地点"], role))
    published = date.fromisoformat(raw["发布日期"]).isoformat()
    mapped = {"岗位编号":"job_code", "学历":"degree", "专业":"major", "人数":"headcount", "届别":"graduation"}
    details = {name:raw[k] for k,name in mapped.items() if k in raw}
    if "job_code" in details:
        details["role_name"] = title
    if "graduation" in details:
        details["graduation"] = "或".join(sorted(details["graduation"].split("或")))
    if official and not all(details.get(k) for k in ("degree","major","graduation","headcount")):
        gap = gap or "岗位资格或名额待核"
    period = raw.get("报名期限", "") if official else ""
    links = list(basis)
    review, landing = channel(doc, raw, platforms, official)
    if landing:
        links.append(landing)
    details["evidence"] = "；".join(d.locator() for d in links)
    details["availability"] = ("转载待核" if not official else
                                "已确认开放" if "entry" in review else "受理状态待核")
    row = dict(kind="job", key=key, title=doc.title or title, source="official" if official else "report",
               published_at=published, url=doc.url, details=details, review=review,
               correction=official and doc.text.startswith("更正公告。"), gap=gap)
    if period:
        details["application_period"] = period
        if period != "额满即止":
            row["deadline"] = date.fromisoformat(period).isoformat()
    row["summary"] = "，".join([title] + [details[k] for k in
        ("headcount","degree","major","graduation","application_period") if k in details])
    return row
