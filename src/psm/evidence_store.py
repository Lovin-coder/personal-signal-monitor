"""Task-scoped immutable public text and confirmed public PDF pages. This module never fetches a source."""
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from html import unescape
from pathlib import Path

from . import retrieval_safe as safe


SCHEMA = """
CREATE TABLE IF NOT EXISTS ev_versions(
 scope TEXT, eid TEXT, source TEXT, version INTEGER, digest TEXT,
 document TEXT, created REAL, PRIMARY KEY(scope,eid), UNIQUE(scope,source,version));
CREATE TABLE IF NOT EXISTS ev_calls(
 scope TEXT, call_id TEXT, ordinal INTEGER, eid TEXT, locator TEXT, observed REAL,
 PRIMARY KEY(scope,call_id,ordinal), FOREIGN KEY(scope,eid) REFERENCES ev_versions(scope,eid));
CREATE INDEX IF NOT EXISTS ev_lookup ON ev_calls(scope,eid);
CREATE TABLE IF NOT EXISTS ev_usage(
 scope TEXT, call_id TEXT, kind TEXT, timestamp REAL, metrics TEXT);
CREATE INDEX IF NOT EXISTS ev_usage_call ON ev_usage(scope,call_id,kind);
"""
METRICS = {"tool_bytes","view_bytes","cache_hit","item_count","input_tokens","cached_tokens",
           "output_tokens","model_calls","elapsed_ms","read_bytes","legacy_bytes"}


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',',':'),allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def clean(value):
    """Normalize once, before slicing. Keep non-sensitive text after redactions."""
    if not isinstance(value,str):
        return ""
    text = unicodedata.normalize("NFKC", unescape(safe._decode(value)))
    text = "\n".join(safe._CONTROL.sub("", line) for line in text.splitlines())
    text = safe._URL.sub("[链接]",text)
    text = re.sub(r"(?i)\b(?:cookie|set-cookie|authorization)\s*[:=][^\r\n]*", "[已隐藏]", text)
    text = re.sub(r"""(?ix)(?:xsec[-_ ]?token|(?:access|refresh|id|auth|security)[-_ ]?token|
        token|password|passwd|session[-_ ]?id|signature|secret|api[-_ ]?key|authorization|
        cookie|bearer|密钥|验证码)["']?\s*[:=\s]\s*["']?(?:bearer\s+)?[^\s"',，。;；]+""",
                  "[已隐藏]", text)
    text = re.sub(r"(?i)(?:sk-|tvly-|ghp_|github_pat_|eyJ)[\w.+/=-]{8,}", "[已隐藏]", text)
    text = safe._SECRET.sub("[已隐藏]",text)
    text = re.sub(r"(?i)(?<!\w)(?:AKIA|ASIA)[A-Z0-9]{16}(?!\w)", "[已隐藏]", text)
    text = safe._CONTACT.sub("[已隐藏]",safe._OPAQUE_KEY.sub("[已隐藏]",text))
    return " ".join(text.replace("@","").split())


def normalize(row, comments, partial, kind):
    # Only fields explicitly allowed for a public research observation.
    url = safe.clean_url(row.get("url"))
    if not url:
        raise ValueError("missing public source")
    body = clean(row.get("summary"))
    items, seen = [], set()
    partial = bool(partial or row.get("summary_truncated") or row.get("live_truncated"))
    for c in comments:
        if not isinstance(c,dict):
            partial=True
            continue
        uid = safe._id(c.get("id"))
        parent = safe._id(c.get("parent_id"))
        text = clean(c.get("text"))
        if not uid or not text or (c.get("parent_id") and not parent):
            partial = True
            continue
        if uid in seen:
            partial = True
            continue
        seen.add(uid)
        items.append(dict(id=uid,parent_id=parent,date=safe._date(c.get("date")),text=text))
    reported = row.get("comment_count")
    if type(reported) is not int or reported<0:
        reported=None
    roots={c["id"] for c in items if not c["parent_id"]}
    unverified=sum(bool(c["parent_id"]) and c["parent_id"] not in roots for c in items)
    partial |= bool(unverified)
    if kind=="detail":
        partial |= reported is not None and len(seen)<reported
    coverage = dict(kind=kind,partial=partial,body_available=bool(body),visible=len(items),
                    replies=sum(bool(c["parent_id"]) for c in items),reported=reported)
    if unverified:coverage["unverified_parents"]=unverified
    return dict(url=url, id=safe._id(row.get("id")), title=clean(row.get("title")),
                author=clean(row.get("author")),date=safe._date(row.get("date") or row.get("published_at")),
                text=body, comments=items, coverage=coverage)


