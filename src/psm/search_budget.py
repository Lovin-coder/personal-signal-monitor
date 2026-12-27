"""Conservative public-search reservations shared by all local MCP callers."""

from datetime import datetime, timedelta
import re
from urllib.parse import urlsplit

from .retrieval_safe import clean_url
from .signals import CST, require


TOOLS = {
    'baidu': {'baidu_web_search': 3600, 'baidu_connection_status': 300},
    'baidu_fetch': {'baidu_web_fetch': 1800},
    'tavily': {'tavily_search': 3600, 'tavily_extract': 3600, 'tavily_usage': 300},
}
DIAGNOSTICS = {'baidu_connection_status', 'tavily_usage'}
DAILY = {'baidu': 50, 'baidu_fetch': 50}
MONTHLY = {'baidu': 1500, 'tavily': 1000}
# Conservative local minimum time between paid-capable reservations, including
# SDK/API variants and all PSM tasks. In-flight requests are additionally serial.
SPACING = {'baidu_fetch': 0.5, 'baidu': 0.5, 'tavily': 1.0}
SCHEMA = """
CREATE TABLE IF NOT EXISTS search_reservations(
 call_id TEXT PRIMARY KEY REFERENCES calls(id), provider TEXT NOT NULL,
 day TEXT NOT NULL, month TEXT NOT NULL, at REAL NOT NULL,
 units INTEGER NOT NULL, claimed INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS search_reservation_time ON search_reservations(provider,day,month,at);
CREATE TABLE IF NOT EXISTS search_account_allowance(
 provider TEXT PRIMARY KEY, checked_at TEXT NOT NULL, plan_limit INTEGER NOT NULL,
 plan_used INTEGER NOT NULL, key_limit INTEGER, key_used INTEGER NOT NULL);
"""


def _int(value, lower, upper):
    require(type(value) is int and lower <= value <= upper, '搜索结果数量超出范围')


def community_url(value):
    try:
        host = (urlsplit(value if '://' in value else 'https://'+value).hostname or '').lower().rstrip('.')
    except (TypeError, ValueError):
        return False
    return any(host == name or host.endswith('.'+name) for name in ('zhihu.com','xiaohongshu.com','xhslink.com'))


def community_requested(params):
    return (community_url(params.get('url', '')) or any(community_url(v) for name in ('urls','include_domains')
                for v in params.get(name, []) if isinstance(v,str))
            or bool(re.search(r'(?i)(?:site:\s*|https?://)(?:[a-z0-9-]+\.)*(?:zhihu\.com|xiaohongshu\.com|xhslink\.com)',
                              str(params.get('query','')))))


def cost(provider, tool, params):
    """Validate only the documented free-capable subset and reserve worst-case units."""
    if tool in DIAGNOSTICS:
        require(not params, '状态查询无需业务参数')
        return 0
    if tool == 'baidu_web_fetch':
        url = params.get('url')
        require(params.keys() <= {'url', 'format'} and params.get('format', 'markdown') in ('text', 'markdown'),
                '抓取只接受公开网址与正文格式')
        require(isinstance(url, str) and url and clean_url(url) == url,
                '请使用规范、无认证或跟踪参数的公开 URL')
        return 1
    if tool == 'baidu_web_search':
        require(params.keys() <= {'query', 'count', 'freshness'}, '百度搜索仅支持标准国内网页查询')
        query = params.get('query')
        require(isinstance(query, str) and query.strip() and
                sum(1 if c.isascii() else 2 for c in query)<=72, '百度查询请控制在72个字符单位内，中文字符按2计')
        _int(params.get('count', 10), 1, 50)
        require(params.get('freshness','week') in ('pw','pm','py','week','month','semiyear','year'), '不支持的百度检索时段')
        return 1
    if tool == 'tavily_search':
        require(params.keys() <= {'query', 'max_results', 'search_depth', 'include_domains'}, '不支持的 Tavily 查询参数')
        query = params.get('query')
        require(isinstance(query, str) and 0 < len(query.strip()) <= 400, '需要公开搜索关键词')
        _int(params.get('max_results', 10), 1, 20)
        domains = params.get('include_domains', [])
        require(isinstance(domains, list) and len(domains) <= 10 and all(
            isinstance(d, str) and re.fullmatch(r'[a-zA-Z0-9.-]{4,100}', d)
            and clean_url('https://' + d) for d in domains), '需要公开站点域名')
        depth = params.get('search_depth', 'basic')
        require(depth in ('basic', 'advanced'), '仅支持 basic 或 advanced')
        return 1 if depth == 'basic' else 2
    if tool == 'tavily_extract':
        require(params.keys() <= {'urls', 'extract_depth'}, '不支持的 Tavily 提取参数')
        urls = params.get('urls')
        require(isinstance(urls, list) and 1 <= len(urls) <= 5 and all(
            isinstance(u, str) and clean_url(u) for u in urls), '每次须提供 1 至 5 个公开 URL')
        depth = params.get('extract_depth', 'basic')
        require(depth in ('basic', 'advanced'), '仅支持 basic 或 advanced')
        # Tavily prices batches of five successful URLs. Reserve a full batch
        # even when some URLs could fail, so lost replies cannot overspend.
        return 1 if depth == 'basic' else 2
    raise ValueError('未知的新检索工具')


