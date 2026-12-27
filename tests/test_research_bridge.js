// Isolated copy of the public bridge. Fixtures replace only transports and the private handle store.
'use strict';
const {strict:assert}=require('node:assert');
const {spawnSync}=require('node:child_process');
const {mkdtempSync,cpSync,copyFileSync,mkdirSync,readFileSync,writeFileSync,rmSync}=require('node:fs');
const {tmpdir}=require('node:os');
const {resolve,join}=require('node:path');
const root=resolve(__dirname,'..');
const tmp=mkdtempSync(join(tmpdir(),'psm-research-test-'));
const project=join(tmp,'personal-signal-monitor'),tools=join(project,'tools');

async function test(){
  mkdirSync(tools,{recursive:true});
  cpSync(join(root,'src'),join(project,'src'),{recursive:true,filter:path=>!path.includes('__pycache__')});
  copyFileSync(join(root,'run_psm.py'),join(project,'run_psm.py'));
  for(const f of ['research.py','research_ops.py','retrieve.js','xhs_session.cjs'])
    copyFileSync(join(root,'tools',f),join(tools,f));
  writeFileSync(join(tools,'search_mcp_call.py'),'def available(provider): return True\n');
  writeFileSync(join(tools,'search_mcp.py'),[
    'def live(provider,tool,params,task,preserve=False):',
    '    assert preserve and task=="high_match_job_scan"',
    '    return dict(items=[dict(title="公告"+str(i),url="https://example.org/"+str(i),summary="正文"*5000+"末段更正") for i in range(8)])'
  ].join('\n'));
  const factory=eval(readFileSync(join(tools,'retrieve.js'),'utf8'));
  const {run}=require(join(tools,'xhs_session.cjs'));
  const id='21'.repeat(12), token='NEVER_PERSIST_HANDLE';
  let origin, upstream=0;
  const vault=q=>{
    if(q.op==='save'){origin=q.call;return {recorded:true}}
    if(q.op==='lookup'&&q.instance==='A'&&origin)return {version:1,origin};
    if(q.op==='read'&&q.instance==='A')return {token};
    return null;
  };
  const invoke=()=>async (t,a)=>{
    upstream++;
    if(t==='search_feeds')return {structuredContent:{feeds:[{id,xsecToken:token,
      noteCard:{displayTitle:'公开岗位',user:{nickname:'样本'}}}]}};
    assert.equal(t,'get_feed_detail');
    assert.equal(a.xsec_token,token);
    return {structuredContent:{data:{note:{noteId:id,title:'岗位',desc:'原文'.repeat(1200),
      interactInfo:{commentCount:2}},comments:{list:[{id:'r',content:'问题',subComments:[
        {id:'z',content:'答复'.repeat(upstream===2?500:10)+'末段补充'}]}]}}}};
  };
  const io={exec_command:async({cmd})=>{
    if(cmd.endsWith('xhs_session.cjs')){
      const packet=JSON.parse(Buffer.from(cmd.match(/FromBase64String\('([^']+)'\)/)[1],'base64'));
      const out=await run(packet,{xiaohongshu:'fake'},invoke,undefined,vault);
      return {exit_code:0,output:JSON.stringify(out)};
    }
    assert(cmd.endsWith('personal-signal-monitor/tools/research.py'));
    // Exercise the Windows command and UTF-8 pipe. Use local Python with mock-only modules.
    const p=spawnSync('pwsh',['-NoProfile','-Command',cmd.replace('& $psmSearchPython','python')],
      {cwd:tmp,encoding:'utf8',windowsHide:true});
    assert.equal(p.status,0,p.stderr+p.stdout);
    return {exit_code:p.status,output:p.stdout};
  }};
  const web=factory('high_match_job_scan',io);
  const first=await web.research({op:'find',value:'招聘公告'});
  assert.equal(first.candidates.length,6);
  const scoped=web.researchFor('cycle-01','job-123');
  const entry=await scoped({op:'tavily',value:'官方招聘'});
  assert.equal(entry.comparison.state,'discovery');
  const restart=factory('high_match_job_scan',io).researchFor('cycle-01','job-123');
  assert.equal((await restart({op:'context'})).receipts[0].id,entry.id);
  assert.equal((await restart({op:'tavily',value:'官方招聘'})).status,'recorded');
  assert.equal((await web.researchFor('cycle-01','job-124')({op:'context'})).total,0);
  const second=await web.research({op:'page',id:first.id,page:2});
  assert.equal(second.candidates.length,2);
  assert.equal((await web.research({op:'search',value:'公告'})).status,'skipped');
  assert.equal(upstream,0);
  const bank=factory('bank_and_cmb_internship',io);
  const list=await bank.research({op:'search',value:'模拟岗位'});
  assert.equal(list.candidates[0].id,id);
  assert(!list.payload);
  const detail=await bank.research({op:'detail',value:id,level:'deep'});
  assert.equal(detail.instance,'A');
  assert.deepEqual(detail.delta.new,['r','z']);
  const d=await bank.research({op:'excerpt',id:detail.id,key:detail.documents[0].key,hint:'末段补充'});
  assert.equal(d.excerpts[0].parent,'r');
  const proof=await bank.research({op:'verify',id:detail.id,ref:d.excerpts[0].ref,quote:d.excerpts[0].quote});
  assert(proof.proof.quote.endsWith('末段补充'));
  // The first legacy comment view was clipped, so it must not qualify for depth reuse.
  assert.equal(detail.status,'partial');
  const complete=await bank.research({op:'detail',value:id,level:'standard'});
  assert.equal(complete.status,'success');
  const reused=await bank.research({op:'detail',value:id});
  assert.equal(reused.status,'cache');
  assert.equal(reused.reused_depth,true);
  assert.equal(reused.documents[0].key,complete.documents[0].key);
  assert.equal(upstream,3);
  const next=bank.researchFor('cycle-02','case-2');
  const scopedList=await next({op:'search',value:'补充检索'});
  assert.equal(scopedList.comparison.state,'discovery');
  assert.equal((await next({op:'context'})).receipts[0].id,scopedList.id);
  assert.equal((await next({op:'search',value:'补充检索'})).status,'recorded');
  assert.equal(upstream,4);
  assert.throws(()=>factory('phd_admissions',io).researchFor('cycle-02','case-2'));
  assert(!readFileSync(join(project,'runtime','retrieval.sqlite3')).includes(token));
  await assert.rejects(factory('phd_admissions',io).research({op:'search',value:'测试'}));
  const ops=spawnSync('python',['-B','-X','utf8',join(tools,'research_ops.py'),'--task','high_match_job_scan','--event'],
    {input:JSON.stringify({owner:'idle',phase:'claimed',pending:false,unmerged:false,manual_stop:false}),encoding:'utf8'});
  assert.equal(ops.status,0,ops.stderr+ops.stdout);
  assert(JSON.parse(ops.stdout).advice.includes('CHECK_EMPTY_LEASE'));
  console.log('PASS: research bridge, task policy, paging, XHS capture and exact reply, read-only ops');
}
test().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{
  assert(resolve(tmp).startsWith(join(resolve(tmpdir()),'psm-research-test-')));
  rmSync(tmp,{recursive:true,force:true});
});