def discovery(row,partial,origin):
    """Search text is a provider excerpt, not proof of reading an original."""
    from .research_policy import SEARCH_PAIRS
    if origin not in SEARCH_PAIRS:
        raise ValueError("unrecognized origin")
    url=safe.clean_url(row.get("url"))
    title=clean(row.get("title"))
    summary=clean(row.get("summary"))
    body=clean(row.get("body"))
    dates={}
    for field,kind in (*safe._SEARCH_DATES,("date","unspecified")):
        value=safe._search_date(row.get(field))
        if value:
            if field!="date":
                dates[field]=value
            if "date" not in dates:
                dates.update(date=value,date_kind=kind)
    dates.setdefault("date","")
    missing=[k for k,v in (("url",url),("title",title),("date",dates["date"]),("summary",summary)) if not v]
    mode="returned_text" if body else "summary_only" if summary else "metadata_only"
    cov=dict(kind="search",original_read=False,level=mode,missing=missing,body_available=bool(body),
             partial=bool(partial or row.get("summary_truncated") or not url or not (body or summary)),
             visible=0,replies=0,reported=None)
    return dict(provider=origin[0],tool=origin[1],id="",author="",comments=[],url=url,title=title,
                summary=summary,text=body or summary,coverage=cov,**dates)


class EvidenceStore:
    def __init__(self, path, scope):
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}",scope):
            raise ValueError("invalid scope")
        self.path=Path(path)
        self.scope=scope

    def connect(self, write=False):
        if not write and not self.path.is_file():
            raise LookupError("evidence unavailable")
        db=sqlite3.connect(self.path.resolve().as_uri()+("?mode=rwc" if write else "?mode=ro"),
                           uri=True,timeout=10)
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def put(self, call_id, rows, comments=(), *, kind, partial=False, tool_bytes=None, ticket=False, search_origin=None, pixels=None, parent=None, source_note=None):
        """Save an observation once. A new observation of A after A→B is version 3."""
        if not isinstance(call_id,str) or not safe._id(call_id) or kind not in ("detail","search","web"):
            raise ValueError("invalid observation")
        if kind=="detail" and len(rows)!=1 or comments and kind!="detail":
            raise ValueError("ambiguous parent")
        if search_origin and (not ticket or kind!="search" or comments):
            raise ValueError("invalid discovery ticket")
        positions=[r.get("position",i) if ticket and kind=="search" else i for i,r in enumerate(rows)]
        if (any(type(n)!=int or not 0<=n<1000000 for n in positions)
                or positions!=sorted(set(positions))):raise ValueError("invalid candidate order")
        docs=[discovery(row,partial,search_origin) if search_origin else normalize(row,comments,partial,kind)
              for row in rows]
        with closing(self.connect(True)) as db, db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            if ticket:
                live=db.execute("SELECT * FROM calls WHERE id=? AND task=? AND status='running' AND expires>?",
                                (call_id,self.scope,time.time())).fetchone()
                allowed={"detail":{"get_feed_detail"},"search":{"search_feeds","user_profile","baidu_web_search","tavily_search"},
                         "web":{"baidu_web_fetch","tavily_extract"}}
                from .research_policy import periodic_source
                if search_origin and (not live or search_origin!=(live["provider"],live["tool"])):
                    raise ValueError("wrong discovery origin")
                if not live or (live["tool"] not in allowed[kind] and
                        periodic_source(self.scope,live["provider"],live["tool"])!=kind) or (live["note"] and
                        (not docs or docs[0]["id"]!=live["note"])):
                    raise ValueError("invalid live ticket")
                if live["tool"]=="user_profile":
                    record=db.execute("SELECT search_id FROM xhs_routes WHERE call_id=?",(call_id,)).fetchone()
                    if not record or not record[0] or not re.fullmatch("[a-f0-9]{24}",source_note or "",re.I):
                        raise ValueError("missing source note")
                    parent=record[0]
                    source=db.execute("""SELECT 1 FROM ev_calls c JOIN ev_versions v ON c.scope=v.scope AND c.eid=v.eid
                        WHERE c.scope=? AND c.call_id=? AND json_extract(v.document,'$.id')=?""",
                        (self.scope,parent,source_note)).fetchone()
                    if not source:raise ValueError("unrelated source note")
                    for doc in docs:
                        doc["coverage"].update(operation="profile",original_read=False)
                if live["tool"]=="screenshot" and docs and not pixels:
                    raise ValueError("missing image")
                if kind=="web":
                    for doc,row in zip(docs,rows):
                        if row.get("_links"):doc["links"]=row["_links"]
                        if row.get("_view"):doc["coverage"].update(row["_view"])
            if parent:
                if not ticket:raise ValueError("unbound parent")
                db.execute("""CREATE TABLE IF NOT EXISTS ev_parents(
                    scope TEXT,call_id TEXT,parent TEXT,source_note TEXT,PRIMARY KEY(scope,call_id))""")
                db.execute("INSERT OR IGNORE INTO ev_parents VALUES(?,?,?,?)",(self.scope,call_id,parent,source_note))
            previous=db.execute("SELECT eid FROM ev_calls WHERE scope=? AND call_id=? ORDER BY ordinal",
                                (self.scope,call_id)).fetchall()
            if previous or self._capture_count(db, call_id) is not None:
                if len(previous)!=len(docs) or any(self._get(db,r[0],None)["digest"]!=digest(encoded(doc))
                                                    for r,doc in zip(previous,docs)):
                    raise ValueError("different call payload")
                return [r[0] for r in previous]
            ids=[]
            for i,doc in enumerate(docs):
                source=digest(encoded([self.scope,kind,doc["url"]])) if not search_origin else digest(
                    encoded([self.scope,kind,search_origin,doc["url"] or digest(encoded(doc))]))
                view=doc["coverage"]
                if view.get("operation") in ("screenshot","find","document","profile"):
                    source=digest(encoded([source,view["operation"],view.get("page"),view.get("page_limit")]))
                data=encoded(doc)
                sha=digest(data)
                old=db.execute("SELECT eid,version,digest FROM ev_versions WHERE scope=? AND source=? "
                               "ORDER BY version DESC LIMIT 1",(self.scope,source)).fetchone()
                if old and sha==old["digest"]:
                    eid=old["eid"]
                else:
                    v=1 if not old else old["version"]+1
                    eid="ev_"+digest(encoded([source,v,sha]))
                    db.execute("INSERT INTO ev_versions VALUES(?,?,?,?,?,?,?)",
                               (self.scope,eid,source,v,sha,data,time.time()))
                db.execute("INSERT INTO ev_calls VALUES(?,?,?,?,?,?)",
                           (self.scope,call_id,i,eid,f"items[{positions[i]}]",time.time()))
                if pixels:
                    if not ticket or live["tool"]!="screenshot" or hashlib.sha256(pixels).hexdigest()!=view["sha256"]:
                        raise ValueError("visual receipt mismatch")
                    db.execute("""CREATE TABLE IF NOT EXISTS ev_page_images(
                        scope TEXT, eid TEXT, png BLOB NOT NULL, PRIMARY KEY(scope,eid))""")
                    db.execute("INSERT OR IGNORE INTO ev_page_images VALUES(?,?,?)",(self.scope,eid,pixels))
                ids.append(eid)
            self._metric(db,call_id,"capture",dict(tool_bytes=tool_bytes,item_count=len(ids)))
        return ids

    def _capture_count(self, db, call_id):
        row = db.execute("SELECT metrics FROM ev_usage WHERE scope=? AND call_id=? AND kind='capture' "
                         "ORDER BY rowid LIMIT 1", (self.scope, call_id)).fetchone()
        return json.loads(row[0]).get("item_count") if row else None

    def observation(self, call_id):
        """One local snapshot. Missing old material and confirmed empty are distinct."""
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ev_calls'").fetchone():
                return None
            rows = db.execute("""SELECT c.ordinal,c.locator,c.observed,v.* FROM ev_calls c
                LEFT JOIN ev_versions v ON v.scope=c.scope AND v.eid=c.eid
                WHERE c.scope=? AND c.call_id=? ORDER BY c.ordinal""", (self.scope, call_id)).fetchall()
            expected = self._capture_count(db, call_id)
            if expected is None and not rows:
                return None
            if (expected is not None and expected != len(rows)) or any(
                    r["ordinal"] != i or not r["eid"] for i,r in enumerate(rows)):
                raise ValueError("incomplete observation")
            return [(dict(locator=r["locator"], observed=r["observed"]), self._decode(r)) for r in rows]

    def _get(self, db, eid, version):
        if not isinstance(eid,str) or not re.fullmatch("ev_[a-f0-9]{64}",eid):
            raise LookupError("invalid evidence ID")
        row=db.execute("SELECT * FROM ev_versions WHERE scope=? AND eid=?",(self.scope,eid)).fetchone()
        if row and version is not None:
            row=db.execute("SELECT * FROM ev_versions WHERE scope=? AND source=? AND version=?",
                           (self.scope,row["source"],version)).fetchone()
        if not row:
            raise LookupError("missing evidence or version")
        return self._decode(row)

    @staticmethod
    def _decode(row):
        if digest(row["document"])!=row["digest"] or row["eid"]!="ev_"+digest(encoded(
                [row["source"],row["version"],row["digest"]])):
            raise ValueError("evidence integrity error")
        return dict(evidence_id=row["eid"],version=row["version"],digest=row["digest"],
                    source=row["source"],**json.loads(row["document"]))

    def read(self,eid,version=None):
        if version is not None and (type(version)!=int or version<1):
            raise LookupError("invalid version")
        with closing(self.connect()) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ev_versions'").fetchone():
                raise LookupError("no evidence")
            return self._get(db,eid,version)

    def parent(self,cid):
        with closing(self.connect()) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ev_parents'").fetchone():return None
            row=db.execute("SELECT parent,source_note FROM ev_parents WHERE scope=? AND call_id=?",(self.scope,cid)).fetchone()
            if row:return dict(id=row[0],**({"note":row[1]} if row[1] else {}))

    def image(self,eid):
        doc=self.read(eid)
        cov=doc["coverage"]
        if not cov.get("visual_only"):raise ValueError("not visual evidence")
        with closing(self.connect()) as db:
            row=db.execute("SELECT png FROM ev_page_images WHERE scope=? AND eid=?",(self.scope,eid)).fetchone()
        if not row or hashlib.sha256(row[0]).hexdigest()!=cov["sha256"]:
            raise ValueError("visual integrity error")
        return doc,row[0]

    def refs(self,call_id):
        with closing(self.connect()) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ev_calls'").fetchone():
                return []
            return [dict(r) for r in db.execute("SELECT eid AS evidence_id,locator,observed FROM ev_calls "
                       "WHERE scope=? AND call_id=? ORDER BY ordinal",(self.scope,call_id))]

    def _metric(self,db,call_id,kind,metrics):
        if not safe._id(call_id) or kind not in ("capture","project","read","model","excerpt"):
            raise ValueError("invalid usage label")
        if not metrics.keys()<=METRICS or any(v is not None and (type(v)!=int or v<0) for v in metrics.values()):
            raise ValueError("invalid measurement")
        if metrics.get("cached_tokens",0) and metrics["cached_tokens"]>(metrics.get("input_tokens") or 0):
            raise ValueError("cached tokens exceed input")
        db.execute("INSERT INTO ev_usage VALUES(?,?,?,?,?)",(self.scope,call_id,kind,time.time(),encoded(metrics)))

    def usage(self,call_id,kind,**metrics):
        with closing(self.connect(True)) as db, db:
            db.executescript(SCHEMA)
            self._metric(db,call_id,kind,metrics)
