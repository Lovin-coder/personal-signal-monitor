"""Host-side evidence views. No providers, model invocations or scheduler dependency."""
import re
import time
from .evidence_store import encoded


def search_candidate(doc, *, hint="", limit=220):
    """Optional projection policy. None delegates to the exact citation view."""
    if doc["coverage"]["kind"] != "search":
        return None
    title = doc["title"]
    candidate = {"evidence_id": doc["evidence_id"], "title": title[:90]}
    # A note ID is the actionable source for brief/detail. Web fetch needs the URL.
    if doc["id"] and doc["url"] == "https://www.xiaohongshu.com/explore/" + doc["id"]:
        candidate["id"] = doc["id"]
    else:
        candidate["url"] = doc["url"]
    for key in ("author", "date"):
        if doc[key]:
            candidate[key] = doc[key][:40]
    if "tool" in doc:
        candidate.update(tool=doc["tool"],level=doc["coverage"]["level"],
                         missing=doc["coverage"]["missing"],partial=doc["coverage"]["partial"])
        if "date_kind" in doc:
            candidate["date_kind"]=doc["date_kind"]
    body = doc.get("summary") or doc["text"]
    if body.startswith(title):
        body = body[len(title):].strip()
    if body:
        width = min(limit, 80)
        start = max(0, body.find(hint) - width // 4) if hint else 0
        candidate["summary"] = body[start:start + width]
    return candidate


class ContextManager:
    def __init__(self, store):
        self.store=store

    def material(self, records, name, *, public_key, web_bodies=None):
        """Summarize only the caller's settled evidence, never grant admission or judge content."""
        from contextlib import closing
        eligible=[r for r in records if r["status"] in ("success","cache","partial")]
        index={}
        for r in eligible:
            for eid in r.get("ids",[]):
                index.pop(eid,None)
                index[eid]=r
        keys=self.short_keys(index)
        urls,notes,leads={},{},{}
        missing=0
        if index:
            with closing(self.store.connect()) as db:
                db.execute("BEGIN")
                for eid,row in index.items():
                    try:
                        doc=self.store._get(db,eid,None)
                    except LookupError:
                        missing+=1
                        continue
                    cov=doc["coverage"]
                    if cov["kind"]=="web" and doc["text"].strip():
                        if web_bodies is not None:
                            web_bodies.append(doc)
                        urls[public_key(doc["url"])]=(eid,doc["url"],cov["partial"],row["slot"])
                    elif cov["kind"]=="detail":
                        hit=bool(name and (name in doc["text"] or
                                           any(name in c["text"] for c in doc["comments"])))
                        full=(not cov["partial"] and row["op"]=="detail" and
                              (row.get("coverage") or {}).get("complete") is True and
                              row["status"] in ("success","cache"))
                        notes[doc["id"] or eid]=(eid,hit,full,row["slot"])
                    elif cov["kind"]=="search" and doc["id"] and name and (
                            name in doc["title"] or name in doc["author"]):
                        leads[doc["id"]]=keys[eid]
        return dict(web=urls,details=notes,missing=missing,keys=keys,
                    leads=[key for note,key in leads.items() if note not in notes])

    @staticmethod
    def index(journal, person):
        # Only stable original IDs from this person's own journal may be cited.
        ids = {}
        for row in journal:
            if row["person"] == person and row["status"] in ("success","partial","cache"):
                for eid in row["ids"]:
                    ids[eid] = row
        return ids

    @staticmethod
    def resolve(index, key):
        if not re.fullmatch(r"ev_[a-f0-9]{12,64}",key):
            raise ValueError("invalid evidence key")
        matches=[eid for eid in index if eid.startswith(key)]
        if len(matches)!=1:
            raise ValueError("missing or ambiguous person evidence")
        return matches[0]

    @staticmethod
    def short_keys(index):
        short={}
        for eid in index:
            short[eid[:15]]=short.get(eid[:15],0)+1
        return {eid:(eid[:15] if short[eid[:15]]==1 else eid) for eid in index}

    @staticmethod
    def candidates(rows, keys, *, name="", hint="", page=1, size=6):
        if page<1 or not 1<=size<=20:
            raise ValueError("invalid candidate page")
        terms=list(dict.fromkeys(hint.split()))
        def score(x):
            value=" ".join(str(x.get(k) or "") for k in ("title","author","summary")).casefold()
            return (bool(name and name.casefold() in value),sum(t.casefold() in value for t in terms))
        unique={x["evidence_id"]:x for x in rows}
        ranked=sorted(unique.values(),key=score,reverse=True)
        start=(page-1)*size
        if start and start>=len(ranked):
            raise ValueError("outside candidate page")
        output=[]
        for x in ranked[start:start+size]:
            item={k:x[k] for k in ("title","author","date","id","url","summary","tool","level","date_kind","missing","partial")
                  if x.get(k)}
            item["key"]=keys[x["evidence_id"]]
            output.append(item)
        return dict(candidates=output,total=len(ranked),duplicates=len(rows)-len(ranked),
                    page=page,next_page=page+1 if start+size<len(ranked) else None)

    def excerpt(self,index,key,*,match="",page=1,size=4):
        """Return exact offsets for a bounded page. The full version remains in the store."""
        eid=self.resolve(index,key)
        doc=self.store.read(eid)
        if page<1 or not 1<=size<=10:
            raise ValueError("invalid excerpt page")
        fields=[("text",doc["text"]),("title",doc["title"])]
        if doc.get("summary") and doc["summary"]!=doc["text"]:
            fields.append(("summary",doc["summary"]))
        fields.extend((f"comments/{i}",c["text"]) for i,c in enumerate(doc["comments"]))
        words=list(dict.fromkeys(match.split()))
        hits=[]
        for field,text in fields:
            if not text:
                continue
            if words:
                offsets=sorted({m.start() for word in words for m in re.finditer(re.escape(word),text,re.I)})
            else:
                offsets=range(0,len(text),240)
            end=0
            for pos in offsets:
                if pos<end:
                    continue
                start=max(0,pos-80) if words else pos
                end=min(len(text),start+240)
                hits.append((field,start,end))
        start=(page-1)*size
        if start and start>=len(hits):
            raise ValueError("outside excerpt page")
        result=[]
        for field,left,right in hits[start:start+size]:
            raw=doc[field] if field in ("text","title","summary") else doc["comments"][int(field[9:])]["text"]
            row=dict(ref=f"{key}:{field}:{left}:{right}",quote=raw[left:right])
            if field.startswith("comments/"):
                comment=doc["comments"][int(field[9:])]
                row.update(id=comment["id"],parent=comment["parent_id"],date=comment["date"])
            result.append(row)
        return dict(key=key,title=doc["title"][:100],url=doc["url"],author=doc["author"],
                    date=doc["date"],version=doc["version"],coverage=doc["coverage"],
                    page=page,matches=len(hits),excerpts=result,
                    next_page=page+1 if start+size<len(hits) else None)

    def expand_ref(self,index,ref):
        if isinstance(ref,dict):
            return ref
        if not isinstance(ref,str) or not re.fullmatch(
                r"ev_[a-f0-9]{12,64}:(?:title|text|summary|comments/[0-9]{1,8}):[0-9]{1,9}:[0-9]{1,9}",ref):
            raise ValueError("invalid compact reference")
        key,field,start,end=ref.split(":")
        return self.read(self.resolve(index,key),field=field,start=int(start),end=int(end))

    def read(self,evidence_id,version=None,*,field="text",start=0,end=None,page=None,size=10,full=False):
        doc=self.store.read(evidence_id,version)
        return self._slice(doc, field=field, start=start, end=end, page=page, size=size, full=full)

    @staticmethod
    def _slice(doc, *, field, start, end, page=None, size=10, full=False):
        header={k:v for k,v in doc.items() if k not in ("text","comments","summary")}
        if full:
            return doc
        if page is not None:
            if type(page)!=int or page<1 or type(size)!=int or not 1<=size<=100:
                raise ValueError("invalid comment page")
            pos=(page-1)*size
            if pos and pos>=len(doc["comments"]):
                raise ValueError("outside comments")
            return dict(header,page=page,comments=[dict(c,field=f"comments/{pos+i}")
                       for i,c in enumerate(doc["comments"][pos:pos+size])])
        if field in ("title","text") or field=="summary" and "summary" in doc:
            text=doc[field]
        elif isinstance(field,str) and field.startswith("comments/") and field[9:].isdigit():
            index=int(field[9:])
            if index>=len(doc["comments"]):
                raise ValueError("missing comment")
            comment=doc["comments"][index]
            header.update(comment_id=comment["id"],parent_id=comment["parent_id"],comment_date=comment["date"])
            text=comment["text"]
        else:
            raise ValueError("invalid field")
        end=len(text) if end is None else end
        if not (type(start)==type(end)==int and 0<=start<=end<=len(text)):
            raise ValueError("outside text")
        return dict(header,field=field,start=start,end=end,length=len(text),quote=text[start:end])

    def verify(self,ref):
        view=self.read(ref["evidence_id"],ref["version"],field=ref["field"],start=ref["start"],end=ref["end"])
        if not view["quote"].strip() or any(view[k]!=ref[k] for k in (
                "evidence_id","version","digest","url","quote")) or any(
                    k in ref and ref[k]!=view.get(k) for k in ("parent_id","comment_id","source")):
            raise ValueError("citation mismatch")
        return view

    def project_result(self,call_id,*,hint="",limit=220,cache_hit=False,policy=None):
        """Apply an opt-in callable per stored document, defaulting to citations."""
        started=time.monotonic()
        if not 1<=limit<=2000:
            raise ValueError("invalid excerpt size")
        views=[]
        for link, doc in self.store.observation(call_id) or ():
            if policy is not None:
                candidate = policy(doc, hint=hint, limit=limit)
                if candidate is not None:
                    views.append(candidate)
                    continue
            parts=[("text",doc["text"]),("title",doc["title"])]
            parts.extend((f"comments/{i}",c["text"]) for i,c in enumerate(doc["comments"]))
            field,raw=next(((k,t) for k,t in parts if hint and hint in t),
                           next(((k,t) for k,t in parts if t),parts[0]))
            start=max(0,raw.find(hint)-limit//4) if hint else 0
            view=self._slice(doc,field=field,start=start,end=min(start+limit,len(raw)))
            view.update(locator=link["locator"],observed=link["observed"],title=view["title"][:90])
            views.append(view)
        if views:
            self.store.usage(call_id,"excerpt",view_bytes=len(encoded(views).encode()),cache_hit=int(cache_hit),
                             elapsed_ms=round(1000*(time.monotonic()-started)))
        return views

    def call_page(self, call_id, *, name="", hint="", page=1):
        """A candidate key is meaningful only with its task and receipt."""
        docs = self.store.observation(call_id)
        if docs is None:
            return {"gap":"no_saved_text"}
        if not docs:
            return {"total":0, "candidates":[], "next_page":None, "page":1}
        keys = self.short_keys({doc["evidence_id"] for _,doc in docs})
        if docs[0][1]["coverage"]["kind"] == "search":
            rows = [search_candidate(doc, hint=hint) for _,doc in docs]
            return self.candidates(rows, keys, name=name, hint=hint, page=page)
        if page != 1:
            raise ValueError("use excerpt for document pages")
        return {"documents":[{"key":keys[d["evidence_id"]], "title":d["title"][:90],
                               "url":d["url"], "version":d["version"], "coverage":d["coverage"],
                               **({"links":d["links"]} if d.get("links") else {})}
                              for _,d in docs]}

    def image(self,index,key,page):
        from base64 import b64encode
        doc,png=self.store.image(self.resolve(index,key))
        start=(page-1)*72000
        if not 0<=start<len(png):raise ValueError("outside image")
        return dict(key=key,version=doc["version"],url=doc["url"],coverage=doc["coverage"],
                    chunk=b64encode(png[start:start+72000]).decode("ascii"),
                    next_page=page+1 if start+72000<len(png) else None)

    def observe_usage(self,turn,*,input_tokens=None,cached_tokens=None,output_tokens=None,model_calls=None):
        self.store.usage(turn,"model",input_tokens=input_tokens,cached_tokens=cached_tokens,
                         output_tokens=output_tokens,model_calls=model_calls)

    @staticmethod
    def checkpoint(*,run,slot,committed,active_calls):
        if active_calls or not committed:
            raise ValueError("not a safe boundary")
        return {"run":run,"closed_slot":slot}

    @staticmethod
    def plan_compact(*,checkpoint,active_calls,used=None,window=None):
        safe=bool(checkpoint and active_calls==0)
        return {"safe_boundary":safe,"suggest":bool(safe and window and used and used/window>=0.8),
                "action":"advice_only","checkpoint":checkpoint}
