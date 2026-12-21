"""Free-only reservations, rate limits and single-use MCP handoff."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from psm import retrieval, search_budget


SC = 'sichuan_talent_introduction'
FIT = 'high_match_job_scan'


class SearchBudgetTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db=Path(directory.name)/'retrieval.sqlite3'
        self.clock=datetime(2026,12,18,10,tzinfo=retrieval.CST)

    def call(self, op, **kwargs):
        return retrieval.dispatch({'op':op,**kwargs},self.db,self.clock)

    def begin(self, provider='baidu', params=None, task=SC, tool=None, **flags):
        tool=tool or ('baidu_web_search' if provider=='baidu' else 'tavily_search')
        return self.call('begin',task=task,provider=provider,tool=tool,
                         params={'query':'公开招聘公告'} if params is None else params,**flags)

    def claim(self, ticket, provider='baidu', params=None, tool=None):
        tool=tool or ('baidu_web_search' if provider=='baidu' else 'tavily_search')
        return self.call('search_claim',id=ticket['id'],provider=provider,tool=tool,
                         params={'query':'公开招聘公告'} if params is None else params)

    def finish(self,ticket,status='success',**extra):
        return self.call('end',id=ticket['id'],status=status,
                         payload={'items':[{'url':'https://example.org/job','title':'招聘公告'}]},**extra)

    def move(self,seconds):
        self.clock+=timedelta(seconds=seconds)

    def stats(self,provider='baidu'):
        return self.call('status')['search_budgets'][provider]

    def test_cache_budget_and_single_claim_across_tasks(self):
        a=self.begin()
        self.assertEqual(a['status'],'running')
        self.assertEqual(self.stats()['daily_reserved'],1)
        self.assertEqual(self.begin(task=FIT,params={'query':'第二个公告'})['status'],'busy')
        with self.assertRaises(ValueError):self.claim(a,params={'query':'不同的参数'})
        self.assertEqual(self.claim(a),{'claimed':True,'task':SC})
        with self.assertRaises(ValueError):self.claim(a)
        self.finish(a)
        self.assertEqual(self.begin(task=FIT)['status'],'cache')
        limited=self.begin(params={'query':'另一份公告'})
        self.assertEqual(limited['reason'],'local_rate_limit')
        self.move(0.5)
        self.assertEqual(self.begin(params={'query':'另一份公告'})['status'],'running')
        self.assertEqual(self.stats()['daily_reserved'],2)

    def test_concurrent_different_keywords_cannot_double_spend(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda n:self.begin(params={'query':'公开招聘'+str(n)}),[1,2]))
        self.assertCountEqual([r['status'] for r in results],['running','busy'])
        self.assertEqual(self.stats()['daily_reserved'],1)

    def test_web_fetch_is_independent_and_daily_only(self):
        def fetch(n, task=SC):
            return self.begin('baidu_fetch', {'url':f'https://example.org/{n}'}, task, 'baidu_web_fetch')

        for n in range(50):
            ticket = fetch(n)
            self.assertEqual(ticket['status'], 'running')
            self.claim(ticket, 'baidu_fetch', {'url':f'https://example.org/{n}'}, 'baidu_web_fetch')
            self.finish(ticket)
            self.move(0.5)
        self.assertEqual(fetch(50, FIT)['reason'], 'local_daily_budget')
        self.assertEqual(fetch(0, FIT)['status'], 'cache')
        self.assertEqual(self.stats('baidu_fetch')['daily_reserved'], 50)
        self.assertNotIn('monthly_limit', self.stats('baidu_fetch'))
        self.assertEqual(self.stats()['daily_reserved'], 0)
        self.clock += timedelta(days=1)
        self.finish(fetch(50), 'restricted', error_code='429')
        self.assertEqual(fetch(51)['reason'], 'restricted')
        self.assertEqual(self.begin()['status'], 'running')

    def test_fetch_policy_and_cache_expiry(self):
        def fetch(url):
            return self.begin('baidu_fetch', {'url':url}, tool='baidu_web_fetch')

        for url in ('https://www.zhihu.com/question/1','https://xiaohongshu.com/post'):
            self.assertEqual(fetch(url)['status'], 'skipped')
        for url in ('http://localhost/a','http://127.0.0.1/','https://example.org/?token=abc',''):
            with self.assertRaises(ValueError):
                fetch(url)
        url = 'https://example.org/post'
        self.finish(fetch(url))
        self.move(1799)
        self.assertEqual(fetch(url)['status'], 'cache')
        self.move(1)
        self.finish(fetch(url), 'quota', error_code='QUOTA_USER_DAILY_FREE')
        self.assertEqual(fetch(url)['status'], 'stale')
        self.assertEqual(self.stats('baidu_fetch')['daily_reserved'], 2)
        self.assertEqual(self.call('status')['circuits'][0]['retry_at'],'2026-12-19T00:00:00+08:00')

    def test_daily_and_monthly_resets(self):
        with patch.dict(search_budget.DAILY,{'baidu':1}),patch.dict(search_budget.MONTHLY,{'baidu':2}):
            first=self.begin(); self.claim(first); self.finish(first); self.move(1)
            self.assertEqual(self.begin(params={'query':'另一份公告'})['reason'],'local_daily_budget')
            self.clock+=timedelta(days=1)
            second=self.begin(params={'query':'另一份公告'}); self.finish(second); self.move(1)
            self.assertEqual(self.begin(params={'query':'第三份公告'})['reason'],'local_monthly_budget')
            self.clock=datetime(2027,1,1,0,0,tzinfo=retrieval.CST)
            self.assertEqual(self.begin(params={'query':'第三份公告'})['status'],'running')

    def test_tavily_search_and_extract_share_credits(self):
        with patch.dict(search_budget.MONTHLY,{'tavily':3}):
            search=self.begin('tavily',{'query':'AI 招聘','search_depth':'advanced'})
            self.finish(search); self.move(1)
            extract={'urls':['https://example.org/notice'],'extract_depth':'advanced'}
            self.assertEqual(self.begin('tavily',extract,tool='tavily_extract')['reason'],'local_monthly_budget')
            extract['extract_depth']='basic'
            ticket=self.begin('tavily',extract,tool='tavily_extract')
            self.assertEqual(ticket['status'],'running')
            self.assertEqual(self.stats('tavily')['monthly_available'],0)

    def test_tavily_usage_is_meter_free_and_rate_limited(self):
        probe=self.begin('tavily',{},tool='tavily_usage')
        self.claim(probe,'tavily',{},'tavily_usage')
        self.finish(probe)
        self.assertEqual(self.stats('tavily')['monthly_reserved'],0)
        self.assertEqual(self.begin('tavily')['reason'],'local_rate_limit')
        self.move(1)
        self.assertEqual(self.begin('tavily')['status'],'running')

    def test_provider_quota_and_rate_failure_are_distinct(self):
        a=self.begin(); self.finish(a,'quota',error_code='QUOTA_USER_DAILY_FREE')
        pause=self.call('status')['circuits'][0]
        self.assertEqual(pause['retry_at'],'2026-12-19T00:00:00+08:00')
        b=self.begin('tavily'); self.finish(b,'restricted',error_code='429')
        other=next(x for x in self.call('status')['circuits'] if x['provider']=='tavily')
        self.assertEqual(other['retry_at'],'2026-12-18T10:30:00+08:00')
        self.assertEqual(self.stats()['monthly_reserved'],1)
        self.assertEqual(self.stats('tavily')['monthly_reserved'],1)

    def test_policy_and_manual_scope(self):
        skipped=self.begin('tavily',{'urls':['https://www.zhihu.com/question/1']},tool='tavily_extract')
        self.assertEqual(skipped,{'status':'skipped','reason':'provider_disabled'})
        self.assertFalse(self.db.exists())
        blocked=self.begin('tavily',{'query':'site:xiaohongshu.com 招聘'})
        self.assertEqual(blocked['status'],'skipped')
        ticket=self.begin(task=retrieval.MANUAL_SEARCH_TASK)
        self.assertEqual(self.claim(ticket)['task'],retrieval.MANUAL_SEARCH_TASK)
        self.finish(ticket)
        # A separate research purpose does not reset the free quota or spacing.
        self.assertEqual(self.begin(task='phd_admissions',params={'query':'新词'})['reason'],'local_rate_limit')
        self.move(1)
        phd = self.begin(task='phd_admissions',params={'query':'新词'})
        self.assertEqual(self.claim(phd,params={'query':'新词'})['task'],'phd_admissions')
        self.assertEqual(self.stats('baidu')['daily_reserved'],2)

    def test_account_allowance_snapshot_and_no_missing_reservation(self):
        self.assertEqual(self.begin('tavily',tool_missing=True)['status'],'blocked')
        self.assertEqual(self.stats('tavily')['monthly_reserved'],0)
        self.call('search_allowance',provider='tavily',observation={
            'plan_limit':1000,'plan_used':100,'key_limit':150,'key_used':130})
        self.assertEqual(self.stats('tavily')['last_account_check']['available'],20)
        with self.assertRaises(ValueError):self.begin('baidu',{'query':'公开','edition':'pro'})


if __name__=='__main__':
    unittest.main()
