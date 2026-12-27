"""L3.5. Two temporary workspaces, one frozen corpus and no live tools."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def check(condition, message):
    if not condition:
        raise AssertionError(message)


class Bridge:
    """Handle JS transport packets in-process. No command execution or connector fallback."""
    def __init__(self, process, db, scoped):
        self.process, self.db, self.scoped = process, db, scoped
        self.counts = Counter()
        self.dispatch = retrieval.dispatch
        self.requests = []

    def gate(self, req, path):
        check(path == self.db, "unexpected retrieval path")
        self.clock += timedelta(seconds=1)
        return self.dispatch(req, path, self.clock)

    def fetch(self, provider, tool, params):
        self.counts["outbound"] += 1
        self.requests.append((provider, tool, params))
        return self.case.respond(tool, params)

    def receive(self, kind, data):
        if kind == "research" and self.scoped:
            if data["op"] in ("context", "page", "read", "verify", "excerpt"):
                self.counts["reads"] += 1
                self.counts[data["op"]] += 1
            return research.handle(data, self.db, self.fetch, trial_store=self.db.with_name("evidence.sqlite3"))
        check(not self.scoped, "unexpected dispatch")
        if kind == "gateway":
            check(data["op"] in ("begin", "end"), "unexpected legacy RPC")
            return self.gate(data, self.db)
        provider, tool = {"search": ("baidu", "baidu_web_search"),
                          "fetch": ("baidu_fetch", "baidu_web_fetch")}[kind]
        ticket = data.pop("psm_call_id")
        claim = self.gate(dict(op="search_claim", provider=provider, tool=tool, id=ticket, params=data), self.db)
        check(claim == dict(claimed=True, task=sc_jobs.TASK), "claim mismatch")
        return {"structuredContent": self.fetch(provider, tool, data)}

    def ask(self, *, task=None, scope=None, **req):
        message = dict(task=task or sc_jobs.TASK, scope=scope or self.scope, request=req)
        while True:
            self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
            response = json.loads(self.process.stdout.readline())
            kind, data = response["kind"], response["data"]
            if kind == "result":
                return data
            if kind == "error":
                raise ValueError(data)
            try:
                message = dict(data=self.receive(kind, data))
            except (ValueError, LookupError) as exc:
                message = dict(error=type(exc).__name__)

    def start(self, case):
        self.case = case
        self.scope = dict(run=case.run, subject=case.subject) if self.scoped else None
        self.clock = datetime(2030, 1, 15, 8, tzinfo=signals.CST) + timedelta(minutes=case.minutes)
        self.requests.clear()

    def stats(self):
        stats = self.counts.copy()
        if self.db.is_file():
            with closing(sqlite3.connect(self.db.as_uri()+"?mode=ro", uri=True)) as db:
                count, claimed = db.execute("SELECT count(*),sum(claimed) FROM search_reservations").fetchone()
                stats.update(reserved=count, claimed=claimed or 0,
                             calls=db.execute("SELECT count(*) FROM calls").fetchone()[0])
        return stats


@contextmanager
def transport(folder, scoped):
    with subprocess.Popen(["node", str(HERE/"sc_bridge.cjs")], cwd=folder,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf8",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        bridge = Bridge(proc, folder/"retrieval.sqlite3", scoped)
        try:
            clock = SimpleNamespace(time=lambda: bridge.clock.timestamp())
            with patch.object(retrieval, "dispatch", bridge.gate), patch.object(evidence_store, "time", clock):
                yield bridge
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            check(proc.returncode == 0, "bridge did not close normally")


def legacy(ask, query):
    """Follow workflows/retrieval.md. Read the live fetch, never fill blanks from search."""
    search = ask(op="find", value=query)
    states = [search["status"]]
    docs, gaps = [], []
    urls = dict.fromkeys(r["url"] for r in search["payload"]["items"] if sc_host.permitted(r["url"]))
    for url in urls:
        result = ask(op="open", value=url)
        states.append(result["status"])
        if result["status"] == "cache":
            if result["payload"]["partial"]:
                gaps.append("缓存正文不完整 " + url)
            continue
        rows = result.get("live", {}).get("items", [])
        if (result["status"] != "success" or len(rows) != 1 or rows[0]["url"] != url
                or rows[0].get("summary_truncated") or not rows[0].get("summary")):
            gaps.append("正文待核 " + url)
            continue
        docs.append(sc_jobs.Material(url, clean(rows[0]["summary"]), result["id"], title=clean(rows[0].get("title"))))
    return docs, gaps, states


def review_baseline(root, jobs):
    name, fmt, batch = review_changes.PAGES["jobs"]
    snapshot = dict(format=fmt, batch=batch, reviews=[
        dict(id=jobs[0]["idx"], state="拟投", txt="合成备注，复核专业", materials="准备投递材料")])
    path = root/name
    path.write_text(json.dumps(snapshot, ensure_ascii=False), "utf8")
    ticket, = review_changes.run(root, "claim", page="jobs")["jobs"]["pending"]
    review_changes.run(root, "finish", tickets=[ticket["ticket"]], result="模拟复核完成")
    return path.read_bytes(), review_changes.run(root, "history", page="jobs")


def read_jobs(page):
    if not page.exists():
        return []
    return json.loads(page.read_text("utf8").split(job_review.START)[1].split("</script>", 1)[0])


def apply_scan(root, case, materials, gaps, now, *, adoption=False):
    page, path = root/"岗位投递审核.html", root/"signals.sqlite3"
    prior = {r["key"]:r for r in read_jobs(page)}
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(signals.SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            rows = list(sc_host.parse(materials, gaps))
            scan, presentation = sc_jobs.reconcile(rows, gaps, sc_jobs.selected(db), prior)
            if adoption:
                # Model an existing host that submitted a scan without a revision label.
                for item in scan["items"]:
                    item.pop("change")
                    item["review"].update(priority="P1",fit="合成的历史匹配说明")
            job_review.scan_details(presentation)
            result = signals.ingest(db, scan, now)
        synced = job_review.sync(page, path, presentation)
        check(not job_review.sync(page, path, presentation, check=True)["changed"], "page drift")
        check(not synced["mail_ready"] and not synced["mail_needs_review"], "unexpected mail binding")
        with db:
            for item in signals.records(db, "pending", now):
                aid = item["alert_id"]
                signals.delivery(db, "claim", aid, None, now)
                if aid == 1:
                    signals.delivery(db, "uncertain", aid, None, now)
        # Simulate a restart after claiming. Reconcile the mock receipt without claiming again.
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        for pending in signals.records(db, "deliveries", now):
            if pending["state"] in ("claimed", "uncertain"):
                aid = pending["id"]
                signals.delivery(db, "ack", aid, f"mock-{aid}", now)
                signals.delivery(db, "ack", aid, f"mock-{aid}", now)
        deliveries = signals.records(db, "deliveries", now)
        check(all(d["state"] == "acknowledged" and d["receipt"] == "mock-"+str(d["id"])
                  for d in deliveries), "delivery changed")
        check(not signals.records(db, "pending", now), "unexpected pending alert")
        history = len(signals.records(db, "history", now))
    jobs = read_jobs(page)
    return dict(name=case.name, jobs=jobs, alerts=result["alerts"], gaps=gaps, history=history,
                receipts=[d["receipt"] for d in deliveries], status=result["result"],
                changed=synced["updated"], added=synced["added"])


def exercise(folder, scoped, browser):
    output = []
    historical = {}
    ui = browser(folder) if browser else nullcontext()
    with transport(folder, scoped) as bridge, ui as inspect:
        for case in ROUNDS:
            bridge.start(case)
            before = bridge.stats()
            materials, gaps, states = (sc_jobs.collect(bridge.ask, case.query, sc_host.permitted)
                                       if scoped else legacy(bridge.ask, case.query))
            result = apply_scan(folder, case, materials, gaps, bridge.clock.isoformat())
            if not output:
                mirror, history = review_baseline(folder, result["jobs"])
            check((folder/review_changes.PAGES["jobs"][0]).read_bytes() == mirror, "review overwritten")
            check(review_changes.run(folder, "history", page="jobs") == history, "review receipt changed")
            check(not review_changes.run(folder, "pending", page="jobs")["jobs"]["pending"], "review replayed")
            if inspect:
                inspect(case, result)
            counts = bridge.stats() - before
            check(counts["outbound"] == counts["reserved"] == counts["claimed"], "reservation mismatch")
            result.update(scope=bridge.scope, states=states, stats=dict(counts), requests=list(bridge.requests))
            output.append(result)
        if scoped:
            before = bridge.stats()
            # Recover from the first HTML snapshot and its binding, without keeping any Material alive.
            saved = output[0]["jobs"][0]
            locator = saved["details"]["evidence"].split("；", 1)[0]
            url, marker, receipt, key, version = locator.split()
            check(marker == "回执" and url == saved["url"], "missing page citation")
            bridge.scope = output[0]["scope"]
            body = sc_jobs.verified_body(bridge.ask, receipt, url)
            check(body.key == key and version == f"v{body.version}" and body.title == saved["title"]
                  and body.text == clean(ROUNDS[0].pages[0].text),
                  "historical proof mismatch")
            after = bridge.stats()
            historical = dict(after - before)
            check(before["calls"] == after["calls"] and before["reserved"] == after["reserved"]
                  and before["outbound"] == after["outbound"], "historical proof went upstream")
        return dict(cases=output, totals=dict(bridge.stats()), historical=historical, review=history[0]["status"])


def compare(old, new):
    for a, b in zip(old["cases"], new["cases"], strict=True):
        for field in ("name","requests","alerts","receipts","status","history","added","changed"):
            check(a[field] == b[field], (a["name"], field, a[field], b[field]))
        check(bool(a["gaps"]) == bool(b["gaps"]), "coverage difference")
        for left, right in zip(a["jobs"], b["jobs"], strict=True):
            # Locator, transport clock and evidence version are measured separately.
            def business(row):
                details = {k:v for k,v in row["details"].items() if k != "evidence"}
                return dict(row, details=details, seen=None, updated=None)
            check(business(left) == business(right), (a["name"], left, right))


def cutover(folder):
    """Separate from both measurements. Adopt a legacy job, then roll back on a new cycle."""
    costs = []
    for step, (scoped, case) in enumerate(((False, ROUNDS[0]),(True, ROUNDS[2]),
                                           (True, ROUNDS[3]),(False, ROUNDS[4]))):
        with transport(folder, scoped) as bridge:
            bridge.start(case)
            before = bridge.stats()
            docs, gaps, _ = (sc_jobs.collect(bridge.ask, case.query, sc_host.permitted)
                             if scoped else legacy(bridge.ask, case.query))
            if step == 1:
                check(not docs and gaps, "unbound cache supplied evidence")
            else:
                check(not gaps and docs, "cutover missing evidence")
            scan = apply_scan(folder, case, docs, gaps, bridge.clock.isoformat(), adoption=step == 0)
            costs.append((bridge.stats() - before)["reserved"])
        row, = scan["jobs"]
        if step == 0:
            original = row
            mirror, history = review_baseline(folder, scan["jobs"])
        check((row["idx"],row["fp"],row["extra"]) == (original["idx"],original["fp"],original["extra"]),
              "adoption changed the job or lost review fields")
        check(scan["receipts"] == ["mock-1"] and scan["alerts"] == int(step == 0), "repeated alert")
        check((folder/review_changes.PAGES["jobs"][0]).read_bytes() == mirror and
              review_changes.run(folder, "history", page="jobs") == history, "lost review receipt")
    check(costs == [3,0,3,5], costs)
    return costs


def run(browser):
    with TemporaryDirectory(prefix="sc-old-") as old_dir, TemporaryDirectory(prefix="sc-new-") as new_dir:
        with patch("socket.socket.connect", side_effect=AssertionError("no network")):
            old = exercise(Path(old_dir).resolve(), False, browser)
            new = exercise(Path(new_dir).resolve(), True, browser)
            with TemporaryDirectory(prefix="sc-return-") as test:
                adoption = cutover(Path(test).resolve())
        compare(old, new)
        return dict(legacy=old, scoped=new, cutover=adoption)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--ui", action="store_true", help="also test a disposable offline Chromium page")
    args = parser.parse_args()
    # Stage only source and the public example binding before importing any PSM module.
    with TemporaryDirectory(prefix="sc-code-") as folder:
        code = Path(folder)
        shutil.copytree(ROOT/"src"/"psm", code/"src"/"psm", ignore=shutil.ignore_patterns("__pycache__"))
        (code/"config").mkdir()
        shutil.copyfile(ROOT/"config"/"review.example.json", code/"config"/"review.example.json")
        (code/"tools").mkdir()
        shutil.copyfile(ROOT/"tools"/"research.py", code/"tools"/"research.py")
        sys.path[:0] = [str(code/"src"), str(code/"tools"), str(HERE)]
        import research
        from psm import evidence_store, job_review, retrieval, review_changes, sc_jobs, signals
        from psm.evidence_store import clean
        import sc_host
        from sc_notices import ROUNDS
        check(job_review.MATERIALS.is_relative_to(code), "expected example review binding")
        if args.ui:
            from sc_ui import browser_test
            with browser_test() as browser:
                results = run(browser)
        else:
            results = run(None)
        if args.json:
            print(json.dumps(results, ensure_ascii=False))
        else:
            for old, new in zip(results["legacy"]["cases"], results["scoped"]["cases"]):
                print(new["name"], "原/新", *(f'{len(r["jobs"])}岗 +{r["alerts"]}提醒' for r in (old, new)),
                      "模拟外发", len(new["requests"]), "回读", new["stats"].get("reads", 0),
                      new["states"], *new["gaps"])
            for name in ("legacy","scoped"):
                print(name, results[name]["totals"])
            print("local reads (rounds / historical)", sum(c["stats"]["reads"] for c in results["scoped"]["cases"]),
                  results["scoped"]["historical"]["reads"])
            print("cutover / rollback (separate reservations)", results["cutover"])
            print("PASS", len(ROUNDS), "rounds", "with browser" if args.ui else "")
