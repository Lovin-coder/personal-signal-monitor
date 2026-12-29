"""Local stdio MCP servers backed by official search APIs and the PSM ledger."""

import asyncio
import time
import json
from pathlib import Path
import sys

import httpx
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'src'))

from psm import retrieval, search_budget
from psm.retrieval_safe import clean_url, candidate_url
from search_api import SearchFailure, baidu_fetch, baidu_search, tavily_allowance, tavily_extract, tavily_search
from search_credentials import get


def schema(properties, required=()):
    return {'type':'object','properties':{
        **properties, 'psm_call_id':{'type':'string','description':'PSM 已登记的内部单次预约；普通 MCP 调用留空。'}},
        'required':list(required),'additionalProperties':False}


QUERY = {'type':'string','description':'公开搜索关键词，不传个人身份、凭据或私有链接。'}
DEPTH = {'type':'string','enum':['basic','advanced']}
SPECS = {
    'baidu': [
        ('baidu_web_search','百度千帆标准国内网页搜索，免费额度内获取标题、网址、摘要与日期。查询长度不超过72个字符单位，中文按2计。',
         schema({'query':QUERY,'count':{'type':'integer','minimum':1,'maximum':50},
                 'freshness':{'type':'string','enum':['pw','pm','py','week','month','semiyear','year']}},('query',))),
        ('baidu_web_fetch', '百度千帆网页抓取。每次读取一个公开 URL，返回正文、标题及可用的发布日期。',
         schema({'url': {'type': 'string'}, 'format': {'type': 'string', 'enum': ['markdown', 'text']}}, ('url',))),
        ('baidu_connection_status','检查本机百度搜索凭据是否已配置；无需发起搜索。',schema({})),
    ],
    'tavily': [
        ('tavily_search','Tavily 公开网页检索，默认 basic；按官方用量接口和 PSM 预约控制额度。',
         schema({'query':QUERY,'max_results':{'type':'integer','minimum':1,'maximum':20},
                 'search_depth':DEPTH,'include_domains':{'type':'array','items':{'type':'string'},'maxItems':10}},('query',))),
        ('tavily_extract','提取最多五个已知公开 URL 正文；默认 basic。',
         schema({'urls':{'type':'array','items':{'type':'string'},'minItems':1,'maxItems':5},
                 'extract_depth':DEPTH},('urls',))),
        ('tavily_usage','读取官方 API 的账户及 Key 使用量，不执行网页搜索。',schema({})),
    ],
}


MESSAGES = {'error':'检索接口调用或授权失败，请按调度状态处理。',
            'timeout':'检索接口请求超时，请等待退避。',
            'restricted':'服务暂时限频，请遵循冷却时间。',
            'quota':'可用免费额度不足，未启用超额付费。'}


def failure(exc):
    return {'error_kind':exc.kind,'error_code':exc.code,'message':MESSAGES[exc.kind]}


def answer(data, error=False):
    return types.CallToolResult(isError=error, content=[types.TextContent(
        type='text',text=json.dumps(data, ensure_ascii=False))])


def rows(provider, tool, data, task, *, preserve=False):
    if provider in ('baidu', 'baidu_fetch'):
        payload = data.get('data', data)
        if not isinstance(payload,dict):
            raise SearchFailure('error','INVALID_RESPONSE')
        found = next((payload.get(k) for k in ('references','results','web','items')
                      if isinstance(payload.get(k),list)),None)
    else:
        found = data.get('results')
    if provider == 'baidu_fetch' and not found and data.get('failed_results'):
        found = []
    if not isinstance(found,list):
        raise SearchFailure('error','INVALID_RESPONSE')
    items=[]
    for position,row in enumerate(found):
        if not isinstance(row,dict):
            continue
        raw_url=row.get('url') or row.get('link')
        url=(candidate_url(raw_url,task) if tool in ('baidu_web_search','tavily_search') else clean_url(raw_url))
        if not url or task in retrieval.ANNOUNCEMENT_TASKS and search_budget.community_url(url):
            continue
        title=row.get('title')
        text=next((row.get(k) for k in ('raw_content','content','summary','snippet','description','abstract')
                   if isinstance(row.get(k),str) and row[k]),'')
        if tool == 'baidu_web_fetch' and not text.strip():
            continue
        published=next((row.get(k) for k in ('published_at','published_date','publish_time','date')
                        if isinstance(row.get(k),(str,int))),None)
        item={'url':url,'title':title if isinstance(title,str) else '', 'summary':text}
        if preserve and tool in ('baidu_web_search','tavily_search'):item['position']=position
        if not preserve:
            item['title']=item['title'][:400]
            item['summary']=text[:60000 if tool in ('tavily_extract','baidu_web_fetch') else 12000]
        if published is not None:
            item['published_at']=published
        items.append(item)
    partial=bool(data.get('failed_results')) or any(not isinstance(row,dict) for row in found)
    if tool == 'baidu_web_fetch':
        partial = partial or not items or (not preserve and any(len(row.get('content') or '') > 60000 for row in found if isinstance(row, dict)))
    if preserve:
        partial = partial or len(found)!=len(items) or any(
            row.get("truncated") or row.get("has_more") for row in found if isinstance(row,dict))
    result={'items':items,'partial':partial}
    if tool in ('baidu_web_search','tavily_search'):
        result['partial'] |= len(found)!=len(items)
        if preserve:result['candidates']=dict(received=len(found),accepted=len(items))
    used=data.get('usage')
    if isinstance(used,dict) and type(used.get('credits')) is int and used['credits']>=0:
        result['creditsUsed']=used['credits']
    if tool=='tavily_extract' and data.get('failed_results'):
        result['failed_count']=len(data['failed_results']) if isinstance(data['failed_results'],list) else None
    return result


