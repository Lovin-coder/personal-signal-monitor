"""Synthetic document, pagination and admission invariants."""
import datetime as dt
import unittest
from unittest.mock import Mock
from psm import phd_actions as actions, phd_quality as qc, phd_depth as depth, phd_scheduler as scheduler
from psm.evidence_store import encoded
from test_phd_scheduler import PlannerFixture


class Quality(PlannerFixture,unittest.TestCase):
    def make(self,key,body):
        url="https://example.org/"+key
        eid=self.cm.store.put(key,[dict(url=url,summary=body)],kind="web")[0]
        self.s["journal"].append(dict(slot=7,person="D002",status="success",ids=[eid],op="open",value=url))
        return self.cm.store.read(eid)

    def test_aliases_and_independent_evidence(self):
        d1=self.make("a","招生 计划")
        d2=self.make("b","招生计划")
        m=qc.compare([d1,d2])
        self.assertEqual((m["urls"],m["bodies"]),(2,1))
        for k in ("甲","乙"):
            self.s["journal"].append(dict(slot=7,person="D002",op="search",value=k,ids=["x"],status="success"))
        ev=scheduler.evidence_state(self.cm,self.s["journal"],"测试",7,None)[0]
        self.assertFalse(ev["review_candidate"])
        urls={d1["url"],d2["url"]}
        item=dict(review2=dict(gap="待核"))
        with self.assertRaisesRegex(ValueError,"distinct web bodies"):
            depth.check_limited(item,[],urls,self.s["journal"],"导师",dict(material=m))
        d3=self.make("c","实验室成员名单")
        depth.check_limited(item,[],urls|{d3["url"]},self.s["journal"],"导师",dict(material=qc.compare([d1,d2,d3])))
        self.assertTrue(scheduler.evidence_state(self.cm,self.s["journal"],"测试",7,None)[0]["review_candidate"])

    def test_different_hosts_and_near_mirrors(self):
        text="".join("正文"+str(i) for i in range(250))
        one=self.make("a",text)
        two=self.make("b",text+"新事实")
        self.assertEqual(qc.compare([one,two])["pairs"][0]["kind"],"overlap")
        self.assertEqual(qc.compare([one,dict(two,url="https://other.org/students")])["pairs"],[])

    def test_excerpt_pages_exact_and_bound(self):
        d=self.make("a","文字材料"*1300)
        eid=d["evidence_id"]
        request=dict(bytes=1600,targets=[dict(person="D002",key=eid)])
        seen=[]
        while True:
            view=actions.excerpt_page(self.cm,self.s,self.a,request)
            self.assertLessEqual(len(encoded(view).encode())+2,1600)
            seen.extend(r["quote"] for r in view["rows"])
            if not view["cursor"]:
                break
            request["cursor"]=view["cursor"]
            with self.assertRaisesRegex(ValueError,"stale"):
                actions.excerpt_page(self.cm,self.s,self.a,dict(request,hint="文本"))
        self.assertEqual("".join(seen),d["text"])
        with self.assertRaises(ValueError):
            actions.excerpt_page(self.cm,self.s,self.a,dict(targets=[dict(person="D001",key=eid)]))

    def test_late_anchor(self):
        d=self.make("a","前文"*550+"2028年招收博士，企业研发与芯片设计。")
        ref=self.cm.read(d["evidence_id"],field="text",end=220)
        links=qc.bind(self.cm,dict(training="2028年招收博士",outcome="未见去向"),{d["evidence_id"]:d},[ref])
        self.assertTrue(any("2028" in r["quote"] and r["start"]>900 for r in links["extra"]))
        self.assertIn("training",links["fields"])
        self.assertNotIn("outcome",links["fields"])
        for r in links["extra"]:
            self.cm.verify(r)

    def test_reply_locator_survives_bounded_excerpts(self):
        eid,=self.cm.store.put("thread",[dict(url="https://example.org/post",summary="原帖")],
                               [dict(id="a",text="提问"),dict(id="b",parent_id="a",text="补充回复")],kind="detail")
        self.s["journal"].append(dict(slot=7,person="D002",status="success",ids=[eid],op="detail"))
        page=actions.excerpt_page(self.cm,self.s,self.a,dict(
            targets=[dict(person="D002",key=eid)],hint="补充回复"))
        reply,=page["rows"]
        self.assertEqual((reply.get("comment_id"),reply.get("parent_id")),("b","a"))

    def test_old_search_or_title_cannot_locate_a_claim(self):
        doc=self.make("sample","团队简历")
        search,=self.cm.store.put("candidate",[dict(url="https://example.org/post",title="2028",
                                                    summary="2028年招收博士")],kind="search")
        for field in ("title","text"):
            ref=self.cm.read(search,field=field)
            evidence={doc["evidence_id"]:doc}
            links=qc.bind(self.cm,dict(training="2028年招收博士"),evidence,[ref])
            self.assertEqual(links["unresolved"],1)
            self.assertFalse(links["fields"])
        evidence[search]=self.cm.store.read(search)
        self.assertEqual(qc.bind(self.cm,dict(training="2028年招收博士"),evidence,[])["unresolved"],1)

    def test_multiple_gaps_must_both_advance(self):
        task=dict(last=5,kind="source",required=["search","source"],previous_web=["https://example.org/one"])
        rows=[dict(slot=2,op="search",status="success",ids=["i"],value="测试 搜索")]
        changed=depth.correction_status(rows,task,["https://example.org/two"])
        self.assertEqual(changed,dict(search=False,source=True))
        rows.append(dict(rows[0],slot=7,value="搜索 测试"))
        self.assertFalse(depth.correction_status(rows,task,[])["search"])
        rows.append(dict(rows[0],slot=7,value="全新 方向"))
        self.assertTrue(depth.correction_status(rows,task,[])["search"])
        task=dict(kind="detail",note="n",visible=40,last=6)
        record=dict(op="detail",value="n",ids=["test"],status="partial",slot=7,coverage=dict(total=40))
        self.assertFalse(depth.correction_status([record],task,[])["detail"])
        self.assertTrue(depth.correction_status([dict(record,coverage=dict(total=41))],task,[])["detail"])

    def test_plan_no_replay_and_stale_owner(self):
        self.a["quality_policy"]=1
        task=dict(person="D002",web_candidates=["https://example.org/b"],evidence=dict(needs_web=True,blocked_review=False))
        plan=dict(tasks=[task],calendar=dict(sources=dict(open=dict(status="ready"))))
        row=dict(person="D002",op="open",url="https://example.org/b")
        data=actions.make_plan(self.s,self.a,plan,[row])
        with self.assertRaises(ValueError):
            actions.check_plan(data,dict(self.s,run="new"),self.a,data["id"])
        with self.assertRaises(ValueError):
            actions.make_plan(self.s,self.a,plan,[row,row])
        service=Mock(state=self.s)
        service.ready.return_value=self.a
        service.wait_info.return_value=None
        service.left.return_value=500
        service.plan.return_value=plan
        service.work.return_value=dict(status="success")
        result=actions.next_web(service,self.a,data,data["id"],Mock())
        self.assertEqual(result["index"],1)
        self.assertEqual(actions.next_web(service,self.a,data,data["id"],Mock())["action"],"PLAN_COMPLETE")
        service.work.assert_called_once()
        data["index"]=0
        self.s["journal"].append(dict(slot=7,person="D002",op="open",value=row["url"],status="unknown"))
        self.assertEqual(actions.next_web(service,self.a,data,data["id"],Mock())["action"],"RECONCILE")
        service.work.assert_called_once()

    def test_pacing_never_shortens_cooldown(self):
        self.info["pace_until"]=1010
        gate=scheduler.web_windows(self.info,1000,1500)["extract"]
        self.assertEqual(gate["reason"],"recent_restrictions")
        self.info["circuits"]=[dict(provider="tavily",active=True,reason="restricted",retry_at=scheduler.iso(1400))]
        self.assertEqual(scheduler.web_windows(self.info,1000,1500)["extract"]["not_before"],scheduler.iso(1400))
