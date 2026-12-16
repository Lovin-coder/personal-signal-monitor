"""Read-only comparison of two PSM tasks. Only times, outcomes and IDs, never result text."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from contextlib import closing
import hashlib
import json
from pathlib import Path
from statistics import median
import sqlite3
import sys

if __package__:
    from .trial_stats import boundary
else:
    from trial_stats import boundary

ROOT = Path(__file__).resolve().parents[1]
BANK = "bank_and_cmb_internship"
WINTER = "winter_internship"
SKIPS = {"cache", "busy", "blocked", "stale"}
OK = {"success", "partial"}


def depth(note, key):
    """Recover the two exact m.detail variants before and after post versioning."""
    if not note:
        return "unclassified"
    for deep in (False, True):
        params = dict(feed_id=note, load_all_comments=deep)
        if deep:
            params.update(limit=20, click_more_replies=True, reply_limit=8, scroll_speed="normal")
        encoded = json.dumps(params, sort_keys=True, separators=(",", ":"))
        for prefix in ("", "post-v1/"):
            raw = (prefix + "xhs/get_feed_detail/" + encoded).encode()
            if hashlib.sha256(raw).hexdigest() == key:
                return "deep" if deep else "shallow"
    return "unclassified"


def snapshot(path):
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def exists(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def lag(values):
    return {"samples":len(values), "median_seconds":round(median(values),1) if values else None,
            "max_seconds":round(max(values),1) if values else None}


def ratio(count, denominator):
    return round(count/denominator, 4) if denominator else None


def turns(spans, since, cut, until):
    # The host's turn timestamps are integer seconds. Include the final second.
    if not isinstance(spans,list):
        raise ValueError("expected turn array")
    valid, crossed = [], 0
    for span in spans:
        if not isinstance(span,list) or len(span)!=3 or any(type(x) is not int for x in span):
            raise ValueError("invalid metadata")
        a,b,n = span
        if not 0 < a <= b < 10**10 or n < 0:
            raise ValueError("invalid interval")
        if b < since or a >= until:
            continue
        if a < since or b >= until or a < cut <= b:
            crossed += 1
            continue
        valid.append((a,b+1,n))
    return sorted(set(valid)),crossed


def bucket():
    return {"stats":Counter(), "notes":set(), "facts":set(), "added":set(),
            "repeat_facts":set(), "repeat_added":set(), "revisit_notes":set(),
            "useful_notes":set(), "lag_ingest":[], "lag_ack":[], "daily":defaultdict(Counter),
            "rounds":{}}


def format_bucket(d, reviews_ok, receipts_ok):
    c=d["stats"]
    rounds=list(d["rounds"].values())
    total=len(rounds)
    active=sum(v["mcp"]>0 for v in rounds)
    matched=[v for v in rounds if v["mcp"]==v["calls"] and v["mcp"]>0]
    fields=("mcp","calls","search","detail","deep","shallow","unclassified","other",
            "cache","busy","blocked","stale","partial","fail","unknown","first","repeat",
            "repeat_deep","repeat_with_credit","repeat_new_credit","delay_unknown","repeat_uncredited")
    out={k:c[k] for k in fields}
    out.update(turns=total, active_turns=active, signals_runs=c["runs"], partial_runs=c["partial_runs"],
               failed_runs=c["failed_runs"], no_run_turns=sum(not r["runs"] for r in rounds),
               mcp_per_turn=ratio(c["mcp"],total), mcp_per_active_turn=ratio(c["mcp"],active),
               deep_per_turn=ratio(c["deep"],total), deep_per_detail=ratio(c["deep"],c["detail"]),
               deep_per_active_turn=ratio(sum(v["deep"] for v in rounds if v["mcp"]),active),
               zero_mcp_turns=total-active,
               matched_active_turns=len(matched),
               deep_per_matched_active_turn=ratio(sum(r["deep"] for r in matched),len(matched)),
               transport_mismatch_turns=sum(r["mcp"]!=r["calls"] for r in rounds),
               distinct_notes=len(d["notes"]), revisited_notes=len(d["revisit_notes"]),
               credited_facts=len(d["facts"]), first_credited_facts=len(d["added"]),
               repeat_credited_facts=len(d["repeat_facts"]), repeat_first_facts=len(d["repeat_added"]),
               repeat_first_notes=len(d["useful_notes"]),
               repeat_new_credit_rate=ratio(c["repeat_new_credit"],c["repeat"]),
               daily={k:dict(v) for k,v in sorted(d["daily"].items())},
               by_turn={k:dict(v) for k,v in sorted(d["rounds"].items())})
    if not total:
        return {"turns":0,"insufficient_data":True}
    out["review_states"]=({k[7:]:n for k,n in c.items() if k.startswith("review_")} if reviews_ok else None)
    out["linked_events"]=c["linked"] if receipts_ok else None
    out["review_to_ingest"]=lag(d["lag_ingest"]) if receipts_ok else None
    out["ingest_to_ack"]=lag(d["lag_ack"]) if receipts_ok else None
    return out


def report(retrieval, signals, task, spans, since, cut, until):
    if task not in (BANK,WINTER) or not since < cut < until:
        raise ValueError("bad scope")
    start,split,end=(x.timestamp() for x in (since,cut,until))
    windows,crossed=turns(spans,start,split,end)
    parts={"before":bucket(),"after":bucket()}
    index=[]
    for a,b,n in windows:
        label=datetime.fromtimestamp(a,tz=since.tzinfo).isoformat()
        d=parts["before" if a < split else "after"]
        per=d["rounds"][label]=Counter(mcp=n)
        daily=d["daily"][label[:10]]
        daily.update(turns=1,mcp=n)
        d["stats"].update(mcp=n)
        index.append((a,b,d,per,daily))

    def match(t):
        hits=[x for x in index if x[0]<=t<x[1]]
        return hits[0][2:] if len(hits)==1 else None

    excluded=Counter()
    with closing(snapshot(retrieval)) as db, closing(snapshot(signals)) as ledger:
        observed=set()
        notes=set()
        assigned={}
        facts=defaultdict(set)
        for call,event in db.execute("""SELECT f.call_id,f.event_hash FROM findings f
               JOIN calls c ON c.id=f.call_id WHERE c.task=?""",(task,)):
            facts[call].add(event)
        query="""SELECT id,provider,tool,started,status,cache_key,note,finished FROM calls
                 WHERE task=? ORDER BY julianday(coalesce(finished, started)),id"""
        for row in db.execute(query,(task,)):
            t=boundary(row["started"]).timestamp()
            if t>=end:
                continue
            xhs=row["provider"]=="xhs"
            state=row["status"]
            note=row["note"] if xhs and row["tool"]=="get_feed_detail" else None
            success=state in OK
            if t<start:
                if success and note:
                    notes.add(note)
                if success and row["finished"] and boundary(row["finished"])<since:
                    observed.update(facts[row["id"]])
                continue
            selected=match(t)
            if not selected:
                if xhs and state not in SKIPS:
                    excluded["unmatched_xhs"]+=1
                continue
            d,per,daily=selected
            assigned[row["id"]]=d
            if state in SKIPS:
                if xhs:
                    d["stats"][state]+=1
                    per[state]+=1
                continue
            done=boundary(row["finished"]).timestamp() if row["finished"] else None
            phase_end=split if t<split else end
            eligible=success and done is not None and done < phase_end
            found=facts[row["id"]] if eligible else set()
            extra=found-observed
            if not xhs:
                observed.update(found)
                continue
            c=d["stats"]
            for counter in (c,per,daily):
                counter["calls"]+=1
                if note:
                    counter["detail"]+=1
                    counter[depth(note,row["cache_key"])]+=1
                else:
                    counter["search" if row["tool"]=="search_feeds" else "other"]+=1
            if not eligible:
                c["unknown" if success or state in ("unknown","running") else "fail"]+=1
                continue
            c["partial"]+=int(state=="partial")
            d["facts"].update(found)
            d["added"].update(extra)
            if note:
                d["notes"].add(note)
                if note in notes:
                    c["repeat"]+=1
                    per["repeat"]+=1
                    daily["repeat"]+=1
                    c["repeat_deep"]+=int(depth(note,row["cache_key"])=="deep")
                    d["revisit_notes"].add(note)
                    d["repeat_facts"].update(found)
                    d["repeat_added"].update(extra)
                    c["repeat_with_credit" if found else "repeat_uncredited"]+=1
                    if extra:
                        c["repeat_new_credit"]+=1
                        d["useful_notes"].add(note)
                        per["new_on_repeat"]+=len(extra)
                else:
                    c["first"]+=1
                notes.add(note)
            observed.update(found)

        for at,state in ledger.execute("SELECT at,status FROM runs WHERE task=?",(task,)):
            t=boundary(at).timestamp()
            if not start<=t<end:
                continue
            where=match(t)
            if not where:
                excluded["unmatched_runs"]+=1
                continue
            d,per,daily=where
            for counter in (d["stats"],per,daily):
                counter["runs"]+=1
                counter[state+"_runs"]+=1

        reviews_ok=exists(db,"note_reviews")
        receipts_ok=reviews_ok and exists(ledger,"watch_receipts")
        if reviews_ok:
            for row in db.execute("""SELECT origin,ticket,observed_at,kind,decision,decided_at
                                     FROM note_reviews WHERE task=?""",(task,)):
                t=boundary(row["observed_at"]).timestamp()
                if not split<=t<end:
                    continue
                d=parts["after"]
                c=d["stats"]
                if assigned.get(row["origin"]) is not d:
                    excluded["shared_or_unmatched_reviews"]+=1
                    continue
                decision=row["decision"] if row["decided_at"] and boundary(row["decided_at"])<until else "pending"
                c["review_"+row["kind"]+"_"+decision]+=1
                if not receipts_ok:
                    continue
                # Match the actual receipt to the exact run and business object.
                # The current state is not necessarily the state at the window end.
                for rec in ledger.execute("""SELECT r.at,a.state,a.updated_at FROM watch_receipts w
                      JOIN runs r ON r.id=w.run_id AND r.task=w.task
                      LEFT JOIN alerts a ON a.id=(SELECT max(b.id) FROM alerts b JOIN evidence e
                        ON b.evidence_id=e.id WHERE e.first_run=r.id AND b.object_id=w.object_id)
                      WHERE w.task=? AND w.ticket=?""",(task,row["ticket"])):
                    ingested=boundary(rec["at"]).timestamp()
                    if ingested>=end or ingested<t-1:
                        c["delay_unknown"]+=1
                        continue
                    c["linked"]+=1
                    d["lag_ingest"].append(max(0,ingested-t))
                    if rec["state"]=="acknowledged":
                        confirmed=boundary(rec["updated_at"]).timestamp()
                        if ingested <= confirmed < end:
                            d["lag_ack"].append(confirmed-ingested)
                            continue
                    c["delay_unknown"]+=1

    result={"task":task,"since":since.isoformat(),"cut":cut.isoformat(),
            "until_exclusive":until.isoformat(),"cross_boundary_turns":crossed,
            "excluded":dict(excluded)}
    for key,d in parts.items():
        result[key]=format_bucket(d,key=="after" and reviews_ok,key=="after" and receipts_ok)
    return result


def main():
    cli=argparse.ArgumentParser(description="只读核对小红书检索分工改造前后。标准输入为自动回合时间与调用数。")
    cli.add_argument("--task",required=True,choices=(BANK,WINTER))
    for name in ("since","cut","until"):
        cli.add_argument("--"+name,required=True,type=boundary)
    cli.add_argument("--retrieval",type=Path,default=ROOT/"runtime/retrieval.sqlite3")
    cli.add_argument("--signals",type=Path,default=ROOT/"runtime/signals.sqlite3")
    args=cli.parse_args()
    try:
        spans=json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        print(json.dumps(report(args.retrieval,args.signals,args.task,spans,
                                args.since,args.cut,args.until),ensure_ascii=False))
    except (ValueError,TypeError,KeyError,sqlite3.Error,OSError,argparse.ArgumentTypeError) as exc:
        print("复查对照数据不足，请核对台账、时区与自动回合元数据。"+type(exc).__name__,file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
