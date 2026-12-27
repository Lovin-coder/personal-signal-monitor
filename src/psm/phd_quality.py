"""Local evidence comparisons and claim locators. Never grant a research verdict."""
from collections import defaultdict
from hashlib import sha256
import re
import unicodedata
from urllib.parse import urlsplit

from . import phd_depth
from .evidence_store import digest, encoded

def normalize(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s).casefold())


def compare(documents):
    """A new URL, a new body and a new source are different signals.
    Same-host containment is a warning. Keep the original and its additions.
    """
    by_url = {}
    for d in documents:
        if d["coverage"]["kind"] == "web" and normalize(d["text"]):
            key = phd_depth.public_key(d["url"])
            by_url[key] = d
    groups, seen, pairs, texts = [], {}, [], {}
    for d in by_url.values():
        eid = d["evidence_id"]
        text = normalize(d["text"])
        body = sha256(text.encode()).hexdigest()
        texts[eid] = text
        if body in seen:
            pairs.append(dict(left=seen[body],right=eid,kind="identical"))
            continue
        seen[body] = eid
        groups.append(d)
    # Avoid a quadratic string alignment. Compare just the same host, once per body.
    signatures = {}
    def shingles(k):
        if k not in signatures:
            t = texts[k]
            signatures[k] = {t[i:i+14] for i in range(len(t)-13)}
        return signatures[k]
    for i, a in enumerate(groups):
        for b in groups[:i]:
            if urlsplit(a["url"]).hostname != urlsplit(b["url"]).hostname:
                continue
            x,y = a["evidence_id"], b["evidence_id"]
            if min(len(texts[x]), len(texts[y])) < 300:
                continue
            u,v = shingles(x),shingles(y)
            overlap = len(u & v)/min(len(u),len(v))
            if overlap >= .95:
                pairs.append(dict(left=y,right=x,kind="overlap",containment=round(overlap,4)))
    return dict(urls=len(by_url),bodies=len(groups),pairs=pairs,
                unique=[d["evidence_id"] for d in groups])


def sources(cm, records, name):
    """Read a single owner's settled receipts in observed order. No title-only evidence."""
    from contextlib import closing
    ids = {}
    for row in records:
        if row["op"] in ("open","extract","brief","detail") and row["status"] in ("success","partial","cache"):
            for eid in row.get("ids",[]):
                ids.pop(eid,None)
                ids[eid] = row
    out, missing = {}, []
    with closing(cm.store.connect()) as db:
        db.execute("BEGIN")
        for eid,row in ids.items():
            try:
                doc=cm.store._get(db,eid,None)
            except LookupError:
                missing.append(eid)
                continue
            if doc["coverage"]["kind"] == ("detail" if row["op"] in ("brief","detail") else "web"):
                out[eid]=doc
    return out,missing


def segments(d):
    yield "text", d["text"]
    for n,c in enumerate(d.get("comments",())):
        yield "comments/"+str(n), c["text"]


def named_posts(docs,name):
    return [k for k,d in docs.items() if d["coverage"]["kind"]=="detail"
            and name and any(name in s for _,s in segments(d))]


def _facts(review):
    for field in phd_depth.FIELDS:
        for raw in re.split(r"[；;。！？\n]",review.get(field,"")):
            for piece in re.split(r"[，,](?=未|暂无|没有|缺少|缺乏|不明|需核|无明确)",raw):
                fragment=piece.strip()
                if len(fragment)<4 or re.search(
                        r"未(见|查|能|核|获|明确|证实|披露|发现|提供|显示|给出|找到)|尚无|"
                        r"暂无|缺少|待核|不详|未知|没有|不明确|[无法]查到|需(再|向|联系|邮件|核)|"
                        r"^(缺|无|尚待|暂缺|仍缺|本轮已补|本轮未|未|站内|检索|需补|后续|待确认)",fragment):
                    continue
                yield field,fragment


