"""Closed, deterministic, synthetic-only export. No inputs from operational state."""
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from psm.ops_snapshot import contract, validate

def time_at(t):
    return "2032-04-09T"+t+"+08:00"

def case(seed,**values):
    row=dict(version="v1",case_id="X"+hashlib.sha256(("sample-"+str(seed)).encode()).hexdigest()[:8],
             as_of=time_at("11:17:00"),observed_at=time_at("11:16:30"),generation=4,
             window=dict(start=time_at("10:55:00"),end=time_at("11:10:00")),
             host=dict(online=True,triggered=True,coverage="complete"),
             executor=dict(state="idle",manual_stop=False),
             progress=dict(waiting=False,not_before="na",last_progress_at=time_at("11:15:00")),
             retrieval=dict(admission="granted",inflight=0,unresolved=0,receipt="success",receipt_generation=4,
                            match="unique",duplicate=False),
             evidence=dict(coverage="complete",items=0),
             business=dict(ledger="committed",page="na",notification="silent"))
    for key,value in values.items():
        if isinstance(value,dict):row[key].update(value)
        else:row[key]=value
    return validate(row)

def samples():
    blank=dict(evidence=dict(coverage="na",items="na"),business=dict(ledger="na",page="na",notification="na"))
    none=dict(admission="na",inflight=0,unresolved=0,receipt="none",receipt_generation="na",match="none")
    absent=dict(**blank,retrieval=none,progress=dict(last_progress_at="na"))
    waiting=dict(waiting=True,not_before=time_at("11:22:00"))
    actual=dict(evidence=dict(items=2),business=dict(page="current",notification="confirmed"))
    pending=dict(unresolved=1,inflight=0)
    rows=[
        case(11),case(12,**actual),case(13,**absent,host=dict(triggered=False)),
        case(14,**absent,host=dict(online=False,triggered=False)),
        case(15,**absent,host=dict(coverage="partial",triggered="unobserved")),
        case(16,**absent,host=dict(online="unknown",triggered=False)),
        case(17,**absent,observed_at=time_at("11:11:59"),host=dict(triggered=False)),
        case(18,**blank,executor=dict(state="running"),retrieval=dict(none,admission="granted",inflight=1)),
        case(19,**absent,executor=dict(state="stopped",manual_stop=True)),
        case(20,**blank,retrieval=dict(none,admission="quota")),
        case(21,**blank,retrieval=pending),
        case(22,**blank,retrieval=dict(pending,receipt_generation=3)),
        case(23,**blank,retrieval=dict(pending,match="conflict")),
        case(24,**blank,retrieval=dict(none,unresolved=1,admission="granted")),
        case(25,**actual,retrieval=dict(duplicate=True)),
        case(26,business=dict(page="behind"),evidence=dict(items=1)),
        case(27,business=dict(notification="uncertain",page="current"),evidence=dict(items=2)),
        case(28,evidence=dict(coverage="partial",items=0)),
        case(29,business=dict(ledger="failed",notification="na")),
        case(30,**blank,progress=waiting,retrieval=none),
        case(31,**blank,executor=dict(state="running")),
        case(32,**blank,executor=dict(state="stopped",manual_stop=True),retrieval=dict(pending,receipt="unknown")),
        case(33,executor=dict(manual_stop="unknown")),
        case(34,observed_at=time_at("11:12:00")),
        case(35,**blank,retrieval=dict(pending,receipt_generation="unobserved")),
        case(36,business=dict(notification="pending",page="current"),evidence=dict(items=1)),
        case(37,evidence=dict(items="unobserved",coverage="unknown")),
        case(38,**blank,retrieval=dict(pending,unresolved=2,match="conflict")),
    ]
    return sorted(rows,key=lambda r:r["case_id"])

def bundle():
    return {"contract.json":json.dumps(contract(),ensure_ascii=False,indent=2)+"\n",
            "cases.jsonl":"".join(json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n" for row in samples())}

if __name__=="__main__":
    data=bundle()
    print(json.dumps({name:hashlib.sha256(body.encode()).hexdigest() for name,body in data.items()}))
