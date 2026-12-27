"""Opt-in SC handoff. Only a caller-bound researchFor reader may resolve a receipt.
The host still identifies publishers, interprets qualification rows and decides relevance.
This module has no scheduler, network client, database defaults or delivery capability.
"""
from dataclasses import dataclass

from . import signals

TASK = "sichuan_talent_introduction"


@dataclass(frozen=True)
class Material:
    url: str
    text: str
    receipt: str
    key: str = ""
    version: int = 0
    title: str = ""

    def locator(self):
        suffix = f" {self.key} v{self.version}" if self.key else ""
        return f"{self.url} 回执 {self.receipt}{suffix}"


def verified_body(ask, receipt, url):
    """Re-open the local receipt, never accept candidate text or a host-supplied proof."""
    page = ask(op="page", id=receipt)
    docs = page.get("documents", [])
    if (page.get("tool") not in ("baidu_web_fetch","tavily_extract","open","click","firecrawl_scrape")
            or page.get("status") != "success"
            or page.get("comparison", {}).get("state") not in ("first", "unchanged", "changed")
            or len(docs) != 1 or docs[0]["url"] != url):
        raise ValueError("无本轮同源完整正文")
    doc = docs[0]
    coverage = doc["coverage"]
    if coverage["partial"] or coverage["kind"] != "web" or not coverage["body_available"]:
        raise ValueError("正文不完整")
    parts, cursor, length, number = [], 0, None, 1
    title = None
    while number:
        chunk = ask(op="excerpt", id=receipt, key=doc["key"], page=number)
        for item in chunk["excerpts"]:
            if ":text:" not in item["ref"]:
                continue
            checked = ask(op="verify", id=receipt, ref=item["ref"], quote=item["quote"])
            proof = checked["proof"]
            # verify returns metadata from the same immutable document. The page title is clipped.
            if title is None:
                title = proof["title"]
            if (checked["id"] != receipt or proof["url"] != url or proof["version"] != doc["version"]
                    or proof["title"] != title or title[:90] != doc["title"]
                    or proof["field"] != "text" or proof["start"] != cursor
                    or proof["quote"] != item["quote"] or proof["coverage"] != coverage):
                raise ValueError("回执与引文不符")
            parts.append(proof["quote"])
            cursor, length = proof["end"], proof["length"]
        number = chunk["next_page"]
    if not cursor or cursor != length:
        raise ValueError("原文缺页")
    return Material(url, "".join(parts), receipt, doc["key"], doc["version"], title)


def collect(ask, query, permitted, *, unfinished=()):
    """Inspect the current binding and any unfinished earlier bindings for this subject."""
    if any(reader(op="context")["step"] == "RECONCILE" for reader in (ask, *unfinished)):
        return [], ["未决请求先对账"], ["RECONCILE"]

    def resume(op, value):
        result = ask(op=op, value=value)
        if result["status"] == "recorded":
            states.append("recorded")
            result = ask(op="page", id=result["id"])
        states.append(result.get("comparison", {}).get("state", result.get("gap", result["status"])))
        return result

    materials, gaps, states = [], [], []
    result = resume("find", query)
    if result.get("reason") == "unresolved_request":
        return [], ["未决请求先对账"], states
    if result.get("gap") or result["status"] not in ("success", "cache", "partial"):
        return [], ["候选缺失或不可用"], states
    if result["status"] == "partial" or result.get("source_status") == "partial":
        gaps.append("搜索覆盖不足")
    urls = {}
    while True:
        for row in result.get("candidates", []):
            url = row.get("url")
            if url and permitted(url):
                urls[url] = None
        if not result.get("next_page"):
            break
        result = ask(op="page", id=result["id"], page=result["next_page"])
    for url in urls:
        page = resume("open", url)
        if page.get("reason") == "unresolved_request":
            return [], ["未决请求先对账"], states
        if page.get("gap"):
            gaps.append("缺少正文 " + url)
        elif page["status"] == "cache":
            docs = page.get("documents", [])
            if (page.get("source_status") != "success" or len(docs) != 1
                    or docs[0]["coverage"]["partial"] or not docs[0]["coverage"]["body_available"]):
                gaps.append("缓存正文不完整 " + url)
        elif page.get("comparison", {}).get("state") not in ("first", "unchanged", "changed"):
            gaps.append("正文不完整或不可比 " + url)
        else:
            materials.append(verified_body(ask, page["id"], url))
    return materials, gaps, states


