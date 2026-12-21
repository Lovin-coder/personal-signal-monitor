// Read-only client for the two locally registered MCPs when a chat has stale tools.
// JSON on stdin. The MCP session and raw note handles never leave this process.
'use strict';
const {readFileSync}=require('node:fs');
const {homedir}=require('node:os');
const {join}=require('node:path');
const {spawnSync}=require('node:child_process');
const bridge=eval(readFileSync(join(__dirname,'retrieve.js'),'utf8'));
const reads=['check_login_status','search_feeds','get_feed_detail','user_profile'];

function endpoints(config){
  const urls={};
  let name;
  for(const line of config.split(/\r?\n/)){
    if(/^\s*\[/.test(line))name=line.match(/^\s*\[mcp_servers\.(xiaohongshu(?:_b)?)\]\s*(?:#.*)?$/)?.[1];
    if(!name)continue;
    // A scoped tool list or custom headers require the native Codex connection.
    if(/^\s*(?:enabled\s*=\s*false\b|(?:enabled_tools|disabled_tools|http_headers|env_http_headers|bearer_token_env_var)\s*=)/.test(line)){
      delete urls[name];name=null;continue;
    }
    const match=line.match(/^\s*url\s*=\s*["'](http:\/\/127\.0\.0\.1:\d{1,5}\/mcp\/?)["']\s*(?:#.*)?$/);
    if(match)urls[name]=match[1];
  }
  if(urls.xiaohongshu && urls.xiaohongshu_b &&
     new URL(urls.xiaohongshu).origin===new URL(urls.xiaohongshu_b).origin)throw Error('duplicate endpoint');
  return urls;
}

function connector(url){
  let session,protocol,seq=0;
  async function send(method,params,notify=false){
    const id=++seq;
    const response=await fetch(url,{method:'POST',redirect:'error',
      headers:{'Content-Type':'application/json','Accept':'application/json, text/event-stream',
        ...(session?{'Mcp-Session-Id':session}:{}),...(protocol?{'MCP-Protocol-Version':protocol}:{})},
      body:JSON.stringify({jsonrpc:'2.0',method,params,...(notify?{}:{id})}),
      signal:AbortSignal.timeout(method==='tools/call'?120000:8000)});
    if(!response.ok)throw Error([403,429].includes(response.status)?'restricted':'MCP HTTP failure');
    if(method==='initialize')session=response.headers.get('mcp-session-id');
    const raw=await response.text();
    if(notify)return;
    const packet=raw.trim().startsWith('{')?JSON.parse(raw):
      raw.split('\n').filter(s=>s.startsWith('data:')).map(s=>JSON.parse(s.slice(5))).find(x=>x.id===id);
    if(packet?.id!==id)throw Error('MCP response mismatch');
    if(packet.error)return {isError:true,content:[{type:'text',text:packet.error.message||'MCP error'}]};
    return packet.result;
  }
  return async (name,args)=>{
    if(!reads.includes(name))throw Error('read-only');
    if(!protocol){
      const init=await send('initialize',{protocolVersion:'2025-03-26',capabilities:{},
        clientInfo:{name:'psm',version:'1.0'}});
      if(!init?.protocolVersion)throw Error('MCP initialization failed');
      protocol=init.protocolVersion;
      await send('notifications/initialized',{},true);
    }
    try{return await send('tools/call',{name,arguments:args})}
    catch(e){
      // The server may still be reading the page. Do not issue a duplicate.
      if(e.message!=='restricted' && e.cause?.code!=='ECONNREFUSED')e.outcomeUnknown=true;
      throw e;
    }
  };
}

function rpc(req){
  const r=spawnSync('python',['-B','-X','utf8',join(__dirname,'../run_psm.py'),'retrieval','rpc'],
    {input:JSON.stringify(req),encoding:'utf8',windowsHide:true});
  if(r.status!==0)throw Error('PSM gate unavailable');
  return JSON.parse(r.stdout);
}

async function run(input,urls,invoke=connector,gate=rpc){
  const io={};
  for(const [name,url] of Object.entries(urls)){
    const fn=invoke(url);
    for(const tool of reads)io['mcp__'+name+'__'+tool]=args=>fn(tool,args);
  }
  const client=bridge(input.task,io,input.announcement_gap,gate);
  if(input.op==='login')return client.call('xhs','check_login_status');
  if(input.op==='gaps')return client.gaps();
  if(input.op!=='search'||typeof input.keyword!=='string'||!input.keyword.trim())throw Error('search required');
  if(input.details!==undefined&&(!Array.isArray(input.details)||input.details.some(
    x=>!(Number.isInteger(x)&&x>=0)&&!(typeof x==='string'&&/^[a-f0-9]{24}$/i.test(x)))))throw Error('invalid selection');
  const search=await client.search(input.keyword,input.filters||{});
  const result={search,details:[]};
  if(!['success','partial','cache'].includes(search.status))return result;
  for(const target of [...new Set(input.details||[])]){
    const items=search.payload?.items||[];
    const item=Number.isInteger(target)?items[target]:items.find(it=>it.id===target);
    if(!item){result.details.push({status:'skipped',reason:'not_in_results'});continue}
    const detail=input.profile===true?await client.profile(item.id):await client.detail(item.id,input.deep===true);
    result.details.push(detail);
    if(!['success','partial','cache'].includes(detail.status))break;
  }
  return result;
}
module.exports={run,endpoints};
if(require.main===module){
  (async()=>{
    const input=JSON.parse(readFileSync(0,'utf8').replace(/^\uFEFF/,''));
    const config=readFileSync(join(process.env.CODEX_HOME||join(homedir(),'.codex'),'config.toml'),'utf8');
    const result=await run(input,endpoints(config));
    console.log(JSON.stringify(result));
  })().catch(()=>{console.error('PSM 本机小红书调用未完成，请核对输入、注册及调度状态。');process.exitCode=1});
}