def timed_phase(trace, phase, call, *args):
    if trace is None:
        return call(*args)
    started=time.monotonic()
    try:
        value=call(*args)
    except Exception:
        trace["failed_at"]=phase
        raise
    finally:
        trace[phase+"_ms"]=round((time.monotonic()-started)*1000)
    return value


def live(provider, tool, params, task, *, preserve=False, trace=None):
    secret=get('baidu' if provider == 'baidu_fetch' else provider)
    if not secret:
        raise SearchFailure('error','NO_AUTH')
    if tool=='baidu_connection_status':
        return {'items':[],'configured':True,'verified':False}
    units=search_budget.cost(provider,tool,params)
    with httpx.Client(headers={'Authorization':'Bearer '+secret},timeout=35,follow_redirects=False) as client:
        if provider == 'baidu_fetch':
            data = baidu_fetch(client, params)
        elif provider=='baidu':
            data=baidu_search(client,params)
        else:
            observation, remaining=timed_phase(trace,"allowance",tavily_allowance,client)
            retrieval.dispatch({'op':'search_allowance','provider':'tavily','observation':observation})
            if tool=='tavily_usage':
                return {'items':[],'account_allowance':{**observation,'available':remaining}}
            if remaining<units:
                if trace is not None:
                    trace["failed_at"]="account_quota"
                raise SearchFailure('quota','TAVILY_FREE_LIMIT')
            if tool=='tavily_search':
                data=timed_phase(trace,"search",tavily_search,client,params)
            else:
                data=timed_phase(trace,"extract",tavily_extract,client,params,[clean_url(u) for u in params['urls']])
        result=rows(provider,tool,data,task,preserve=preserve)
        if preserve:
            result["tool_bytes"]=len(json.dumps(data,ensure_ascii=False,separators=(",",":")).encode())
        if secret in json.dumps(result,ensure_ascii=False):
            raise SearchFailure('error','INVALID_RESPONSE')
        return result


def invoke(provider, tool, args):
    params=dict(args or {})
    passed=params.pop('psm_call_id',None)
    try:
        search_budget.cost(provider,tool,params)
    except (KeyError,TypeError,ValueError):
        return failure(SearchFailure('error','InvalidParameter')),True
    if passed is None:
        ticket=retrieval.dispatch({'op':'begin','task':retrieval.MANUAL_SEARCH_TASK,
                                   'provider':provider,'tool':tool,'params':params})
        state=ticket['status']
        if state in ('cache','stale'):
            return {**ticket.get('payload',{}),'cache_status':state,'fetched':ticket.get('fetched'),
                    'partial':state=='stale' or ticket.get('payload',{}).get('partial',False)},False
        if state!='running':
            return {'error_kind':'error','message':'统一检索调度暂未放行。',
                    'reason':ticket.get('reason'),'retry_at':ticket.get('retry_at')},True
        call_id=ticket['id']
    else:
        call_id=passed
    try:
        claimed=retrieval.dispatch({'op':'search_claim','id':call_id,'provider':provider,'tool':tool,'params':params})
        result=live(provider,tool,params,claimed['task'])
        status='partial' if result.get('partial') else 'success'
        error=False
    except SearchFailure as exc:
        result=failure(exc)
        status=exc.kind
        error=True
    except (ValueError,KeyError,TypeError):
        result=failure(SearchFailure('error','INVALID_RESERVATION'))
        status='error'
        error=True
    except Exception:
        result=failure(SearchFailure())
        status='error'
        error=True
    if passed is None:
        req={'op':'end','id':call_id,'status':status,'error_code':result.get('error_code')}
        if not error:
            req['payload']=result
            if 'creditsUsed' in result:
                req.update(units=result['creditsUsed'],unit='credits')
        retrieval.dispatch(req)
    return result,error


def build(provider):
    server=Server(provider,version='1.0.0')
    tools=[types.Tool(name=name,description=description,inputSchema=args,
                      annotations=types.ToolAnnotations(readOnlyHint=True,destructiveHint=False))
           for name,description,args in SPECS[provider]]

    @server.list_tools()
    async def listed():
        return tools

    @server.call_tool()
    async def call(name,arguments):
        scope = 'baidu_fetch' if provider == 'baidu' and name == 'baidu_web_fetch' else provider
        if name not in search_budget.TOOLS[scope]:
            return answer(failure(SearchFailure('error','InvalidParameter')),True)
        try:
            result,error=await asyncio.to_thread(invoke,scope,name,arguments)
            return answer(result,error)
        except Exception:
            return answer(failure(SearchFailure()),True)
    return server


async def main():
    server=build(sys.argv[1])
    async with stdio_server() as (reader,writer):
        await server.run(reader,writer,server.create_initialization_options())


if __name__=='__main__':
    asyncio.run(main())
