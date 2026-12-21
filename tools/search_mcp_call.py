"""Use the registered local stdio MCP when an open Codex chat has stale tools."""

import asyncio
import json
import os
from pathlib import Path
import re
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from search_credentials import configured


NAMES={'baidu':'baidu-search','tavily':'tavily'}


def available(provider):
    if provider not in NAMES or not configured(provider):
        return False
    config=Path(os.environ.get('CODEX_HOME',str(Path.home()/'.codex')))/'config.toml'
    try:
        text=config.read_text(encoding='utf8')
    except OSError:
        return False
    name=re.escape(NAMES[provider])
    match=re.search(r'(?ms)^\[mcp_servers\.'+name+r'\]\s*\n(.*?)(?=^\[|\Z)',text)
    if not match:
        return False
    block=match.group(1)
    return 'search_mcp.py' in block and not re.search(r'(?m)^enabled\s*=\s*false\b',block)


def bounded(data):
    # The fallback transports the live reply across a shell tool with a fixed
    # output budget. Preserve complete JSON and mark any text truncation.
    rows=data.get('items',[])
    if not isinstance(rows,list) or not rows:
        return data
    share=max(200,22000//len(rows))
    for row in rows:
        text=row.get('summary','')
        if isinstance(text,str) and len(text)>share:
            row['summary']=text[:share]
            row['live_truncated']=True
    return data


async def call(provider, tool, args):
    if not available(provider):
        return {'error_kind':'error','error_code':'NO_AUTH','message':'本机 MCP 未配置或未授权。'},True
    # The JS bridge must already have reserved the call; the server verifies
    # the id and arguments and consumes that reservation only once.
    if not isinstance(args,dict) or not isinstance(args.get('psm_call_id'),str):
        return {'error_kind':'error','error_code':'INVALID_RESERVATION'},True
    par=StdioServerParameters(command=sys.executable,
        args=['-B','-I','-X','utf8',str(HERE/'search_mcp.py'),provider])
    async with stdio_client(par) as (reader,writer),ClientSession(reader,writer) as session:
        await session.initialize()
        result=await session.call_tool(tool,args)
        data=json.loads(result.content[0].text)
        return bounded(data),bool(result.isError)


def main():
    if len(sys.argv)==3 and sys.argv[1]=='--available':
        print(json.dumps({'available':available(sys.argv[2])}))
        return
    try:
        req=json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
        data,error=asyncio.run(asyncio.wait_for(call(req['provider'],req['tool'],req['args']),120))
    except (asyncio.TimeoutError,TimeoutError):
        data,error={'error_kind':'timeout','message':'本机 MCP 调用超时。'},True
    except Exception:
        data,error={'error_kind':'error','message':'本机 MCP 调用失败。'},True
    print(json.dumps({'isError':error,'content':[{'type':'text','text':json.dumps(data,ensure_ascii=False)}]},ensure_ascii=False))


if __name__=='__main__':
    main()
