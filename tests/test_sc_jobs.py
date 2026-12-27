"""SC offline contract. No use of a configured review path or a live provider."""
from contextlib import closing
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from psm import evidence_store, retrieval, sc_jobs, signals
from psm.evidence_store import clean

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT/"examples")]
import research
import sc_host
from sc_notices import FIRST, OFFICE, Q, ROUNDS, notice, BODY, DATED, ROLLING

SC = "sichuan_talent_introduction"


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(signals.SCHEMA)
        self.base = dict(kind="job", key="模拟院/第1批/成都市/研发岗", title="研发岗",
                         source="official", url="https://example.org/a")
        self.add(deadline="2030-02-01")

    def add(self, **update):
        with self.db:
            return signals.ingest(self.db, dict(task=SC, status="ok", items=[dict(self.base, **update)]),
                                  "2030-01-10T12:00:00+08:00")

    def test_explicit_rolling_correction_clears_former_cutoff_only_once(self):
        change = dict(change="报名期限更正为额满即止", clear_deadline=True,
                      details=dict(application_period="额满即止"))
        self.assertEqual(self.add(**change)["alerts"], 1)
        self.assertEqual(self.add(**change)["alerts"], 0)
        self.assertIsNone(self.db.execute("SELECT valid_until FROM current").fetchone()[0])
        self.assertEqual(self.db.execute("SELECT deadline FROM evidence WHERE id=1").fetchone()[0],
                         "2030-02-01T23:59:59+08:00")

    def test_an_omission_is_not_a_retraction(self):
        self.add(change="专业更正")
        self.assertTrue(self.db.execute("SELECT valid_until FROM current").fetchone()[0])
        for invalid in [dict(source="report"), dict(deadline="2030-02-03"),
                        dict(details={}), dict(change=""), dict(kind="progress")]:
            update = dict(change="报名期限更正", clear_deadline=True, details=dict(application_period="额满即止"))
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.add(**{**update, **invalid})


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name)/"gateway.db"
        self.now = datetime(2030, 1, 1, 10, tzinfo=signals.CST)
        self.sent = []
        self.case = ROUNDS[0]
        dispatch = retrieval.dispatch

        def gate(req, path):
            self.assertEqual(path, self.db)
            self.now += timedelta(seconds=1)
            return dispatch(req, path, self.now)

        for guard in (patch.object(retrieval, "dispatch", gate),
                      patch.object(evidence_store, "time", unittest.mock.Mock(time=lambda:self.now.timestamp())),
                      patch("socket.socket.connect", side_effect=AssertionError("no network"))):
            guard.start()
            self.addCleanup(guard.stop)

    def fetch(self, provider, tool, params):
        self.sent.append(tool)
        return self.case.respond(tool, params)

    def ask(self, op, task=SC, run="r1", subject="n1", **req):
        return research.handle(dict(task=task, scope=dict(run=run, subject=subject), op=op, **req),
                               self.db, self.fetch)

    def counts(self):
        with closing(sqlite3.connect(self.db)) as db:
            return (len(self.sent), *db.execute(
                "SELECT count(*),coalesce(sum(claimed),0),(SELECT count(*) FROM calls) FROM search_reservations"
            ).fetchone())

    def test_wrong_object_receipt_version_and_search_proof_are_rejected(self):
        docs, gaps, _ = sc_jobs.collect(self.ask, Q, sc_host.permitted)
        self.assertFalse(gaps)
        doc = next(d for d in docs if d.url == FIRST[0].url)
        self.assertEqual(doc.text, clean(FIRST[0].text))
        self.assertEqual(self.counts(), (3,3,3,3))
        search = next(r for r in self.ask("context")["receipts"] if r["tool"] == "baidu_web_search")
        for reader, receipt, url in (
            (self.ask, search["id"], doc.url), (self.ask, doc.receipt, FIRST[1].url),
            (partial(self.ask, task="high_match_job_scan"), doc.receipt, doc.url),
            (partial(self.ask, run="r2"), doc.receipt, doc.url),
            (partial(self.ask, subject="n2"), doc.receipt, doc.url),
        ):
            with self.subTest(reader=reader, url=url), self.assertRaises(ValueError):
                sc_jobs.verified_body(reader, receipt, url)
        snippet = self.ask("excerpt", id=doc.receipt, key=doc.key, hint="学历")["excerpts"][0]
        with self.assertRaises(ValueError):
            self.ask("verify", id=doc.receipt, ref=snippet["ref"], quote=snippet["quote"]+"改")
        with self.assertRaises(ValueError):
            self.ask("verify", id=next(d.receipt for d in docs if d != doc), **snippet)
        self.assertEqual(self.counts(), (3,3,3,3))

    def test_foreign_cached_search_or_body_never_becomes_material(self):
        for op, value in (("find", Q), ("open", FIRST[0].url)):
            self.ask(op, value=value, task="high_match_job_scan")
        docs, gaps, _ = sc_jobs.collect(self.ask, Q, sc_host.permitted)
        self.assertFalse(docs)
        self.assertTrue(gaps)
        hit = self.ask("open", value=FIRST[0].url)
        self.assertEqual(hit["gap"], "no_saved_text")
        self.assertFalse({"origin","documents","payload"} & hit.keys())
        self.assertEqual(self.counts(), (2,2,2,4))

    def test_title_is_retained_separately_from_the_official_body(self):
        from dataclasses import replace
        heading = "示例院" * 40 + "招九人"
        self.case = replace(self.case, pages=(replace(FIRST[0], title=heading), FIRST[1]))
        docs, gaps, _ = sc_jobs.collect(self.ask, Q, sc_host.permitted)
        notice_doc = next(d for d in docs if d.url == FIRST[0].url)
        self.assertEqual(notice_doc.title, heading)
        self.assertNotIn("九人", notice_doc.text)
        row, = sc_host.parse(docs, gaps)
        self.assertEqual(row["title"], heading)
        self.assertEqual(row["details"]["headcount"], "两人")
        self.assertTrue(row["key"].endswith("/系统开发岗"))
        self.now += timedelta(hours=2)
        self.case = replace(self.case, pages=(replace(FIRST[0], title="另一标题"), FIRST[1]))
        now, _, _ = sc_jobs.collect(partial(self.ask,run="r3"),Q,sc_host.permitted)
        current = next(d for d in now if d.url == notice_doc.url)
        self.assertNotEqual(current.key, notice_doc.key)
        self.assertEqual(current.text, notice_doc.text)
        before = self.counts()
        self.assertEqual(sc_jobs.verified_body(self.ask,notice_doc.receipt,notice_doc.url), notice_doc)
        self.assertEqual(self.counts(), before)

    def test_partial_body_cannot_become_complete_via_the_next_cached_hit(self):
        partial_doc = {"items":[dict(title="完整标题",url=FIRST[0].url,summary="仅节选",summary_truncated=True)]}
        self.fetch = lambda *_:partial_doc
        first=self.ask("open",value=FIRST[0].url)
        next_round=self.ask("open",value=FIRST[0].url,run="r2")
        for read,cid in ((self.ask,first["id"]),(partial(self.ask,run="r2"),next_round["id"])):
            with self.assertRaises(ValueError):
                sc_jobs.verified_body(read,cid,FIRST[0].url)

    def test_community_is_blocked_before_cache_and_before_reservation(self):
        for provider, tool in (("xhs","search_feeds"), ("zhihu","zhihu_search")):
            req = dict(op="begin", task=SC, provider=provider, tool=tool, params={})
            self.assertEqual(retrieval.dispatch(req, self.db)["reason"], "provider_disabled")
        for op, value in (("open","https://www.zhihu.com/question/3"),
                          ("find","site:xiaohongshu.com 招聘")):
            self.assertEqual(self.ask(op, value=value)["reason"], "provider_disabled")
        self.assertFalse(self.db.exists())
        self.assertEqual(self.sent, [])

    def test_unsettled_before_and_after_claim_needs_reconciliation(self):
        begin = dict(op="begin", provider="baidu", tool="baidu_web_search", params={"query":Q},
                     task=SC, research_scope=dict(run="r1", subject="n1"))
        ticket = retrieval.dispatch(begin, self.db)["id"]
        self.assertEqual(sc_jobs.collect(self.ask,Q,sc_host.permitted)[2], ["RECONCILE"])
        self.assertEqual(self.counts(), (0,1,0,1))
        retrieval.dispatch(dict(begin, op="search_claim", id=ticket), self.db)
        self.fetch("baidu","baidu_web_search",{"query":Q})
        retrieval.dispatch(dict(op="end", id=ticket, status="unknown"), self.db)
        self.now += timedelta(days=1)
        for run in ("r1","r2"):
            docs, gaps, _ = sc_jobs.collect(partial(self.ask,run=run), Q, sc_host.permitted)
            self.assertEqual((docs,gaps), ([],["未决请求先对账"]))
        self.assertEqual(self.counts(), (1,1,1,1))

    def test_carried_unsettled_body_precedes_a_different_search(self):
        begin = dict(op="begin", provider="baidu_fetch", tool="baidu_web_fetch",
                     params={"url":FIRST[0].url}, task=SC, research_scope=dict(run="r1",subject="n1"))
        retrieval.dispatch(begin,self.db)
        result = sc_jobs.collect(partial(self.ask,run="r2"), Q, sc_host.permitted, unfinished=(self.ask,))
        self.assertEqual(result, ([],["未决请求先对账"],["RECONCILE"]))
        self.assertEqual(self.counts(), (0,1,0,1))

    def test_partial_source_does_not_replace_the_last_complete_comparison(self):
        first = self.ask("open", value=FIRST[0].url)
        self.now += timedelta(hours=2)
        self.case = next(c for c in ROUNDS if c.name == "部分更正")
        incomplete = self.ask("open",value=FIRST[0].url,run="r2")
        self.assertEqual(incomplete["comparison"]["state"], "incomplete")
        self.now += timedelta(hours=2)
        self.case = next(c for c in ROUNDS if c.name == "学历收紧")
        current = self.ask("open",value=FIRST[0].url,run="r3")
        self.assertEqual(current["comparison"]["previous"], first["id"])
        self.assertEqual(current["comparison"]["state"], "changed")
        self.assertEqual(self.counts(), (3,3,3,3))

    def test_missing_capture_is_not_an_invitation_to_fetch_again(self):
        self.ask("find", value=Q)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM ev_calls")
            db.execute("DELETE FROM ev_usage")
        self.now += timedelta(hours=2)
        docs, gaps, states = sc_jobs.collect(self.ask, Q, sc_host.permitted)
        self.assertFalse(docs)
        self.assertTrue(gaps)
        self.assertIn("recorded", states)
        self.assertEqual(self.counts(), (1,1,1,1))

    def test_mixed_cache_ttls_and_long_same_round_restart(self):
        sc_jobs.collect(self.ask, Q, sc_host.permitted)
        self.now += timedelta(minutes=35)
        docs, gaps, states = sc_jobs.collect(partial(self.ask, run="r2"), Q, sc_host.permitted)
        self.assertEqual((len(docs), gaps, states), (2, [], ["cache","unchanged","unchanged"]))
        self.now += timedelta(days=2)
        again, _, states = sc_jobs.collect(self.ask, Q, sc_host.permitted)
        self.assertEqual(len(again), 2)
        self.assertEqual(states.count("recorded"), 3)
        self.assertEqual(self.counts(), (5,5,5,6))

    def test_cached_partial_is_still_a_gap(self):
        self.case = next(c for c in ROUNDS if c.name == "部分更正")
        for run in ("r1", "r2"):
            docs, gaps, _ = sc_jobs.collect(partial(self.ask,run=run), Q, sc_host.permitted)
            self.assertFalse(docs)
            self.assertTrue(gaps)
        self.assertEqual(self.counts(), (2,2,2,4))

    def test_stale_body_under_backoff_cannot_be_reverified_as_current(self):
        url = FIRST[0].url
        self.ask("open", value=url)
        self.now += timedelta(minutes=32)
        one = dict(op="begin",provider="baidu_fetch",tool="baidu_web_fetch",task=SC,
                   params={"url":OFFICE+"error"}, research_scope=dict(run="r2",subject="n1"))
        ticket = retrieval.dispatch(one, self.db)
        retrieval.dispatch(dict(op="end",id=ticket["id"],status="timeout"), self.db)
        stale = self.ask("open",value=url,run="r2")
        self.assertEqual(stale["status"], "stale")
        with self.assertRaises(ValueError):
            sc_jobs.verified_body(partial(self.ask,run="r2"), stale["id"], url)
        self.assertEqual(self.counts(), (1,2,1,3))

    def test_same_task_old_cache_does_not_supply_full_text(self):
        for op, value in (("find",Q), ("open",FIRST[0].url)):
            research.handle(dict(task=SC, op=op, value=value), self.db, self.fetch)
        docs, gaps, _ = sc_jobs.collect(self.ask, Q, sc_host.permitted)
        self.assertFalse(docs)
        self.assertTrue(gaps)
        self.assertEqual(self.counts(), (2,2,2,3))


