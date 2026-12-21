// Offline integration test. Use only synthetic tool outputs and a disposable database.
const {strict: assert}=require('node:assert');
const {readFileSync,mkdtempSync,rmSync}=require('node:fs');
const {join,resolve}=require('node:path');
const {tmpdir}=require('node:os');
const {spawnSync}=require('node:child_process');
const base=resolve(__dirname,'..');
const factory=eval(readFileSync(join(base,'tools','retrieve.js'),'utf8'));
const temp=mkdtempSync(join(tmpdir(),'psm-jstest-'));
const db=join(temp,'calls.sqlite3');
const rpc=async ({cmd})=>{
  const enc=cmd.match(/FromBase64String\('([A-Za-z0-9+/=]+)'\)/)[1];
  const input=Buffer.from(enc,'base64').toString();
  assert(!input.includes('ephemeral-handle'));
  const r=spawnSync('python',['-B','-X','utf8','-c',[
    "import sys",
    "sys.path.insert(0,'src')",
    "from psm import retrieval, zhihu_quota",
    "zhihu_quota.fetch=lambda names:{k:dict(total=10,used=0,remaining=10) for k in names}",
    "sys.exit(retrieval.main(['--db',sys.argv[1],'rpc']))"
  ].join('\n'),db],{input,encoding:'utf8',cwd:base});
  return {exit_code:r.status,output:r.stdout};
};
const packet=d=>({content:[{type:'text',text:JSON.stringify(d)}]});
async function test(){
  let attempts=0,web=0;
  const id='6b0000000000000000000001';
  const io={exec_command:rpc,
    mcp__xiaohongshu__search_feeds:async args=>{
      attempts++;
      if(args.keyword==='验证')return {isError:true,content:[{type:'text',text:'请完成安全验证'}]};
      return packet({feeds:[{id,xsecToken:'ephemeral-handle',noteCard:{user:{nickname:'团队'},displayTitle:'岗位'}}]});
    },
    mcp__xiaohongshu__get_feed_detail:async args=>{
      attempts++;
      assert.equal(args.xsec_token,'ephemeral-handle');
      return packet({data:{note:{noteId:id,title:'岗位',desc:'说明',interactInfo:{commentCount:2}},
        comments:{list:[{id:'a1',content:'还招吗',subComments:[{id:'a2',content:'仍然有名额'}]}]}}});
    },
    web__run:async()=>{web++;return '公开来源 (https://example.org/post)\n文档摘要'},
    mcp__codex_apps__firecrawl_firecrawl_scrape:async()=>packet({data:{markdown:'活动',metadata:{creditsUsed:2}}})};
  const a=factory('winter_internship',io),b=factory('bank_and_cmb_internship',io);
  const search=await a.search('成都  实习');
  assert.equal(search.status,'success');
  assert(!JSON.stringify(search).includes('ephemeral-handle'));
  assert.equal((await b.search('成都 实习')).status,'cache');
  const d=await a.detail(id,true);
  assert.equal(d.payload.comments[1].parent_id,'a1');
  assert.deepEqual((await b.detail(id,true)).delta.new,['a1','a2']);
  assert.deepEqual((await b.detail(id,true)).delta.new,[]);
  assert.equal(attempts,2);
  const notice=factory('sichuan_talent_introduction',io);
  const skip={status:'skipped',reason:'provider_disabled'};
  assert.deepEqual(await notice.search('成都 实习',{},'招聘公告'),skip);
  assert.deepEqual(await notice.detail(id,true),skip);
  assert.deepEqual(await notice.call("zhihu","zhihu_search",{query:"示例"}),skip);
  assert.equal(attempts,2);
  assert.equal(web,0);
  assert.deepEqual((await notice.status()).outages,[]);
  const air = factory("hainan666",io);
  assert.equal((await air.search("示例",{},"后备")).reason,"announcement_gap_required");
  assert.equal((await factory("hainan666",io,"rules").search("成都 实习")).status,"cache");
  io.mcp__zhihu__zhihu_search=async()=>packet({data:{items:[
    {title:"模拟放票线索",url:"https://example.org/air"}
  ]}});
  const airZhihu=await air.call("zhihu","zhihu_search",{query:"海航模拟查询"});
  assert.equal(airZhihu.status,"success");
  assert.equal(airZhihu.payload.items[0].title,"模拟放票线索");
  delete io.mcp__zhihu__zhihu_search;
  assert.equal(web,0);
  const fallback=await b.search('验证',{},'招聘公告');
  assert.equal(fallback.status,'verification');
  assert.equal(fallback.manual,false);
  assert(fallback.retry_at);
  assert.equal(fallback.fallback.status,'success');
  const again=await a.search('不同关键词',{},'招聘公告');
  assert.equal(again.status,'blocked');
  assert.equal(again.fallback.status,'cache');
  assert.equal(attempts,3);
  assert.equal(web,1);
  const fc=await a.call("firecrawl","firecrawl_scrape",{url:'https://example.org'});
  assert.equal(fc.units,2);
  assert.equal(fc.unit,'credits');
  assert.equal((await a.credit(fc.id,'活动/2027/首次')).credited,true);
  assert.equal((await b.call("firecrawl","firecrawl_scrape",{url:'https://example.org'})).status,'cache');
  const unavailable = await b.call("zhihu","zhihu_search",{query:"示例"},{cacheOnly:true});
  assert.equal(unavailable.status,"blocked");
  assert.equal((await b.status()).outages.length,1);
  const missing = await a.call("zhihu","zhihu_search",{query:"示例"});
  assert.equal(missing.reason,"tool_unavailable");
  const faults = (await b.status()).outages;
  assert.deepEqual(faults.map(e=>e.provider).sort(),["xhs","zhihu"]);
  assert.equal(faults.find(e=>e.provider==="zhihu").reason,"tool_unavailable");
  io.mcp__zhihu__zhihu_search=async()=>({isError:true,content:[{type:"text",
    text:JSON.stringify({error_code:'30001',error_kind:'restricted',message:'例行限频'})}]});
  const temporary = await a.call("zhihu","zhihu_search",{query:"示例"});
  assert.equal(temporary.status,"restricted");
  assert.equal(temporary.manual,false);
  assert.equal(temporary.error_code,"30001");
  const readErrors=async()=>{
    const check=await rpc({cmd:"FromBase64String('"+Buffer.from('{"op":"errors"}').toString("base64")+"')"});
    assert.equal(check.exit_code,0);
    return JSON.parse(check.output);
  };
  assert.equal((await readErrors())[0].error_code,'30001');
  io.mcp__bailian_websearch__bailian_web_search=async()=>({isError:true,content:[{type:"text",text:"登录已过期，请先登录"}]});
  const expired = await a.call("bailian","bailian_web_search",{query:"示例"});
  assert.equal(expired.status,"login");
  assert.equal(expired.manual,true);
  // Exercise real JS -> CLI routing with no network or persistent user data.
  for(const task of ['public_search_manual','phd_admissions']){
    const manual=factory(task,io);
    const query={search_query:[{q:'公开公告 '+task}]};
    assert.equal((await manual.call('web','search',query)).status,'success');
    assert.equal((await manual.call('web','search',query)).status,'cache');
    assert.equal((await manual.call('web','open',{open:[{ref_id:'https://example.org/'+task}]})).status,'success');
    const result=await manual.search('另一个关键词',{},'公告补查 '+task);
    assert.equal(result.status,'blocked');
    assert.equal(result.fallback.status,'success');
    assert.equal((await manual.policy()).xhs_primary,'B');
    assert.equal((await manual.call('zhihu','zhihu_search',{query:'海航模拟查询'})).status,'cache');
    assert.equal((await manual.call('bailian','bailian_web_search',{query:'示例'})).reason,'login');
    assert.equal((await manual.call('firecrawl','firecrawl_scrape',{url:'https://example.org'})).status,'cache');
    await assert.rejects(manual.call('web','no_such_tool'),/未知服务或工具/);
    await assert.rejects(manual.call('web','open',{cookie:'private'}),/请求校验失败/);
  }
  assert.equal(web,7);
  await assert.rejects(factory('unknown',io).call('web','search'),/未知任务/);
  const offline=factory('public_search_manual',{exec_command:async()=>({exit_code:1,output:'private'})});
  await assert.rejects(offline.status(),/gate unavailable/);
  console.log('PASS: search, shared cache, reply cursor, verification, alternate source, credits');
}
test().finally(()=>{
  assert(resolve(temp).startsWith(join(resolve(tmpdir()),'psm-jstest-')));
  rmSync(temp,{recursive:true,force:true});
}).catch(e=>{console.error(e);process.exitCode=1});