def _anchors(text):
    # Explicit years, proper nouns and long literal fragments are pointers, not entailment.
    pattern=r"20[0-3]\d|[A-Za-z][A-Za-z\d.+-]{2,}|[\u4e00-\u9fff]{4,}"
    specific=r"联合培养|实习生|实习|企业研发|博士后|博士生导师|博士毕业|硕博连读|直博|招收|招生|腾讯|华为|字节跳动|阿里巴巴|百度|美团|小米|微软|中兴|京东|国家电网"
    seen=set()
    for token in re.findall(specific,text):
        if token not in seen:
            seen.add(token)
            yield token,True
    for seq in re.findall(pattern,text):
        if seq.isascii():
            if seq not in seen:
                seen.add(seq)
                yield seq,True
        else:
            n=min(len(seq),6)
            for i in range(len(seq)-n+1):
                token=seq[i:i+n]
                if token not in seen:
                    seen.add(token)
                    yield token,False


def bind(cm,review,docs,verified,limit=28):
    """Propose localized, re-verified ref additions. Unresolved claims stay visible."""
    fields=defaultdict(list)
    details=[]
    # Historical audits may also supply discovery snippets and header-only citations.
    docs={k:d for k,d in docs.items() if d["coverage"]["kind"] in ("web","detail")}
    old=[dict(r) for r in verified if r["evidence_id"] in docs and r["field"]!="title"]
    candidates=[(k,f,t,t.lower()) for k,d in docs.items() for f,t in segments(d) if t]
    extra=[]
    for field,claim in _facts(review):
        hits=[]
        for token,strong in _anchors(claim):
            value=token.lower()
            covered=next((r for r in old+extra if value in r["quote"].lower()),None)
            if covered:
                hits.append((token,strong,covered))
                continue
            found=None
            for eid,key,txt,lower in candidates:
                pos=lower.find(value)
                if pos>=0:
                    found=(eid,key,txt,pos)
                    break
            if found is None or len(extra)>=limit:
                continue
            eid,key,txt,pos=found
            start=max(0,pos-96)
            ref=cm._slice(docs[eid],field=key,start=start,end=min(len(txt),pos+len(token)+116))
            cm.verify(ref)
            extra.append(ref)
            hits.append((token,strong,ref))
        locators=[]
        for token,strong,r in hits:
            loc=f'{r["evidence_id"]}:{r["field"]}:{r["start"]}:{r["end"]}'
            if loc not in locators:
                locators.append(loc)
                if loc not in fields[field]:
                    fields[field].append(loc)
        details.append(dict(field=field,claim=digest(claim),refs=locators,
                            status="located" if locators else "check_meaning"))
    return dict(fields=dict(fields),claims=details,extra=extra,
                unresolved=sum(not x["refs"] for x in details))


def public_proofs(cm,item,proof):
    links={e["url"] for e in item.get("evidence",[])}
    return {r["evidence_id"]:cm.store.read(r["evidence_id"]) for r in proof
            if r["field"]!="title" and r["url"] in links and
            (r["coverage"]["kind"]=="detail" or
             (r["coverage"]["kind"]=="web" and r["url"] in item["web"]))}


def enrich(cm,item,proofs):
    docs=public_proofs(cm,item,proofs)
    report=compare(docs.values())
    bound=bind(cm,item["review2"],docs,[r for r in proofs if r["evidence_id"] in docs and r["field"]!="title"])
    return report,bound


def anchors(rows):
    return [{k:r[k] for k in ("evidence_id","version","field","start","end","digest","url","quote")}
            for r in rows]


def annotation(report,bound):
    return dict(version=1,urls=report["urls"],bodies=report["bodies"],
                pairs=report["pairs"],claims=bound["claims"],unresolved=bound["unresolved"],
                supplemental=anchors(bound["extra"]),interpretation="locator_only")


def handoff(report,bound,unread=0):
    flags=[]
    if report["pairs"]:
        flags.append("compare_sources")
    if bound["unresolved"]:
        flags.append("check_claims")
    if unread:
        flags.append("unread_candidates")
    return flags