class HandoffTests(unittest.TestCase):
    def parse(self, *pages):
        return list(sc_host.parse([sc_jobs.Material(p.url,clean(p.text),"mock") for p in pages], []))

    def test_missing_unidentified_attachment_is_a_gap_not_a_job(self):
        gaps = []
        page = notice("用人单位：示例单位。资格见附件：岗位表。")
        docs = [sc_jobs.Material(page.url, clean(page.text), "mock")]
        self.assertFalse(list(sc_host.parse(docs, gaps)))
        self.assertIn("待核", gaps[0])

    def test_excluded_rows_do_not_leak_into_otherwise_relevant_table(self):
        table = next(c for c in ROUNDS if c.name == "同名异岗")
        self.assertEqual([r["details"]["job_code"] for r in self.parse(*table.pages)], ["R1", "R2"])

    def test_material_comes_from_text_and_must_match_the_designated_destination(self):
        changed = BODY.replace("招聘两人", "招聘七人").replace("成都市", "南充市")
        row, = self.parse(notice(changed), FIRST[1])
        self.assertEqual(row["details"]["headcount"], "七人")
        self.assertTrue(row["key"].endswith("/南充市/系统开发岗"))
        self.assertNotIn("entry", row["review"])
        self.assertNotIn("job_code", row["details"])
        self.assertNotIn("deadline", row)

    def test_legacy_unlabelled_current_and_fit_are_preserved_on_adoption(self):
        row, = self.parse(*FIRST)
        key = row["key"]
        original = dict(signals.normalize(dict(row, summary="旧版摘要", change=""), SC))
        page = {key:dict(details=row["details"], extra=dict(priority="P1",fit="模拟原匹配依据"))}
        scan, _ = sc_jobs.reconcile([row], [], {key:original}, page)
        item, = scan["items"]
        self.assertEqual(signals.normalize(item,SC), original)
        self.assertEqual(item["review"]["fit"], "模拟原匹配依据")
        self.assertEqual(item["review"]["priority"], "P1")

    def test_an_unmarked_rolling_date_must_not_silently_replace_a_fixed_date(self):
        previous, = self.parse(notice(DATED, 6))
        key = previous["key"]
        new = self.parse(notice(ROLLING, 8))
        scan, presentation = sc_jobs.reconcile(new, [], {key:signals.normalize(previous,SC)},
            {key:dict(extra=previous["review"], details=previous["details"])})
        self.assertEqual(scan["items"], [])
        self.assertIn("冲突", presentation["items"][0]["review"]["verify"])

    def test_same_day_correction_precedes_an_original_in_either_order(self):
        rows = self.parse(notice(BODY, 6, url=OFFICE+"z"), notice(DATED, 6, correction=True))
        for order in (rows, rows[::-1]):
            scan, _ = sc_jobs.reconcile(order, [], {}, {})
            only, = scan["items"]
            self.assertEqual(only["details"]["headcount"], "一人")
            self.assertEqual(only["deadline"], "2030-03-01")
            self.assertEqual(only["review"]["entry_kind"], "instructions")
            self.assertIn("现场提交", only["review"]["method"])

    def test_separate_rounds_with_unresolved_fixed_dates_keep_the_selected_revision(self):
        first, = self.parse(notice(DATED,6))
        key=first["key"]
        rows=self.parse(notice(DATED.replace("03-01","03-02"),7,url=OFFICE+"different"))
        scan, page=sc_jobs.reconcile(rows,[],{key:signals.normalize(first,SC)},
                                     {key:dict(extra=first["review"],details=first["details"])})
        self.assertEqual(scan["items"],[])
        self.assertIn("冲突",page["items"][0]["review"]["verify"])
        self.assertNotIn("entry",page["items"][0]["review"])

    def test_same_code_different_role_cannot_pick_one_arbitrarily(self):
        from dataclasses import replace
        a, table=next(c for c in ROUNDS if c.name=="同名异岗").pages
        other=table.text.split("岗位行。")[1].replace("系统开发岗","数据分析岗")
        rows=self.parse(a,replace(table,text=table.text+"岗位行。"+other))
        scan,_=sc_jobs.reconcile(rows,[],{}, {})
        self.assertEqual([r["details"]["job_code"] for r in scan["items"]],["R2"])
        self.assertEqual(scan["status"],"partial")

    def test_exact_repeat_is_not_a_second_alert_after_a_review_warning(self):
        row,=self.parse(notice(DATED,6))
        key=row["key"]
        original=signals.normalize(row,SC)
        prior=dict(extra={"verify":"入口待核"},details=dict(row["details"],application_period="截止冲突待核"))
        scan,_=sc_jobs.reconcile([row],[],{key:original},{key:prior})
        self.assertEqual(signals.normalize(scan["items"][0],SC),original)
