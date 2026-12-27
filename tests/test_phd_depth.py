import unittest
from psm import phd_depth as depth


class Evidence(unittest.TestCase):
    def test_no_matching_post_is_valid_without_filler(self):
        item={"xhs":"两组无可信命中","review2":{"gap":"没有公开信息"}}
        searches=[dict(op="search",slot=1,value=v,status="success",ids=["s"])
                  for v in ["导师 论文 2027","２０２７ 论文 导师","导师 课题组 实习"]]
        urls={"https://a.edu/d","https://b.edu/m"}
        def check(rows, sites=urls, policy=None):
            depth.check_limited(item,[],sites,rows,"导师",policy or {})
        check(searches)
        with self.assertRaises(ValueError):check(searches[:2])
        with self.assertRaises(ValueError):check(searches,{"https://a.edu/d","http://a.edu/d/#top"})
        with self.assertRaises(ValueError):check(searches[:2]+[dict(searches[-1],status="verification")])
        task={"followup":{"last":1,"kind":"search"}}
        with self.assertRaises(ValueError):check(searches,policy=task)
        check(searches+[dict(searches[-1],slot=2,value="导师 学生主页")],policy=task)
        item["review2"]["gap"]="需冷却后补查"
        with self.assertRaises(ValueError):check(searches)

    def test_generic_post_cannot_replace_corroboration(self):
        item={"xhs":"背景","review2":{"gap":"无新增"}}
        task={"followup":{"last":1,"kind":"source","previous_web":["https://a.edu/x"]}}
        rows=[dict(slot=1,op="search",status="success",ids=["id"],value=q) for q in ["导师 招生","导师 实习"]]
        generic=dict(coverage=dict(kind="detail",partial=False),quote="全校通知",field="text",evidence_id="e")
        doc=dict(coverage=dict(kind="web"),quote="材料",field="text",evidence_id="w",url="https://a.edu/x")
        def check(urls,policy):
            depth.check_limited(item,[generic,doc],urls,rows,"导师",policy)
        with self.assertRaises(ValueError):check({doc["url"]},{})
        sites={doc["url"],"https://b.edu/y"}
        with self.assertRaises(ValueError):check(sites,task)
        rows.append(dict(slot=2,op="extract",ids=["w"],status="success"))
        check(sites,task)

    def test_reopen_once_keep_provenance(self):
        rv=dict({k:"待核" for k in depth.FIELDS},state="limited",last=12)
        item=dict(xhs="上一轮",review2=rv)
        plan={"followups":{"D001":{"last":12,"rank":0,"kind":"search"}},"priority":{}}
        self.assertTrue(depth.pending(item,"D001",plan))
        self.assertFalse(depth.pending(item,"D002",plan))
        self.assertEqual(depth.priority("D001",item,plan)[0],-1)
        self.assertEqual(depth.summary({"D001":item},plan)["retry"],1)
        policy=dict(followup=plan["followups"]["D001"],station="历史检索")
        depth.save(item,dict(review2=dict(rv,state="retry"),xhs="待补"),13,policy)
        self.assertEqual(depth.priority("D001",item,plan)[0],13)
        depth.save(item,dict(review2=rv,xhs="已补查"),14,policy)
        self.assertFalse(depth.pending(item,"D001",plan))
        self.assertEqual(item["review2Archive"],[dict(review=rv,xhs="上一轮")])
        self.assertEqual(depth.summary({"D001":item},plan)["limited"],1)

    def test_disallows_unrelated_or_search_only(self):
        rv={k:"已核对" for k in depth.FIELDS}
        rv["state"]="direct"
        item=dict(checked=True,basis="deep",web=["web"],evidence=[dict(url="web"),dict(url="post")])
        records=[dict(slot=3,op="detail",ids=["abc"],status="success",coverage=dict(complete=True))]
        web=dict(url="web",coverage=dict(kind="web"),field="text",quote="老师信息",evidence_id="1")
        post=dict(url="post",coverage=dict(kind="detail",partial=False),field="text",quote="同校其他人",evidence_id="abc")
        def check():
            depth.validate(rv,item,[web,post],records,3,"测试教师")
        with self.assertRaises(ValueError):check()
        post["quote"]="测试教师团队招生"
        check()
        item["basis"]="two_searches"
        with self.assertRaises(ValueError):check()
        item.update(checked=False)
        rv["state"]="limited"
        check()
        records.append(dict(slot=3,status="verification",op="search"))
        with self.assertRaises(ValueError):check()

    def test_prior_text_and_counters(self):
        item=dict(xhs="原始信息")
        rv={k:"待核" for k in depth.FIELDS}
        for state in ("retry","limited"):
            depth.save(item,dict(xhs="复核",review2=dict(rv,state=state)),5)
        self.assertTrue(item["xhs"].startswith("原始信息"))
        self.assertFalse(depth.pending(item))
        self.assertEqual(depth.summary({"A":item})["limited"],1)
