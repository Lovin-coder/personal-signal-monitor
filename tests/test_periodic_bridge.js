// Original factory and real Python dispatch/receipt validation with disposable fixtures.
'use strict';
const {strict:assert}=require('node:assert');
const {spawnSync}=require('node:child_process');
const {join,resolve}=require('node:path');
const fs=require('node:fs');
const root=resolve(__dirname,'..');
const dir=fs.mkdtempSync(join(require('node:os').tmpdir(),'psm-periodic-'));
const factory=eval(fs.readFileSync(join(root,'tools/retrieve.js'),'utf8'));
const {run}=require(join(root,'tools/xhs_session.cjs'));
const tasks=['state_owned_recruitment','high_match_job_scan','bank_and_cmb_internship','winter_internship','interview_inbox'];
const db=join(dir,'gateway.db');
const code=[
 'import sys,json,pathlib',
 'sys.path[:0]=["src","tools"]',
 'import research',
 'from psm import retrieval',
 'x=json.load(sys.stdin); db=pathlib.Path(sys.argv[1])',
 'print(json.dumps(retrieval.dispatch(x,db) if sys.argv[2]=="rpc" else research.handle(x,db,lambda *_:1/0)))'
].join('\n');
function send(method,q){
  const p=spawnSync('python',['-B','-X','utf8','-c',code,db,method],
    {input:JSON.stringify(q),cwd:root,encoding:'utf8',windowsHide:true});
  if(p.status!==0)throw Error(p.stderr.slice(-190));
  return JSON.parse(p.stdout);
}
let external=0, read=0, screen=0, note, keyword, origin;
const body='公开内容'.repeat(920)+'资格调整为硕士；详见办理说明。';
const vault=q=>{
  if(q.op==='save'){origin=q.call;return {recorded:true}}
  if(q.op==='lookup'&&q.instance==='A'&&origin)return {version:1,origin};
  if(q.op==='read'&&q.instance==='A')return {token:'SYNTHETIC_HANDLE'};
};
const invoke=()=>async (tool,q)=>{
  if(tool==='search_feeds'){
    screen++;
    return {structuredContent:{feeds:[{id:note,xsecToken:'SYNTHETIC_HANDLE',noteCard:{displayTitle:keyword,user:{nickname:'样本'}}}]}};
  }
  assert.equal(q.xsec_token,'SYNTHETIC_HANDLE');
  read++;
  return {structuredContent:{data:{note:{noteId:note,title:'模拟原帖',desc:'发布者确认',interactInfo:{commentCount:2}},
    comments:{list:[{id:'p',content:'适用范围',subComments:[{id:'r',content:'同岗新回复'}]}]}}}};
};
const io={
  web__run:async q=>{
    external++;
    const open=q.open?.[0];
    return {content:[{type:'text',text:'模拟公告 ('+(open?open.ref_id:'https://example.org/lead')+')\n'+(open?body:'候选')}]};
  },
  mcp__codex_apps__firecrawl_firecrawl_scrape:async q=>{
    external++;
    return {structuredContent:{data:{markdown:'可回查的附件',metadata:{title:'材料'}}}};
  },
  exec_command:async({cmd})=>{
    const q=JSON.parse(Buffer.from(cmd.match(/FromBase64String\('([^']+)'\)/)[1],'base64'));
    if(JSON.stringify(q).includes('SYNTHETIC_HANDLE'))throw Error('untrusted transport');
    let result;
    if(cmd.endsWith('xhs_session.cjs')){
      result=await run(q,{xiaohongshu:'fixture'},invoke,x=>send("rpc",x),vault,x=>send("local",x));
    }else result=send(cmd.endsWith('retrieval rpc')?'rpc':'local',q);
    return {exit_code:0,output:JSON.stringify(result)};
  }
};
async function test(){
  for(const [i,task] of tasks.entries()){
    const m=factory(task,io), ask=m.researchFor('cycle1','n1');
    const url='https://example.org/notices/'+i;
    const request={op:'source',provider:'web',tool:'open',params:{open:[{ref_id:url}]}};
    let original;
    const result=await ask({...request,onLive:r=>original=r.content[0].text});
    assert.equal(result.status,"success");
    assert.equal(result.comparison.state,"first");
    assert(!result.payload);
    const key=result.documents[0].key;
    const snippet=(await ask({op:"excerpt",id:result.id,key,hint:'资格调整'})).excerpts[0];
    const ref=(await ask({op:'verify',id:result.id,...snippet})).proof;
    assert(original.normalize("NFKC").includes(ref.quote));
    assert.equal((await ask(request)).status,"recorded");
    await assert.rejects(m.researchFor("cycle1","n2")({op:"page",id:result.id}));
    if(i<2){
      assert.equal((await ask({op:'search',value:'模拟'})).status,'skipped');
      const list=await ask({op:'source',provider:'web',tool:'search',params:{search_query:[{q:'示例'+i}]}});
      assert(list.candidates.length===1&&!list.documents);
      assert.equal(list.comparison.state,'discovery');
    }else{
      note=String(i).repeat(24);keyword="公开招考"+i;origin=null;
      const list=await ask({op:'search',value:keyword});
      assert.equal(list.candidates[0].id,note);
      const doc=await ask({op:'detail',value:note,level:'deep'});
      assert.equal(doc.status,"success");
      const cite=(await ask({op:'excerpt',id:doc.id,key:doc.documents[0].key,hint:'同岗新回复'})).excerpts[0];
      const proof=(await ask({op:'verify',id:doc.id,ref:cite.ref,quote:cite.quote})).proof;
      assert.equal(proof.parent_id,"p");
      assert.equal((await ask({op:'detail',value:note,level:'deep'})).status,'recorded');
      if(i<4) assert(doc.post?.ticket);
    }
  }
  const ask=factory(tasks[1],io).researchFor('cycle2','n3');
  const extra=await ask({op:'source',provider:'firecrawl',tool:'firecrawl_scrape',params:{url:'https://example.org/more'}});
  assert.equal(extra.documents.length,1);
  assert.deepEqual([external,screen,read],[8,3,3]);
  assert(!fs.readFileSync(db).includes("SYNTHETIC_HANDLE"));
  console.log('PASS five bindings, 8 mock web + 6 community, repeated receipt, parent reply, no raw handles');
}
test().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{
  assert(resolve(dir).startsWith(join(resolve(require('node:os').tmpdir()),'psm-periodic-')));
  fs.rmSync(dir,{recursive:true,force:true});
});
