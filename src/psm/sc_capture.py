"""Offline SC evidence sink. The caller supplies both paths, never a tool request."""
from contextlib import closing
from pathlib import Path
import sqlite3

from . import research_policy, research_scope, retrieval
from .evidence_store import EvidenceStore, digest
from .sc_jobs import TASK


class Trial:
    def __init__(self, gateway, path, req):
        self.scope = research_scope.resolve(TASK, req.get("scope"))
        allowed = {*research_policy.EVIDENCE_WEB,"context","brief","page","read","excerpt","verify","image","_bailian","_source"}
        if (req["task"] != TASK or not self.scope or req["op"] not in allowed
                or req.get("announcement_gap")):
            raise ValueError("SC trial requires a bound public request")
        self.gateway, self.path = Path(gateway), Path(path)
        if (self.path.resolve() == self.gateway.resolve() or self.path.is_symlink()
                or (self.path.exists() and self.gateway.exists() and self.path.samefile(self.gateway))):
            raise ValueError("trial store must be separate")
        self.op = req["op"]
        if self.op=="_source":
            self.pair=(req["provider"],req["tool"])
            if self.pair not in research_policy.PERIODIC_SOURCES or not research_policy.periodic_source(TASK,*self.pair):
                raise ValueError("unsupported SC source")
        elif self.op=="_bailian":
            self.pair=("bailian","bailian_web_search")
        else:
            self.pair=research_policy.EVIDENCE_WEB.get(self.op)
        identity = digest(str(self.gateway.resolve()))
        if self.path.exists():
            with closing(EvidenceStore(self.path,TASK).connect()) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sc_trial'").fetchone() or not db.execute(
                        "SELECT 1 FROM sc_trial WHERE gateway=?", (identity,)).fetchone():
                    raise ValueError("not this gateway's trial store")
        elif self.pair:
            # Reserve only a new, named output file before any real admission.
            self.path.touch(exist_ok=False)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.executescript(retrieval.SCHEMA)
                db.execute("CREATE TABLE sc_trial(gateway TEXT PRIMARY KEY)")
                db.execute("INSERT INTO sc_trial VALUES(?)",(identity,))

    def sync(self, cid, *, claimed=False):
        """Mirror one authorized receipt, with no cached payload, quota or lease transfer."""
        if not self.pair:
            raise ValueError("local reads cannot authorize capture")
        provider,tool = self.pair
        with closing(EvidenceStore(self.gateway,TASK).connect()) as source:
            source.execute("BEGIN")
            if not research_scope.owns(source,self.scope,cid):
                raise ValueError("foreign receipt")
            row = source.execute("""SELECT id,task,provider,tool,started,status,cache_key,note,expires,
                                   finished,origin FROM calls WHERE id=? AND task=? AND provider=? AND tool=?""",
                                 (cid,TASK,provider,tool)).fetchone()
            if not row or (claimed and (row["status"]!="running" or not source.execute(
                    "SELECT 1 FROM search_reservations WHERE call_id=? AND claimed=1",(cid,)).fetchone())):
                raise ValueError("missing admitted receipt")
            data = dict(row)
            if row["origin"] and not research_scope.owns(source,self.scope,row["origin"],cache_source=True):
                data["origin"] = None
        with closing(EvidenceStore(self.path,TASK).connect(True)) as dest, dest:
            dest.execute("BEGIN IMMEDIATE")
            old = dest.execute("SELECT status FROM calls WHERE id=?", (cid,)).fetchone()
            if old:
                if not research_scope.owns(dest,self.scope,cid) or old["status"] not in ("running",row["status"]):
                    raise ValueError("receipt mismatch")
                dest.execute("UPDATE calls SET status=?,finished=? WHERE id=?",(row["status"],row["finished"],cid))
            else:
                dest.execute("""INSERT INTO calls(id,task,provider,tool,started,status,cache_key,note,expires,finished,origin)
                             VALUES(:id,:task,:provider,:tool,:started,:status,:cache_key,:note,:expires,:finished,:origin)""",data)
                research_scope.attach(dest,self.scope,cid)