def material_terms(row):
    """Changes to phrasing, source order, publication date or receipt are not revisions."""
    d = row.get("details", {})
    return tuple(d.get(k, "") for k in ("headcount", "degree", "major", "graduation", "application_period"))


def selected(db):
    """Read exactly the version chosen by signals for a presentation-only update."""
    return {r["key"]: dict(r) for r in db.execute("""
        SELECT kind,key,title,summary,source,url,published_at,deadline,change,e.fingerprint,c.valid_until
        FROM current c JOIN evidence e ON e.id=c.selected JOIN runs r ON r.id=e.first_run
        WHERE kind='job' AND r.task=?""", (TASK,))}


def reconcile(rows, gaps, previous, prior_page):
    """Separate a business scan from review-only warnings on a retained, stronger version."""
    groups, items, warnings = {}, [], []
    for row in rows:
        groups.setdefault(row["key"], []).append(row)
    for key, group in sorted(groups.items()):
        old = previous.get(key, {}).copy()
        prior = prior_page.get(key, {})
        fingerprint = old.pop("fingerprint", None)
        deadline = old.pop("valid_until", old.get("deadline"))
        if old and prior.get("fp") != fingerprint:
            prior = {}  # Page rebuild after a crash must not inherit fields from another version.
        keep = {k:v for k,v in prior.get("extra", {}).items()
                if k in ("fit","conditions","priority","official_reference")}
        official = [r for r in group if r["source"] == "official"]
        if not official and old and old["source"] == "official":
            continue
        candidates = official or group
        latest = max(r["published_at"] for r in candidates)
        if old and old["published_at"] and old["source"] == candidates[0]["source"]:
            if signals.timestamp(latest) < old["published_at"]:
                continue
        # A dated explicit correction supersedes older terms. Otherwise retain conflicts.
        corrections = [r for r in candidates if r.get("correction") and r["published_at"] == latest]
        if corrections:
            candidates = corrections
        row = min((r for r in candidates if r["published_at"] == latest), key=lambda r:r["url"])
        row = {k:v for k,v in row.items() if k not in ("correction", "gap")}
        row["details"] = row["details"].copy()
        reason = next((r["gap"] for r in candidates if r.get("gap")), "")
        rolling = row["details"].get("application_period") == "额满即止"
        roles = {r["details"].get("role_name") for r in candidates} - {None}
        known_role = prior.get("details", {}).get("role_name")
        if known_role and old.get("source") == "official" and not corrections:
            roles.add(known_role)
        due = signals.timestamp(row["deadline"], deadline=True) if row.get("deadline") else None
        if len(roles)>1:
            reason = "同一岗位编号对应多个岗名，归属待核"
            if not old:
                gaps.append(reason)
                continue
        elif len({r.get("deadline") for r in candidates}) > 1 or (
                old.get("source") == "official" and deadline and not corrections and (rolling or due != deadline)):
            reason = "截止冲突，待核原公告及更正"
        elif len({material_terms(r) for r in candidates}) > 1:
            reason = "岗位条件冲突，待核原公告及更正"
        if reason:
            gaps.append(reason)
            verify = dict(verify="入口待核，" + reason)
            if old and old["source"] == "official":
                # A gap is not an observation of the previous text. Do not add a hit or alert.
                details = {"availability":"受理状态待核"}
                if "截止冲突" in reason:
                    details["application_period"] = "截止冲突待核"
                details["evidence"] = "本轮待核依据 " + "；".join(
                    dict.fromkeys(r["details"]["evidence"] for r in candidates))
                warnings.append(dict(old, details=details, review={**keep, **verify}))
                continue
            row.pop("deadline", None)
            row["review"] = verify
            row["details"].update(application_period="待核", availability=reason)
            row["summary"] = row["title"] + "，" + reason
        terms = material_terms(row)
        row["change"] = " · ".join(t for t in terms if t)
        if old and old["source"] == row["source"]:
            # A pre-adapter page may have no revision label. Reuse its exact selection.
            if deadline and rolling and corrections:
                row["clear_deadline"] = True
            elif (prior and deadline == due and terms[:-1] == material_terms(prior)[:-1]
                  and (due or terms[-1] == material_terms(prior)[-1])):
                row.update(old)
                row["review"] = {**keep, **row["review"]}
        items.append(row)
    scan = dict(task=TASK, status="partial" if gaps else "ok", items=items)
    if gaps:
        scan["error"] = "，".join(dict.fromkeys(gaps))
    return scan, dict(scan, items=items + warnings)
