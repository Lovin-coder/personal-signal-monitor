// Test both native Code Mode and the old-chat transport with synthetic MCP servers only.
'use strict';
const assert=require('node:assert/strict');
const {readFileSync,mkdtempSync,rmSync}=require('node:fs');
const {tmpdir}=require('node:os');
const {join}=require('node:path');
const {spawnSync}=require('node:child_process');
const http=require('node:http');
const {once}=require('node:events');
const {run,endpoints}=require('../tools/xhs_session.cjs');
const root=join(__dirname,'..');
const bridge=eval(readFileSync(join(root,'tools/retrieve.js'),'utf8'));
const tmp=mkdtempSync(join(tmpdir(),'psm-dual-'));
const note='a1'.repeat(12),bank='bank_and_cmb_internship',phd='phd_admissions';
const response=d=>({content:[{type:'text',text:JSON.stringify(d)}]});
const failed=text=>({isError:true,content:[{type:'text',text}]});
const search=(slot,id=note)=>response({feeds:[{id,xsecToken:'ephemeral-'+slot,noteCard:{user:{nickname:'公开'},displayTitle:'模拟笔记'}}]});
const ok=()=>response({data:{note:{noteId:note,desc:'样本',title:'更正',interactInfo:{commentCount:0}},comments:{list:[]}}});
let seq=0;
function fresh(){
  const db=join(tmp,++seq+'.db');
  return req=>{
    const input=JSON.stringify(req);
    assert(!input.includes('ephemeral-')&&!input.includes('private-draft'));
    const p=spawnSync('python',['-B','-X','utf8','run_psm.py','retrieval','--db',db,'rpc'],
      {cwd:root,input,encoding:'utf8'});
    assert.equal(p.status,0,p.stdout+p.stderr);
    if(req.op!=='policy'){
      const file=readFileSync(db);
      assert(!file.includes('ephemeral-')&&!file.includes('private-draft'));
    }
    return JSON.parse(p.stdout);
  };
}
async function native(task,primary,backup,kind){
  const log=[],io={},gate=fresh();
  for(const slot of ['A','B']){
    const prefix=slot==='A'?'mcp__xiaohongshu__':'mcp__xiaohongshu_b__';
    io[prefix+'search_feeds']=async()=>{
      log.push(slot+'S');
      if(kind==='double')return failed('请求超时');
      if(slot===primary){
        if(kind==='verify')return failed('需要安全验证');
        if(kind==='search')return failed('request timed out');
        if(kind==='connect')throw Object.assign(Error('connection failed'),{code:'ECONNREFUSED'});
        if(kind==='unknown')throw Object.assign(Error('timeout'),{outcomeUnknown:true});
      }
      return search(slot,kind==='wrong'&&slot===backup?'be'.repeat(12):note);
    };
    io[prefix+'get_feed_detail']=async args=>{
      log.push(slot+'D');
      assert.equal(args.xsec_token,'ephemeral-'+slot);
      return slot===primary?failed('读取超时'):ok();
    };
  }
  const m=bridge(task,io,'',gate);
  const s=await m.search('模拟');
  if(kind==='verify'||kind==='unknown'){
    assert.equal(s.status,kind==='verify'?'verification':'unknown');
    assert.deepEqual(log,[primary+'S']);
    if(kind==='verify'){
      const next=await bridge(task===bank?phd:bank,io,'',gate).search('另一个任务');
      assert.equal(next.status,'success');
      assert.deepEqual(log,[primary+'S',backup+'S']);
    }
    return;
  }
  if(kind==='double'){
    assert.equal(s.status,'timeout');
    assert.deepEqual(log,[primary+'S',backup+'S']);
    return;
  }
  assert.equal(s.status,'success');
  const d=await m.detail(note,true);
  assert(!JSON.stringify([s,d]).includes('ephemeral-'));
  if(kind==='wrong'){
    assert.equal(d.needs_review,true);
    assert.deepEqual(log,[primary+'S',primary+'D',backup+'S']);
    assert.equal((await m.gaps()).length,1);
    return;
  }
  assert.equal(d.status,'success');
  assert.equal(d.instance,backup);
  assert.deepEqual(log,kind==='detail'?[primary+'S',primary+'D',backup+'S',backup+'D']:
    [primary+'S',backup+'S',backup+'D']);
  const another=bridge(task===bank?phd:bank,io,'',gate);
  assert.equal((await another.detail(note,'standard')).status,'cache');
  assert.equal((await another.detail(note,false)).reused_depth,true);
  if(task===bank)assert.equal((await another.detail(note,'deep')).reason,'needs_live_search');
  assert.equal((await m.gaps()).length,0);
}