def periods(clock):
    clock = clock.astimezone(CST)
    return clock.date().isoformat(), clock.strftime('%Y-%m')


def next_month(clock):
    now = clock.astimezone(CST)
    return datetime(now.year + (now.month == 12), 1 if now.month == 12 else now.month + 1, 1, tzinfo=CST)


def counts(db, provider, clock):
    day, month = periods(clock)
    used_day, used_month, last = db.execute('''SELECT
      coalesce(sum(CASE WHEN day=? THEN units ELSE 0 END),0),
      coalesce(sum(CASE WHEN month=? THEN units ELSE 0 END),0),
      max(CASE WHEN units>0 OR provider='tavily' THEN at END)
      FROM search_reservations WHERE provider=?''', (day, month, provider)).fetchone()
    return used_day, used_month, last


def check(db, provider, units, clock):
    """Return a local budget/rate decision; no remote quota is inferred."""
    if not units and provider!='tavily':
        return None
    day, month, last = counts(db, provider, clock)
    if units and provider in MONTHLY and month + units > MONTHLY[provider]:
        return 'local_monthly_budget', next_month(clock).isoformat()
    if units and provider in DAILY and day + units > DAILY[provider]:
        tomorrow = (clock.astimezone(CST) + timedelta(days=1)).date()
        return 'local_daily_budget', datetime.combine(tomorrow, datetime.min.time(), tzinfo=CST).isoformat()
    when = clock.timestamp()
    if last is not None and last + SPACING[provider] > when:
        return 'local_rate_limit', datetime.fromtimestamp(last + SPACING[provider], CST).isoformat()
    return None


def reserve(db, call_id, provider, units, clock):
    day, month = periods(clock)
    db.execute('INSERT INTO search_reservations(call_id,provider,day,month,at,units) VALUES(?,?,?,?,?,?)',
               (call_id, provider, day, month, clock.timestamp(), units))


def claim(db, call_id, provider, tool, cache_key, clock):
    """Consume one matching live reservation before the connector sends a request."""
    row = db.execute('''SELECT c.provider,c.tool,c.cache_key,c.status,c.expires,r.claimed,r.day,c.task
                         FROM calls c JOIN search_reservations r ON r.call_id=c.id WHERE c.id=?''',
                     (call_id,)).fetchone()
    require(row and row['provider']==provider and row['tool']==tool and row['cache_key']==cache_key
            and row['status']=='running' and row['expires']>clock.timestamp() and not row['claimed']
            and row['day']==periods(clock)[0],
            '没有有效的单次检索预约')
    db.execute('UPDATE search_reservations SET claimed=1,at=? WHERE call_id=?', (clock.timestamp(),call_id))
    return {'claimed': True, 'task':row['task']}


def record_account(db, provider, observation, clock):
    require(provider == 'tavily' and isinstance(observation, dict), '不支持此账户额度快照')
    values = [observation.get(name) for name in ('plan_limit','plan_used','key_limit','key_used')]
    require(all(type(value) is int and 0<=value<=10**10 for value in (values[0],values[1],values[3]))
            and (values[2] is None or type(values[2]) is int and 0<=values[2]<=10**10), '账户额度格式无效')
    db.execute('INSERT OR REPLACE INTO search_account_allowance VALUES(?,?,?,?,?,?)',
               (provider,clock.astimezone(CST).isoformat(),*values))
    return {'recorded':True}


def status(db, clock):
    day, month = periods(clock)
    out = {}
    for provider in TOOLS:
        daily, monthly, _ = counts(db, provider, clock)
        info = {'day': day, 'month': month, 'monthly_reserved': monthly,
                'min_interval_seconds': SPACING[provider], 'source': 'local_reservations'}
        if provider in MONTHLY:
            info.update(monthly_limit=MONTHLY[provider], monthly_available=max(0, MONTHLY[provider]-monthly))
        if provider in DAILY:
            info.update(daily_limit=DAILY[provider], daily_reserved=daily,
                        daily_available=max(0, DAILY[provider]-daily))
        account = db.execute('SELECT checked_at,plan_limit,plan_used,key_limit,key_used FROM search_account_allowance WHERE provider=?',
                             (provider,)).fetchone()
        if account is not None:
            remaining = max(0,account['plan_limit']-account['plan_used'])
            if account['key_limit'] is not None:
                remaining = min(remaining,max(0,account['key_limit']-account['key_used']))
            info['last_account_check'] = {**dict(account),'available':remaining}
        out[provider] = info
    return out
