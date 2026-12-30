"""Narrow local observation for six deployed public workflows. No execution interface."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import time
import re
import sqlite3
from pathlib import Path

from .ops_snapshot import FIELDS, validate

BEIJING = timezone(timedelta(hours=8))
FORMAT = "l5-readonly-1"
TASKS = ("sichuan_talent_introduction", "state_owned_recruitment", "high_match_job_scan",
         "bank_and_cmb_internship", "winter_internship", "interview_inbox")
IDS = tuple(f"X{i:08x}" for i in range(1, 7))
PHASES = {"before_first", "waiting", "active", "closed", "incomplete", "unobserved"}
EARLY = timedelta(minutes=10)
GRACE = timedelta(minutes=20)
UNSEEN = "unobserved"
NA = "na"
HOST_FIELDS = ("status", "kind", "last_run_at", "next_run_at", "next_run_nominal_at", "rrule")
LOCAL_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, AttributeError,
                sqlite3.Error, RecursionError)
REQUIRED_CHECKS = (
    frozenset(),
    {"identity", "allocation", "channel", "review"},
    {"identity", "cross_task", "qualification", "review"},
    {"revision", "reply", "stage", "watch"},
    {"terms", "housing", "channel", "watch", "review"},
    {"public_only", "source", "uncertainty"},
)


def stamp(t):
    return t.astimezone(BEIJING).isoformat(timespec="seconds")


def millis(value):
    if value is None:
        return None
    if type(value) is not int or not 10**12 <= value < 10**13:
        raise ValueError("invalid clock")
    return datetime.fromtimestamp(value / 1000, BEIJING)


def parse(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() != timedelta(hours=8):
        raise ValueError("expected a Beijing timestamp")
    return t


def check_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("source unavailable")


def snapshot(path, limit):
    check_file(path)
    stat = path.stat()
    if stat.st_size > limit:
        raise ValueError("summary too large")
    data = json.loads(path.read_bytes())
    after = path.stat()
    if not isinstance(data, dict) or (stat.st_ino, stat.st_size, stat.st_mtime_ns) != (
            after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("unstable summary")
    return data, datetime.fromtimestamp(stat.st_mtime, BEIJING)


def paths(runtime, index):
    if index == 0:
        d = runtime / "l37-sc"
        return d / "长期规则核验.json", d / "state.json"
    d = runtime / "periodic" / TASKS[index]
    return d / "binding.json", d / "state.json"


def binding(path):
    # Only the binding number is used. No automation.toml or prompt access.
    data, _ = snapshot(path, 16384)
    result = data["id"]
    if not isinstance(result, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", result):
        raise ValueError("bad binding")
    return result


def open_readonly(path, columns):
    check_file(path)
    # Do not cause recovery or create WAL sidecars for an offline database.
    with path.open("rb") as f:
        header = f.read(20)
    if header[:16] != b"SQLite format 3\x00":
        raise ValueError("not a host store")
    if header[18:20] == b"\x02\x02":
        for ext in ("-wal", "-shm"):
            check_file(Path(str(path) + ext))
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        def allow(action, table, column, schema, source):
            if action == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if (action == sqlite3.SQLITE_READ and schema == "main" and source is None
                    and column in columns.get(table, ())):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        db.set_authorizer(allow)
        deadline = time.monotonic() + .1
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 500)
        return db
    except Exception:
        db.close()
        raise


def host_rows(path, keys):
    rows = {}
    with closing(open_readonly(path, {"automations":{"id", *HOST_FIELDS}})) as db:
        for index, key in keys.items():
            try:
                matches = db.execute("SELECT " + ",".join(HOST_FIELDS) +
                                     " FROM automations WHERE id=? LIMIT 2", (key,)).fetchall()
            except LOCAL_ERRORS:
                continue
            if len(matches) == 1 and matches[0]["kind"] == "heartbeat":
                rows[index] = dict(matches[0])
    return rows


@dataclass(frozen=True)
class Schedule:
    hours: tuple
    minute: int
    nominal: datetime
    upcoming: datetime
    last: datetime | None

    @classmethod
    def read(cls, host):
        parts = host["rrule"].removeprefix("RRULE:").split(";")
        values = dict(p.split("=", 1) for p in parts)
        if (len(values) != len(parts) or values.pop("FREQ") != "DAILY"
                or values.pop("BYSECOND", "0") != "0" or values.keys() != {"BYHOUR","BYMINUTE"}):
            raise ValueError("unsupported schedule")
        hours = tuple(sorted(int(h) for h in values["BYHOUR"].split(",")))
        minute = int(values["BYMINUTE"])
        nominal = millis(host["next_run_nominal_at"])
        upcoming = millis(host["next_run_at"])
        if (not nominal or not upcoming or len(set(hours)) != len(hours)
                or not 0 <= hours[0] <= hours[-1] <= 23 or nominal.hour not in hours
                or nominal.minute != minute or nominal.second or nominal.microsecond
                or not nominal-EARLY <= upcoming < nominal+GRACE):
            raise ValueError("inconsistent schedule")
        return cls(hours, minute, nominal, upcoming, millis(host["last_run_at"]))

    def prior(self, t):
        return max(s for day in (-1, 0) for h in self.hours
                   if (s := (t + timedelta(days=day)).replace(hour=h, minute=self.minute,
                                                              second=0, microsecond=0)) <= t)

    def aligns(self, t):
        return t == self.prior(t)


def missing(index):
    return dict(case_id=IDS[index], version="v1", phase=UNSEEN)


def blank(index, slot, at, phase):
    # Numeric spelling of the verified local schedule slot, never a receipt/owner generation.
    row = dict(case_id=IDS[index], version="v1", phase=phase, generation=int(slot.strftime("%Y%m%d%H%M")),
               as_of=stamp(at), observed_at=stamp(at),
               window=dict(start=stamp(slot-EARLY), end=stamp(slot+GRACE)))
    for name, spec in FIELDS.items():
        if name not in row:
            row[name] = dict.fromkeys(spec, UNSEEN)
    if index == 2:
        row["business"]["notification"] = NA  # public shortlist, no business mail
    if index == 3:
        row["business"]["page"] = NA  # progress-only workflow
    if index == 5:
        row["business"] = dict.fromkeys(row["business"], NA)
    return row


def number(value):
    return value if type(value) is int and 0 <= value <= 2**53-1 else UNSEEN


def progress(row, record, index):
    """Use only explicit per-slot summaries. Never read individual requests or business content."""
    metrics = record.get("metrics", {})
    if not isinstance(metrics, dict):
        raise ValueError("bad counters")
    ret = row["retrieval"]
    business = row["business"]
    outcome = record.get("outcome")
    unsettled = False
    if type(record.get("manual_stop")) is bool:
        row["executor"]["manual_stop"] = record["manual_stop"]
        if record["manual_stop"]:
            row["executor"]["state"] = "stopped"
            row["phase"] = "incomplete"
    if index == 0:
        statuses = metrics.get("statuses", {})
        if not isinstance(statuses,dict):
            raise ValueError("invalid status summary")
        if ("statuses" in metrics and all(number(n)!=UNSEEN for n in statuses.values())
                and number(metrics.get("calls")) == sum(statuses.values())):
            ret["inflight"] = number(statuses.get("running", 0))
            ret["unresolved"] = number(statuses.get("unknown", 0))
        if number(statuses.get("quota")) not in (0, UNSEEN):
            ret["admission"] = "quota"
        duplicate = number(metrics.get("duplicate_requests"))
        runs = metrics.get("runs")
        if isinstance(runs, list) and len(runs) == 1 and isinstance(runs[0], dict):
            scan = runs[0]
            if scan.get("status") in ("ok", "partial", "failed"):
                business["ledger"] = "committed"
            if (scan.get("alerts")==0 and metrics.get("uncertain")==0 and metrics.get("pending")==0
                    and scan.get("status")=="ok" and row["phase"]=="closed"):
                business["notification"]="silent"
        if number(metrics.get("uncertain")) not in (0, UNSEEN):
            business["notification"] = "uncertain"
        elif number(metrics.get("pending")) not in (0, UNSEEN):
            business["notification"] = "pending"
        if "coverage_facts" in metrics:
            row["evidence"]["items"] = number(metrics.get("captured"))
        elif number(record.get("matched")) not in (UNSEEN,0):
            row["evidence"]["items"] = record["matched"]
        if number(metrics.get("duplicate_alerts")) not in (0, UNSEEN):
            duplicate = 1
    else:
        # periodic.metrics counts running + unknown. Only a zero uniquely determines both.
        total = number(metrics.get("unresolved"))
        if total == 0:
            ret["inflight"] = ret["unresolved"] = 0
        elif total != UNSEEN:
            unsettled = True
        duplicate = number(metrics.get("duplicates"))
        if index != 5 and number(metrics.get("scans")) == 1:
            business["ledger"] = "committed"
        row["evidence"]["items"] = number(metrics.get("captured"))
    if duplicate != UNSEEN:
        ret["duplicate"] = duplicate > 0
    if "attempts" in metrics and number(metrics["attempts"]) not in (0,UNSEEN) and ret["admission"] == UNSEEN:
        ret["admission"] = "granted"
    checks = record.get("checks", {})
    if not isinstance(checks,dict):
        raise ValueError("invalid checks")
    if (unsettled or "fail" in checks.values() or record.get("pending") or ret["duplicate"] is True
            or ret["unresolved"] not in (0, UNSEEN) or ret["inflight"] not in (0, UNSEEN)
            or business["notification"] in ("uncertain","pending")
            or (index != 5 and business["ledger"] != "committed")):
        if row["phase"]=="closed":
            row["phase"]="incomplete"
    if outcome == "partial" or record.get("incomplete") or record.get("gaps") or "gap" in checks.values():
        row["evidence"]["coverage"] = "partial"
        if row["phase"]=="closed":
            row["phase"]="incomplete"
    if record.get("ended"):
        ended = parse(record["ended"])
        if not parse(row["window"]["start"])<=ended<=parse(row["as_of"]):
            raise ValueError("inconsistent end")
        row["progress"]["last_progress_at"] = stamp(ended)


def complete_material(index, record):
    """Independently of whether a later dispatch has settled."""
    metrics = record.get("metrics", {})
    checks = record.get("checks", {})
    if (record.get("outcome") != "ok" or record.get("incomplete") or record.get("gaps")
            or record.get("critical") or record.get("pending") or record.get("manual_stop")
            or any(v in ("gap","fail") for v in checks.values())):
        return False
    if index == 0:
        obs = record.get("observations", {})
        return (isinstance(obs,dict) and set(record.get("coverage",[])) == {"成都","绵阳","南充","德阳"}
                and number(obs.get("jobs")) != UNSEEN and obs["jobs"] == number(obs.get("checked"))
                and number(obs.get("fields")) != UNSEEN and obs["fields"] == number(obs.get("cited"))
                and number(record.get("bound_results")) not in (0,UNSEEN))
    facts=metrics.get("coverage_facts",{})
    if (facts.get("empty") is True and not facts.get("gaps") and facts.get("received")==0
            and number(facts.get("searches")) not in (0,UNSEEN) and metrics.get("new_items")==0
            and number(metrics.get("scans"))==int(index!=5)
            and not metrics.get("has_hits") and "pass" in checks.values()
            and all(checks.get(k)=="pass" or (checks.get(k)=="unknown" and k in record.get("not_applicable",[]))
                    for k in REQUIRED_CHECKS[index])):
        return True
    kinds = {1: ("web_bodies",), 2: ("web_bodies",), 3: ("details",),
             4: ("details",), 5: ("web_bodies","details")}
    return (all(checks.get(k)=="pass" for k in REQUIRED_CHECKS[index])
            and number(metrics.get("scans")) == int(index!=5)
            and number(metrics.get("captured")) not in (0,UNSEEN)
            and any(number(metrics.get(k)) not in (0,UNSEEN) for k in kinds[index]))


def unresolved_only(index, record, row, committed):
    """Retain the contradiction only with independent run and gateway corroboration."""
    metrics = record.get("metrics", {})
    ret = row["retrieval"]
    return (index in (1,2,3,4) and committed is True
            and record.get("phase")=="finished" and row["phase"]=="incomplete"
            and ret["inflight"]==0 and ret["duplicate"] is False
            and number(metrics.get("unresolved")) not in (0,UNSEEN)
            and ret["unresolved"]==metrics["unresolved"]
            and row["business"]["notification"] in ("silent","confirmed",NA))


CALLS = {"calls":{"task","ROWID","status","started","finished"}}
LEDGER = {"runs":{"id","task","at","status","new_items","alerts"},
          "hits":{"run_id"}, "alerts":{"evidence_id","state"},
          "evidence":{"id","first_run"}}


def gateway_status(path, task, after, lower, at, row):
    # Do not inspect cached payloads, original arguments, provider responses or event logs.
    with closing(open_readonly(path,CALLS)) as db:
        calls=db.execute("""SELECT status,started,finished FROM calls
                            WHERE task=? AND rowid>? ORDER BY rowid LIMIT 257""",(task,after)).fetchall()
    if not calls or len(calls)>256:
        return
    starts=[parse(c["started"]) for c in calls]
    if min(starts)<lower or max(starts)>at:
        return
    ret=row["retrieval"]
    states=[c["status"] for c in calls]
    ret["inflight"]=states.count("running")
    ret["unresolved"]=states.count("unknown")
    if "quota" in states:
        ret["admission"]="quota"
    elif any(v in ("success","partial","running") for v in states):
        ret["admission"]="granted"
    elif set(states)=={"blocked"}:
        ret["admission"]="denied"
    if len(calls)==1 and states[0] in ("success","error","timeout","restricted","quota") and calls[0]["finished"]:
        ret["receipt"]="success" if states[0]=="success" else "failed"
    if ret["inflight"]:
        row["executor"]["state"]="running"
    finished=[parse(c["finished"]) for c in calls if c["finished"] and c["status"]=="success"]
    if finished and lower<=max(finished)<=at:
        row["progress"]["last_progress_at"]=stamp(max(finished))
        row["observed_at"]=max(row["observed_at"],stamp(max(finished)))


def ledger_status(path, index, after, lower, at, row, reported_ok):
    with closing(open_readonly(path,LEDGER)) as db:
        runs=db.execute("""SELECT id,at,status,new_items,alerts FROM runs
                           WHERE task=? AND id>? ORDER BY id LIMIT 2""",(TASKS[index],after)).fetchall()
        if not runs or any(not lower<=parse(r["at"])<=at for r in runs):
            return
        if len(runs)>1:
            row["retrieval"]["duplicate"]=True
            row["phase"]="incomplete"
            return
        run=runs[0]
        if run["status"] not in ("ok","partial","failed"):
            return
        business=row["business"]
        business["ledger"]="committed"
        if run["status"]!="ok":
            row["phase"]="incomplete"
            row["evidence"]["coverage"]="partial" if run["status"]=="partial" else UNSEEN
        if not db.execute("SELECT run_id FROM hits WHERE run_id=? LIMIT 1",(run["id"],)).fetchone():
            if run["new_items"]==0:
                business["page"]=NA
        if index==2:
            return run["status"]=="ok"
        alerts=db.execute("""SELECT a.state FROM evidence e JOIN alerts a ON e.id=a.evidence_id
                             WHERE e.first_run=? LIMIT 257""",(run["id"],)).fetchall()
        states=[r[0] for r in alerts]
        if "uncertain" in states:
            business["notification"]="uncertain"
        elif "pending" in states or "claimed" in states:
            business["notification"]="pending"
        elif len(states)<=256 and business["notification"] not in ("uncertain","pending"):
            if not states and run["alerts"]==0 and reported_ok and run["status"]=="ok":
                business["notification"]="silent"
            elif states and set(states)=={"acknowledged"} and len(states)==run["alerts"]:
                business["notification"]="confirmed"
        if business["notification"] in ("pending","uncertain") and row["phase"]=="closed":
            row["phase"]="incomplete"
        return run["status"]=="ok"


def supplement(runtime,index,row,record,slot,at):
    before=record.get("before",{})
    if not isinstance(before,dict):
        return
    total=number(record.get("metrics",{}).get("unresolved"))
    if row["phase"]=="active" or (index and total not in (UNSEEN,0)):
        low=number(before.get("seq" if index else "high"))
        if low!=UNSEEN:
            try:
                gateway_status(runtime/"retrieval.sqlite3",TASKS[index],low,slot-EARLY,at,row)
            except LOCAL_ERRORS:
                pass
    low=number(before.get("last" if index else "highrun"))
    if index!=5 and low!=UNSEEN:
        try:
            return ledger_status(runtime/"signals.sqlite3",index,low,slot-EARLY,at,row,
                                 record.get("reported_outcome",record.get("outcome"))=="ok" and not record.get("manual_stop"))
        except LOCAL_ERRORS:
            pass


def slot_for(record, index, schedule):
    tag = record["run"]
    prefix = "cycle-" if index else "sc37-"
    if not re.fullmatch(prefix+r"[0-9]{8}-[0-9]{4}", tag):
        raise ValueError("invalid slot key")
    slot = datetime.strptime(tag[len(prefix):],"%Y%m%d-%H%M").replace(tzinfo=BEIJING)
    if not schedule.aligns(slot) or (not index and parse(record["slot"]) != slot):
        raise ValueError("conflicting slot")
    return slot


def observe(index, host, state, modified, at, runtime=None):
    schedule = Schedule.read(host)
    if host["status"] != "ACTIVE":
        return blank(index,schedule.nominal,at,UNSEEN)
    if index and state.get("task") != TASKS[index]:
        raise ValueError("wrong summary")
    records = state.get("rounds", []) if not index else []
    if not isinstance(records,list):
        raise ValueError("invalid records")
    record = state.get("current") or (records[-1] if records else None)
    if state.get("mode") not in ("trial","accepted","assessing","stopped"):
        raise ValueError("invalid state")
    slot = slot_for(record,index,schedule) if record else None
    first = parse(state["first"]) if not index else slot
    if not first:
        # The initial L4 state is written before its first eligible trigger.
        first = min(d for offset in (0,1) for h in schedule.hours
                    if (d := (modified + timedelta(days=offset)).replace(hour=h,minute=schedule.minute,
                                                                          second=0,microsecond=0)) >= modified)
    if not schedule.aligns(first) or (slot and slot<first):
        raise ValueError("inconsistent deployment")
    triggered = schedule.last if schedule.last and schedule.last <= at else None
    last_slot = schedule.prior(triggered+EARLY) if triggered else None
    if last_slot and (last_slot < first or (last_slot+GRACE <= triggered and last_slot!=slot)):
        last_slot = None
    if not slot and not last_slot and at < min(first,schedule.upcoming):
        if first != schedule.nominal:
            return blank(index,schedule.nominal,at,UNSEEN)
        row = blank(index,first,at,"before_first")
        row["progress"].update(waiting=True,not_before=stamp(schedule.upcoming))
        row["executor"]["state"]=NA
    else:
        due = schedule.prior(at)
        if at >= schedule.upcoming:
            due = max(due,schedule.nominal)
        focus = max(t for t in (due,last_slot,slot) if t is not None and t <= at+EARLY)
        if slot is not None and slot > at+EARLY:
            raise ValueError("future activity")
        if slot is not None and slot == focus:
            phase = record.get("phase") if index else record.get("state")
            if (phase in ("finished","done") and record.get("outcome")=="ok"
                    and not record.get("incomplete") and slot==last_slot and state.get("mode")!="stopped"):
                stage = "closed"
            elif phase in ("collecting","collect","cleared","recorded"):
                stage = "active"
            elif phase in ("partial","failed","finished","stopped","done"):
                stage = "incomplete"
            else:
                stage = UNSEEN
            row = blank(index,slot,at,stage)
            if stage==UNSEEN:
                return row
            if phase=="stopped":
                row["executor"]["state"]="stopped"
            if stage=="active":
                if modified>at+timedelta(seconds=1) or modified<slot-EARLY:
                    raise ValueError("unreliable snapshot time")
                row["observed_at"]=stamp(min(at,modified))
            progress(row,record,index)
            if not index and sum(1 for item in records if item.get("run")==record["run"])>1:
                row["retrieval"]["duplicate"]=True
                row["phase"]="incomplete"
            committed=supplement(runtime,index,row,record,slot,at) if runtime else None
            if (stage=="closed" and complete_material(index,record)
                    and (row["phase"]=="closed" or unresolved_only(index,record,row,committed))):
                row["evidence"]["coverage"]="complete"
            if row["phase"]=="closed":
                row["executor"]["state"]="idle"
                row["progress"]["waiting"]=False
                row["progress"]["not_before"]=NA
        elif index==5 and schedule.upcoming>at:
            # Only public preparation is monitored. An inbox heartbeat alone is not public work.
            row=blank(index,schedule.nominal,at,"waiting")
            row["progress"].update(waiting=True,not_before=stamp(schedule.upcoming))
        elif at < focus+GRACE:
            row=blank(index,focus,at,"waiting")
            row["progress"].update(waiting=True,not_before=stamp(schedule.upcoming if focus==schedule.nominal and schedule.upcoming>at else focus+GRACE))
        else:
            row=blank(index,focus,at,"incomplete")
        if focus==last_slot and (index!=5 or slot==focus):
            row["host"]["triggered"]=True
        if slot is not None and slot<focus and row["phase"]=="incomplete":
            row["observed_at"]=stamp(modified) if modified<at else UNSEEN
    # A matched positive launch covers that one slot. There is no negative online census.
    row["host"]["coverage"]="complete" if row["host"]["triggered"] is True and row["phase"]!="waiting" else "partial"
    return row


def verify(envelope):
    if (set(envelope)!={"version","as_of","records"} or envelope["version"]!=FORMAT
            or type(envelope["records"])!=list or len(envelope["records"])!=6):
        raise ValueError("invalid packet")
    if stamp(parse(envelope["as_of"]))!=envelope["as_of"]:
        raise ValueError("invalid time")
    for index,row in enumerate(envelope["records"]):
        if row==missing(index):
            continue
        if (row["case_id"]!=IDS[index] or row["phase"] not in PHASES
                or row["as_of"]!=envelope["as_of"]):
            raise ValueError("invalid observation")
        validate({k:v for k,v in row.items() if k!="phase"})
    return envelope


def export(runtime, host, at=None):
    return _export(runtime,host,at)


def _export(runtime,host,at,*,states=None):
    at=(at or datetime.now(BEIJING)).astimezone(BEIJING).replace(microsecond=0)
    keys={}
    for i in range(6):
        try:
            keys[i]=binding(paths(runtime,i)[0])
        except LOCAL_ERRORS:
            pass
    keys={i:k for i,k in keys.items() if list(keys.values()).count(k)==1}
    observations=host_rows(host,keys)
    records=[]
    for i in range(6):
        try:
            state,modified=snapshot(paths(runtime,i)[1],8_000_000)
            row=observe(i,observations[i],state,modified,at,runtime)
            verify_row={k:v for k,v in row.items() if k!="phase"}
            validate(verify_row)
            if states is not None:states[i]=state
        except LOCAL_ERRORS:
            try:
                slot=Schedule.read(observations[i]).nominal
                row=blank(i,slot,at,UNSEEN)
                row["observed_at"]=UNSEEN
            except LOCAL_ERRORS:
                row=missing(i)
        records.append(row)
    return verify(dict(version=FORMAT,as_of=stamp(at),records=records))


# v2 reports current admission protection separately from the latest public window.
V2 = "l5-readonly-2"
_GATE = {"calls": CALLS["calls"] | {"id","tool","cache_key"},
         "receipt_counts":{"call_id","received","accepted","stage","reason"}}


def _unseen():
    return dict(stage="unknown",reason="unknown",**dict.fromkeys(
        ("received","accepted","rejected","blocking","isolated","next_allowed"),UNSEEN))


def _gate(runtime,index,after,at,lower):
    """The same reviewed ID list as the runner. No trace, time or expiry heuristic."""
    from hashlib import sha256
    from .receipt_counts import TOOLS
    binding_file=paths(runtime,index)[0]
    if index:
        registered,_=snapshot(binding_file,16384)
        prior=registered["prior_unknown"]
        if registered.get("task",TASKS[index])!=TASKS[index] or not isinstance(prior,list) or not all(
                isinstance(k,str) and re.fullmatch("[a-f0-9]{64}",k) for k in prior):
            raise ValueError("invalid exception list")
    else:
        base,_=snapshot(binding_file.parent/"baseline.json",8000000)
        prior=base["snapshot"]["unknown"]
        if not isinstance(prior,dict):raise ValueError("invalid baseline")
    task=TASKS[index]
    with closing(open_readonly(runtime/"retrieval.sqlite3",_GATE)) as db:
        # Single read snapshot. No schema initialization, backfill or access to archive bodies.
        query="""SELECT c.id,c.cache_key,c.status,c.tool,c.started,c.finished,c.rowid AS seq,
                 {} FROM calls c {} WHERE c.task=? AND
                 (c.status IN ('unknown','running') OR c.rowid>?) ORDER BY c.rowid LIMIT 513"""
        args=(task,after if after!=UNSEEN else 2**63-1)
        try:
            rows=db.execute(query.format("o.received,o.accepted,o.stage,o.reason",
                       "LEFT JOIN receipt_counts o ON o.call_id=c.id"),args).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table: receipt_counts" not in str(exc):raise
            rows=db.execute(query.format("NULL AS received,NULL AS accepted,NULL AS stage,NULL AS reason",""),args).fetchall()
    if len(rows)>512 or len({r["id"] for r in rows})!=len(rows):raise ValueError("ambiguous rows")
    unresolved=isolated=running=received=accepted=0
    stage,reason="none","none"
    known=after!=UNSEEN
    candidate_calls=0
    observed_archive=False
    for r in rows:
        status,cid=r["status"],r["id"]
        if parse(r["started"])>at or (r["finished"] and parse(r["finished"])>at):
            raise ValueError("future receipt")
        if status=="running":running+=1
        if status=="unknown":
            unresolved+=1
            if (sha256(cid.encode()).hexdigest() in prior if index else
                    cid in prior and r["cache_key"] and prior[cid]==r["cache_key"]):
                isolated+=1
                # Reviewed history is not a current settlement error. A receipt without
                # its own counters must never supply inferred candidate numbers.
                if after!=UNSEEN and r["seq"]>after:
                    observed_archive |= (r["stage"],r["reason"])==("capture","archive_error")
                continue
            if (r["stage"],r["reason"]) in (("capture","archive_error"),("capture","transport_unknown")):
                stage,reason=r["stage"],r["reason"]
            elif stage=="none":stage,reason="settlement","receipt_unknown"
        if after==UNSEEN or r["seq"]<=after:continue
        if parse(r["started"])<lower:known=False
        if status in ("restricted","verification","quota","login"):
            stage,reason="upstream","restricted"
        elif r["reason"]=="invalid_response" and stage=="none":
            stage,reason="parse","invalid_response"
        if r["tool"] not in TOOLS or status in ("blocked","busy","cache","stale"):continue
        candidate_calls+=1
        n,m=number(r["received"]),number(r["accepted"])
        if (status not in ("success","partial") or UNSEEN in (n,m) or m>n or
                (m<n and status!="partial")):
            known=False
        else:
            received+=n
            accepted+=m
    info=_unseen()
    if known and candidate_calls:
        info.update(received=received,accepted=accepted,rejected=received-accepted)
        if received>accepted and stage=="none":
            stage,reason="parse","filtered" if accepted else "all_filtered"
    if observed_archive and stage=="none" and not running and not candidate_calls:
        stage,reason="capture","archive_error"
    info.update(blocking=unresolved-isolated+running,isolated=isolated,stage=stage,reason=reason)
    return info,unresolved,running


def _isolation(runtime,index,row,at,state):
    if index and state.get("task")!=TASKS[index]:raise ValueError("wrong task")
    record=state.get("current") or ({} if index else (state.get("rounds") or [{}])[-1])
    slot=parse(row["window"]["start"])+EARLY
    expected=("cycle-" if index else "sc37-")+slot.strftime("%Y%m%d-%H%M")
    same=expected==record.get("run")
    after=number(record.get("before",{}).get("seq" if index else "high")) if same else UNSEEN
    info,total,running=_gate(runtime,index,after,at,slot-EARLY)
    ret=row["retrieval"]
    ret["unresolved"]=total
    if running or ret["inflight"]==UNSEEN:ret["inflight"]=running
    danger=(state.get("mode")=="stopped" or record.get("manual_stop") or record.get("pending")
            or record.get("critical") or row["executor"]["manual_stop"] is True
            or ret["inflight"] or ret["duplicate"] is True or row["phase"]=="active"
            or record.get("phase") in ("stopped","cleared","collect")
            or record.get("state") in ("stopped","collecting","cleared","recorded"))
    # SC begin treats a closed failed slot as terminal, not as a write licence.
    # Keep its failed phase and coverage unchanged. A prior critical reason is
    # historical only after the runner cleared the active stop and closed it.
    sc_closed_failure=False
    if index==0 and record.get("state")=="failed":
        metrics=record.get("metrics") or {}
        if (state.get("stop") or state.get("fault_streak",0)>=3 or
                any(metrics.get(k) for k in ("pending","uncertain","forbidden","orphan_budget",
                                              "duplicate_requests","duplicate_alerts"))):
            danger=True
        sc_closed_failure=(record.get("outcome")=="failed" and record.get("ended")
            and parse(record["started"])<=parse(record["ended"])<=at
            and all(number(metrics.get(k))==0 for k in ("pending","uncertain","duplicate_requests","duplicate_alerts"))
            and isinstance(metrics.get("runs"),list) and len(metrics["runs"])==1)
    if record.get("phase")=="failed":
        through=record.get("reconciled_through")
        if (record.get("incomplete")!=["interrupted_before_write"] or not isinstance(through,str)
                or not re.fullmatch(r"cycle-\d{8}-\d{4}",through) or through<record["run"]):
            danger=True
    if record.get("phase")=="failed" and not danger and record.get("reconciled_through")>expected:
        danger=True
    if info["blocking"] or danger:info["next_allowed"]=False
    if row["business"]["notification"] in ("pending","uncertain"):
        info.update(stage="delivery",reason="receipt_unknown",next_allowed=False)
    if index!=5:
        try:
            with closing(open_readonly(runtime/"signals.sqlite3",LEDGER)) as db:
                uncertain=db.execute("""SELECT a.state FROM alerts a JOIN evidence e ON a.evidence_id=e.id
                    JOIN runs r ON r.id=e.first_run WHERE r.task=? AND a.state IN ('claimed','uncertain') LIMIT 1""",
                    (TASKS[index],)).fetchone()
            if uncertain:info.update(stage="delivery",reason="receipt_unknown",next_allowed=False)
        except LOCAL_ERRORS:
            return info
    if info["next_allowed"] is False:return info
    if info["reason"]=="restricted" or row["phase"]==UNSEEN or state.get("mode") not in ("trial","assessing","accepted"):
        return info
    previous=state.get("last_interruption") or {}
    if (same and info["isolated"]==1 and total==1 and not info["blocking"] and info["reason"]=="none"
            and info["received"]==UNSEEN and previous.get("local_issue")=="rejected_discovery_url"
            and previous.get("reason")=="receipt" and record.get("phase")=="failed"
            and previous.get("run")==expected and previous.get("through")==record.get("reconciled_through")):
        info.update(stage="capture",reason="archive_error")
    if sc_closed_failure or row["phase"] in ("closed","before_first","waiting") or (
            record.get("phase") in ("failed","finished") or record.get("state") in ("done","partial")):
        info["next_allowed"]=True
    return info


def export_v2(runtime,host,at=None):
    at=(at or datetime.now(BEIJING)).astimezone(BEIJING).replace(microsecond=0)
    states={}
    packet=_export(runtime,host,at,states=states)
    for i,row in enumerate(packet["records"]):
        if row==missing(i):continue
        try:
            info=_isolation(runtime,i,row,at,states[i])
        except LOCAL_ERRORS:
            info=_unseen()
        row["isolation"]=info
    packet["version"]=V2
    return packet
