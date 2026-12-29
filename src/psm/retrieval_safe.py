"""Redact public search excerpts before caching them. No network or filesystem IO."""
from datetime import date, datetime, timedelta, timezone
from html import unescape
import ipaddress
import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

# Keep a public reference only. Login links, signed asset URLs, profile metadata,
# arbitrary objects and third-party fields aren't useful evidence.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ud800-\udfff\ufeff]")
_URL = re.compile(r"""(?i)(?:https?://|www\.)[^\s<>"'，。；、？！）】]+""")
_CONTACT = re.compile(
    r"[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]{0,128}@[^\s@,;:，。；：、！？<>（）]{1,160}"
    r"|(?<![a-z0-9])(?:\+?86[- ]?)?1[3-9]\d(?:[- ]?\d){8}(?![a-z0-9])"
    r"|(?<![a-z0-9])0\d{2,3}[- ]\d{7,8}(?![a-z0-9])"
    r"|(?<![a-z0-9])\d{17}[\dXx](?![a-z0-9])"
    r"|(?:微信(?:号)?|微芯|wechat|weixin|vx|qq|手机号|联系方式|电话)\s*[:=]?\s*[a-zA-Z0-9_+.-]{4,}",
    re.I,
)
_SECRET = re.compile(
    r"(?:xsec[-_ ]?token|(?:access|refresh|id|auth|security)[-_ ]?token|token|password|passwd|"
    r"session[-_ ]?id|signature|secret|api[-_ ]?key|authorization|cookie|bearer|密钥|验证码)"
    r"""["']?\s*[:=：\s]|(?:sk-|ghp_|github_pat_|xox[baprs]-)[A-Za-z0-9_-]{8,}"""
    r"|eyJ[\w-]{6,}\.[\w-]{4,}\.[\w-]+", re.I,
)
_DROP_PARAM = re.compile(
    r"(?:^utm|^xsec|^xamz|^xoss|^xgoog|^xms|token|auth|cookie|passw|secret|session|"
    r"sign|credential|apikey|accesskey|appkey|invite|redirect|openid|userid|"
    r"^(?:share.*|key|code|sig|sid|ticket|nonce|expires?|gclid|fbclid|ref|referrer|spm|pcm|"
    r"csrf|state|sso|jwt|source|from|track.*|timestamp|security|uid)$)"
)
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,99}")
_ID_SECRET = re.compile(
    r"xsec|token|secret|cookie|authorization|session|signature|bearer|api[-_]?key|"
    r"^(?:sk-|ghp_|github_pat_|xox[baprs]-|eyJ|AKIA|password|passwd)", re.I,
)
_OPAQUE_KEY = re.compile(r"(?<![a-zA-Z0-9_-])A[A-Z][a-zA-Z0-9_-]{30,}(?![a-zA-Z0-9_-])")


def _decode(s):
    for _ in range(3):
        new = unquote(s)
        if new == s:
            break
        s = new
    return s


def _public_host(host):
    if not host or "%" in host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Reject localhost, DNS-only internal names and compact/hex IP literals.
        host = host.rstrip(".").encode("idna").decode("ascii").lower()
        return (bool(re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host))
                and not host.endswith((".localhost", ".local", ".internal", ".lan", ".home"))
                and not re.fullmatch(r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*", host))
    return ip.is_global and not (ip.is_multicast or ip.is_reserved)


def clean_url(s):
    """Return the public URL or an empty string. Never use this as a fetch permission."""
    if (not isinstance(s, str) or len(s) > 2048 or _CONTROL.search(s) or "\\" in s
            or re.search(r"""\s|[<>"']""", s.strip())):
        return ""
    try:
        p = urlsplit(s.strip())
        if p.scheme not in ("http", "https") or "@" in p.netloc or not _public_host(p.hostname):
            return ""
        if p.port == 0:
            return ""
        path = _decode(p.path)
        if (_CONTROL.search(path) or _SECRET.search(path) or _CONTACT.search(path) or _OPAQUE_KEY.search(path)
                or any(c in path for c in "?@\\#")
                or re.search(r"/(?:invite|token|auth|session|secret|xsec_token|login)/", path, re.I)):
            return ""
        pairs = []
        host = p.hostname.rstrip(".")
        if not (host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com")):
            for key, value in parse_qsl(p.query, keep_blank_values=True, max_num_fields=64):
                name = re.sub("[^a-z0-9]", "", _decode(key).lower())
                raw = _decode(key + "=" + value)
                if not name or _DROP_PARAM.search(name) or _SECRET.search(raw):
                    continue
                if _CONTROL.search(raw) or _CONTACT.search(raw) or _URL.search(raw) or _OPAQUE_KEY.search(raw):
                    continue
                if any(c in raw for c in "@\\&#?"):
                    continue
                pairs.append((key, value))
        out = urlunsplit((p.scheme, p.netloc.lower(), p.path, urlencode(pairs), ""))
        return out if len(out) <= 2048 else ""
    except (ValueError, UnicodeError):
        return ""


def clean_text(s, limit=600):
    """Return a short public excerpt. Drop the tail at a credential label."""
    if not isinstance(s, str) or limit <= 0:
        return ""
    text = unicodedata.normalize("NFKC", unescape(_decode(s[:16384])))
    text = _CONTROL.sub("", " ".join(text.split()))
    text = _URL.sub("[链接]", text)
    text = _SECRET.split(text, maxsplit=1)[0]
    text = _OPAQUE_KEY.sub("[已隐藏]", text)
    text = _CONTACT.sub("[已隐藏]", text).replace("@", "")
    return " ".join(text.split())[:limit].strip()


def _id(value):
    if type(value) is int:
        value = str(value)
    if (not isinstance(value, str) or not _ID.fullmatch(value)
            or _ID_SECRET.search(value) or _OPAQUE_KEY.fullmatch(value) or _CONTACT.search(value)):
        return ""
    return value


def _date(value):
    if type(value) is int and 0 <= value < 10**16 and not _CONTACT.search(str(value)):
        return value
    return clean_text(value, 48)


_BEIJING = timezone(timedelta(hours=8))
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})")
_SEARCH_DATES = (("published_at", "published"), ("created_at", "created"), ("edited_at", "edited"))


