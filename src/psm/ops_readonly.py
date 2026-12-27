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
        if number(record.get("matched")) not in (UNSEEN,0):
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
                                 record.get("outcome")=="ok" and not record.get("manual_stop"))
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
        except LOCAL_ERRORS:
            try:
                slot=Schedule.read(observations[i]).nominal
                row=blank(i,slot,at,UNSEEN)
                row["observed_at"]=UNSEEN
            except LOCAL_ERRORS:
                row=missing(i)
        records.append(row)
    return verify(dict(version=FORMAT,as_of=stamp(at),records=records))