async function local(){
  const log=[];
  const server=http.createServer(async (req,res)=>{
    let data='';
    for await(const chunk of req)data+=chunk;
    const {method,params,id}=JSON.parse(data);
    if(method==='initialize')res.setHeader('mcp-session-id','only-for-test');
    else assert.equal(req.headers['mcp-session-id'],'only-for-test');
    if(method==='notifications/initialized'){res.writeHead(202);res.end();return}
    let result={protocolVersion:'2025-03-26'};
    if(method==='tools/call'){
      log.push(params.name);
      if(params.name==='get_feed_detail')assert.equal(params.arguments.xsec_token,'ephemeral-B');
      result=params.name==='search_feeds'?search('B'):ok();
    }
    res.setHeader('Content-Type','text/event-stream');
    res.end('event: message\ndata: '+JSON.stringify({jsonrpc:'2.0',id,result})+'\n\n');
  });
  server.listen(0,'127.0.0.1');await once(server,'listening');
  try{
    const cfg='[mcp_servers.xiaohongshu_b]\nurl="http://127.0.0.1:'+server.address().port+'/mcp"\n';
    assert.deepEqual(endpoints(cfg+'enabled = false\n'),{});
    assert.deepEqual(endpoints(cfg+'disabled_tools=["search_feeds"]\n'),{});
    assert.deepEqual(endpoints(cfg.replace('127.0.0.1','example.org')),{});
    const input={op:'search',keyword:'样本',task:phd,details:[0]};
    const result=await run(input,endpoints(cfg),undefined,fresh());
    assert.equal(result.details[0].instance,'B');
    assert.equal(result.details[0].status,'success');
    assert(!JSON.stringify(result).includes('ephemeral-'));
    await assert.rejects(run({...input,op:'like_feed'},endpoints(cfg),undefined,fresh()));
    assert.deepEqual(log,['search_feeds','get_feed_detail']);
  }finally{server.close()}
}
async function staleInventory(){
  const gate=fresh();
  let slot;
  const client=bridge(phd,{exec_command:async({cmd})=>{
    assert(cmd.includes('node personal-signal-monitor/tools/xhs_session.cjs'));
    const raw=Buffer.from(cmd.match(/FromBase64String\('([^']+)'\)/)[1],'base64').toString();
    const result=await run(JSON.parse(raw),{xiaohongshu_b:'B'},label=>async tool=>{
      slot=label;
      return tool==='search_feeds'?search(label):ok();
    },gate);
    return {exit_code:0,output:JSON.stringify(result)};
  }});
  const result=await client.xhsBatch('模拟查询',{details:[note],deep:true});
  assert.equal(slot,'B');
  assert.equal(result.details[0].instance,'B');
  await assert.rejects(client.xhsBatch('cookie=bad'));
  await assert.rejects(client.xhsBatch('样本',{details:['unknown']}));
}
async function contacts(){
  const gate=fresh(),userId='be'.repeat(12), sent=[];
  const io={
    mcp__xiaohongshu_b__search_feeds:async()=>response({feeds:[{id:note,xsecToken:'ephemeral-B',
      noteCard:{user:{userId,nickname:'公开作者'},displayTitle:'岗位'}}]}),
    mcp__xiaohongshu_b__user_profile:async args=>{
      assert.equal(args.user_id,userId);
      assert.equal(args.tab,'note');
      assert.equal(args.xsec_token,'ephemeral-B');
      return response({feeds:[{id:note,noteCard:{user:{nickname:'公开作者'},displayTitle:'岗位'}}]});
    },
    mcp__xiaohongshu_b__get_feed_detail:async()=>response({data:{
      note:{noteId:note,desc:'岗位'},comments:{list:[{id:'c1',content:'还在招吗'}]}}}),
    mcp__xiaohongshu_b__post_comment_to_feed:async args=>{
      sent.push(args);
      return response({success:true});
    },
    mcp__xiaohongshu_b__reply_comment_in_feed:async args=>{
      sent.push(args);
      throw Error('connection interrupted');
    }
  };
  let grant=null;
  const host={approvalFor:async()=>grant};
  const client=bridge(phd,io,'',gate,host);
  const input={action:'comment',feed_id:note,content:'private-draft'};
  const reply={...input,action:'reply',comment_id:'c1'};
  assert.equal((await bridge(bank,io,'',gate,host).sendApproved(input)).reason,'action_disabled');
  assert.equal((await client.call('xhs','post_comment_to_feed',input)).reason,'not_public_read');
  assert.equal((await client.profile(note)).reason,'needs_live_search');
  await client.search('实习');
  assert.equal((await client.profile(note)).payload.items[0].title,'岗位');
  assert.equal((await client.sendApproved({...input,action:'dm'})).status,'handoff_required');
  assert.equal((await client.sendApproved(reply)).reason,'unverified_comment');
  await client.detail(note);
  assert.equal((await client.sendApproved(input)).reason,'approval_required');
  const request=await client.prepareContact(input);
  grant={approved:true,id:'first',digest:request.digest,expiresAt:Date.now()-10};
  assert.equal((await client.sendApproved(input)).reason,'approval_required');
  grant.expiresAt=Date.now()+60000;
  assert.equal((await client.sendApproved({...input,content:'changed'})).reason,'approval_required');
  assert.equal((await client.sendApproved(reply)).reason,'approval_required');
  assert.equal(sent.length,0);
  assert.equal((await client.sendApproved(input)).status,'accepted');
  assert.equal((await client.sendApproved(input)).reason,'approval_used');
  grant={...grant,id:'second',digest:(await client.prepareContact(reply)).digest};
  assert.equal((await client.sendApproved(reply)).status,'unknown');
  assert.equal((await client.sendApproved(reply)).reason,'approval_used');
  assert.equal(sent.length,2);
  assert.equal(sent[1].comment_id,'c1');
  assert.equal((await client.status()).xhs_budget.used_by_task[phd],5);
}
async function commentDepth(){
  const gate=fresh(), calls=[];
  const io={
    mcp__xiaohongshu_b__search_feeds:async()=>search('B'),
    mcp__xiaohongshu_b__get_feed_detail:async args=>{
      calls.push([args.limit,args.reply_limit]);
      assert.equal(args.click_more_replies,true);
      const list=Array.from({length:60},(_,i)=>({id:'root'+i,content:'测试长段落'.repeat(40),
        subComments:[{id:'sub'+i,content:'楼中楼'+i}]}));
      return response({data:{note:{noteId:note,desc:'长评论测试',interactInfo:{commentCount:120}},
        comments:{list}}});
    }
  };
  const ops=[];
  const client=bridge(phd,io,'',req=>{
    assert(Buffer.byteLength(JSON.stringify(req))<=18000);
    ops.push(req.op);
    return gate(req);
  });
  await client.search('公开样例');
  const detail=await client.detail(note,true);
  assert.equal(detail.status,'success');
  assert.deepEqual(calls,[[60,25]]);
  assert(ops.filter(op=>op==='xhs_chunk').length>1);
  assert.deepEqual(detail.payload.coverage,{top_level:60,replies:60,total:120,reported:120,complete:true});
  assert.equal(detail.payload.comments.at(-1).parent_id,'root59');
  const cached=await bridge(bank,io,'',gate).detail(note,'focused');
  assert.equal(cached.reused_depth,true);
  assert.equal(cached.delta.new.length,120);
  assert.equal((await client.status()).xhs_budget.used_by_instance.B,2);
}
async function main(){
  await commentDepth();
  for(const [task,primary,backup] of [[phd,'B','A'],[bank,'A','B']]){
    for(const kind of ['detail','search','verify','connect','double','wrong','unknown'])
      await native(task,primary,backup,kind);
  }
  if(process.argv.includes("--offline-reads")){
    await staleInventory();
    console.log("PASS synthetic read-only dual routes, affinity, timeouts, unknown and wrong note, no listener");
    return;
  }
  await local();
  await staleInventory();
  await contacts();
  console.log('PASS dual-MCP: both directions, per-instance handles, one retry, verification, unknown, cache, gaps, local HTTP');
}
main().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>rmSync(tmp,{recursive:true,force:true}));
