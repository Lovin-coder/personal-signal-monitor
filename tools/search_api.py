"""Small public-search clients for the official Baidu and Tavily APIs."""

import httpx


BAIDU = 'https://qianfan.baidubce.com/v2/ai_search/web_search'
TAVILY = 'https://api.tavily.com'


class SearchFailure(Exception):
    def __init__(self, kind='error', code=None):
        super().__init__(kind)
        self.kind = kind
        self.code = code


def request(client, provider, method, url, body=None):
    try:
        response = client.request(method, url, json=body) if body is not None else client.request(method, url)
    except httpx.TimeoutException:
        raise SearchFailure('timeout') from None
    except httpx.HTTPError:
        raise SearchFailure() from None
    try:
        data = response.json()
    except ValueError:
        status=response.status_code
        kind=('restricted' if status==429 else 'quota' if status in (402,432,433)
              else 'timeout' if status in (408,504) else 'error')
        raise SearchFailure(kind,str(status) if status>=400 else 'INVALID_RESPONSE') from None
    if not isinstance(data, dict):
        raise SearchFailure('error', 'INVALID_RESPONSE')
    code = data.get('code') or data.get('error_code')
    if provider == 'baidu' and code == 'RATE_LIMIT_SEARCH_QPS':
        raise SearchFailure('restricted', code)
    if provider == 'baidu' and code in ('QUOTA_USER_DAILY_FREE', 'BILLING_INSUFFICIENT_BALANCE'):
        raise SearchFailure('quota', code)
    if not response.is_success:
        status = response.status_code
        kind = ('restricted' if status == 429 else 'quota' if status in (402, 432, 433)
                else 'timeout' if status in (408, 504) else 'error')
        raise SearchFailure(kind, str(status))
    if provider == 'baidu' and code not in (None, 0, '0', 200, '200', 'Success', 'success'):
        raise SearchFailure('error', 'INVALID_RESPONSE')
    if data.get('error') or data.get('success') is False:
        raise SearchFailure('error', 'INVALID_RESPONSE')
    return data


def tavily_allowance(client):
    data = request(client, 'tavily', 'GET', TAVILY + '/usage')
    account, key = data.get('account'), data.get('key')
    if not isinstance(account, dict) or not isinstance(key, dict):
        raise SearchFailure('error', 'TAVILY_USAGE_UNAVAILABLE')
    observation = {'plan_limit': account.get('plan_limit'), 'plan_used': account.get('plan_usage'),
                   'key_limit': key.get('limit'), 'key_used': key.get('usage')}
    if any(type(observation[k]) is not int or not 0<=observation[k]<=10**10
           for k in ('plan_limit','plan_used','key_used')):
        raise SearchFailure('error', 'TAVILY_USAGE_UNAVAILABLE')
    limit = observation['key_limit']
    if limit is not None and (type(limit) is not int or not 0<=limit<=10**10):
        raise SearchFailure('error', 'TAVILY_USAGE_UNAVAILABLE')
    remaining = max(0, observation['plan_limit']-observation['plan_used'])
    if limit is not None:
        remaining = min(remaining, max(0, limit-observation['key_used']))
    return observation, remaining


def baidu_fetch(client, params):
    body = {'urls': [params['url']], 'content': {'format': params.get('format', 'markdown')}}
    return request(client, 'baidu', 'POST', 'https://qianfan.baidubce.com/v2/ai_search/web_fetch', body)


def baidu_search(client, params):
    payload = {'messages': [{'role': 'user', 'content': params['query']}],
               'search_source': 'baidu_search_v2', 'edition': 'standard',
               'resource_type_filter': [{'type': 'web', 'top_k': params.get('count', 10)}]}
    if 'freshness' in params:
        freshness=params['freshness']
        payload['search_recency_filter']={'pw':'week','pm':'month','py':'year'}.get(freshness,freshness)
    return request(client, 'baidu', 'POST', BAIDU, payload)


def tavily_search(client, params):
    payload = {'query': params['query'], 'search_depth': params.get('search_depth', 'basic'),
               'max_results': params.get('max_results', 10), 'auto_parameters': False,
               'include_answer': False, 'include_raw_content': False, 'include_usage': True}
    if params.get('include_domains'):
        payload['include_domains'] = params['include_domains']
    return request(client, 'tavily', 'POST', TAVILY + '/search', payload)


def tavily_extract(client, params, urls):
    payload = {'urls': urls, 'extract_depth': params.get('extract_depth', 'basic'),
               'format': 'markdown', 'include_usage': True}
    return request(client, 'tavily', 'POST', TAVILY + '/extract', payload)