def _search_date(value):
    """Keep date-only precision. A local time without an offset is ambiguous."""
    if type(value) not in (str, int):
        return ""
    s = str(value)
    try:
        if re.fullmatch(r"\d{9,10}|\d{12,13}", s):
            ticks = int(s)
            if not ticks or s.startswith("0"):
                return ""
            seconds, ms = divmod(ticks, 1000) if len(s) >= 12 else (ticks, 0)
            when = datetime.fromtimestamp(seconds, _BEIJING).replace(microsecond=ms * 1000)
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return date.fromisoformat(s).isoformat()
        elif _STAMP.fullmatch(s):
            when = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(_BEIJING)
        else:
            return ""
        return when.isoformat(timespec="milliseconds" if when.microsecond else "seconds")
    except (ValueError, OSError, OverflowError):
        return ""



def candidate_url(url,task):
    """A supplied unsafe locator is never equivalent to an absent locator."""
    from . import search_budget
    parsed=clean_url(url)
    if not parsed or _CONTACT.search(_decode(url)) or _SECRET.search(_decode(url)):
        return ""
    for key,_ in parse_qsl(urlsplit(url).query,keep_blank_values=True):
        name=re.sub("[^a-z0-9]","",_decode(key).lower())
        if re.search(r"token|secret|credential|signature|accesskey|session|auth|cookie|password|apikey|"
                     r"^(?:key|sig|sign|ticket|uid|userid|openid|xsec.*|xamz.*|xoss.*|xgoog.*)$",name):
            return ""
    if (task in ("sichuan_talent_introduction","state_owned_recruitment","high_match_job_scan")
            and search_budget.community_url(parsed)):
        return ""
    return parsed


def filter_candidates(task,provider,tool,data):
    from . import research_policy as policy
    from .receipt_counts import TOOLS
    if task not in policy.SEARCH_TASKS or tool not in TOOLS or provider=="xhs":
        return data,False
    loose=(provider,tool) in policy.SEARCH_PAIRS
    rows=[]
    rejected=False
    gap=False
    for x in data.get("items",[]):
        if not isinstance(x,dict):
            rejected=True
            continue
        raw=x.get("url")
        url=candidate_url(raw,task)
        if (not url and (not loose or raw not in (None,"") or not any(
                isinstance(x.get(k),str) and x[k].strip() for k in ("summary","body","abstract")))) or (
                loose and re.search(r"/(?:people|profile|users?)/",url,re.I)):
            rejected=True
            continue
        gap |= not url or bool(x.get("summary_truncated"))
        rows.append(dict(x,url=url))
    return dict(data,items=rows,partial=bool(data.get("partial") or rejected or gap)),rejected

def safe_payload(obj):
    """Keep only public discovery fields, dropping unusable comment IDs."""
    if not isinstance(obj, dict):
        raise ValueError("Expected a retrieval result object")
    out = {"items": [], "comments": [], "partial": bool(obj.get("partial", False))}
    for field, cap in (("items", 80), ("comments", 300)):
        rows = obj.get(field, [])
        if not isinstance(rows, list):
            out["partial"] = True
            continue
        if len(rows) > cap:
            out["partial"] = True
        for src in rows[:cap]:
            if not isinstance(src, dict):
                out["partial"] = True
                continue
            uid = _id(src.get("id"))
            row = {"id": uid, "date": _date(src.get("date"))}
            if field == "comments":
                text = clean_text(src.get("text"), 481)
                if not uid or not text:
                    out["partial"] = True
                    continue
                parent = _id(src.get("parent_id"))
                if src.get("parent_id") and not parent:
                    out["partial"] = True
                    continue
                if len(text)>480:out["partial"]=True
                row.update(parent_id=parent, text=text[:480].rstrip())
            else:
                row.update(title=clean_text(src.get("title"), 180), url=clean_url(src.get("url")),
                           summary=clean_text(src.get("summary")))
                if src.get("summary_truncated") is True:
                    row["summary_truncated"] = True
                if "date_kind" in src or any(k in src for k, _ in _SEARCH_DATES):
                    # Infer the label from the explicitly supplied fields, never from a claim
                    # that the provider's last edit was the initial publication date.
                    row["date"] = ""
                    for key, kind in _SEARCH_DATES:
                        stamp = _search_date(src.get(key))
                        if stamp:
                            row[key] = stamp
                            if not row["date"]:
                                row.update(date=stamp, date_kind=kind)
                    if not row["date"]:
                        stamp = _search_date(src.get("date"))
                        if stamp:
                            row.update(date=stamp, date_kind="unspecified")
                if not (uid or row["title"] or row["url"] or row["summary"]):
                    out["partial"] = True
                    continue
                author = clean_text(src.get("author"), 60)
                if author:
                    row["author"] = author
                count = src.get("comment_count")
                if type(count) is int and 0 <= count <= 10**9:
                    row["comment_count"] = count
            out[field].append(row)
    return out
