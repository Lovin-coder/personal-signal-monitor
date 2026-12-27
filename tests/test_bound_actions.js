// Original factory and real Python dispatch/receipt validation with disposable fixtures.
'use strict';
const {strict:assert}=require('node:assert');
const {spawnSync}=require('node:child_process');
const {join,resolve}=require('node:path');
const fs=require('node:fs');
const root=resolve(__dirname,'..');
const dir=fs.mkdtempSync(join(require('node:os').tmpdir(),'psm-bound-'));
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
const png='iVBORw0KGgoAAAANSUhEUgAAAAwAAAASCAIAAADgy6hbAAAAGUlEQVR4nGP8//8/AyHARFDFqKJRRVRWBADyDwMhZO3C6QAAAABJRU5ErkJggg==';
const source='https://example.org/notice.pdf', target='https://example.org/jobs';
let author=0,requests=0,visits=0;
const invoke=()=>async (tool,args)=>{
  const userId='e'.repeat(24);
  if(tool==='search_feeds'){
    visits++;
    return {structuredContent:{feeds:[{id:'a'.repeat(24),xsecToken:'SYNTHETIC_HANDLE',noteCard:{
       displayTitle:'模拟活动',user:{userId,nickname:'公开作者',xsecToken:'AUTHOR_HANDLE'}}}]}};
  }
  assert.equal(tool,'user_profile');assert.equal(args.tab,'note');
  assert.equal(args.xsec_token,'AUTHOR_HANDLE');
  author++;
  return {structuredContent:{data:{basicInfo:{nickname:'PRIVATE_PROFILE_FIELD'},hasMore:true,feeds:[
    {id:'b'.repeat(24),noteCard:{user:{userId},displayTitle:'后续',desc:'公告'.repeat(450)+'公开结论'}},
    {id:'c'.repeat(24),noteCard:{user:{userId:'9'.repeat(24)},displayTitle:'foreignAuthor'}}]}}};
};
const io={
  web__run:async q=>{
    requests++;
    if(q.screenshot){
      assert.equal(q.screenshot[0].pageno,1);
      return {content:[{type:'image',data:png,mimeType:'image/png'}]};
    }
    const url=q.click?target:source;
    return {structuredContent:{ref_id:'turn0view1',links:[{id:3,url:target},{id:4,url:'https://zhihu.com/1'}]},
      content:[{type:'text',text:'附件 ('+url+')\n'+(q.find?'仅包含命中片段':'报名日期')}]};
  },
  mcp__codex_apps__firecrawl_firecrawl_credit_usage:async()=>({structuredContent:{data:{remainingCredits:2}}}),
  mcp__codex_apps__firecrawl_firecrawl_scrape:async args=>{
    requests++;
    assert.equal(args.pdfOptions.maxPages,1);assert.equal(args.redactPII,true);
    assert(!args.document&&!args.filePath);
    return {structuredContent:{data:{markdown:'岗位'.repeat(800)+'末尾条件',metadata:{title:'岗位表',numPages:2}}}};
  },
  exec_command:async({cmd})=>{
    const q=JSON.parse(Buffer.from(cmd.match(/FromBase64String\('([^']+)'\)/)[1],'base64'));
    assert(!JSON.stringify(q).includes('AUTHOR_HANDLE'));
    const result=cmd.endsWith('xhs_session.cjs')?
      await run(q,{xiaohongshu:'fixture'},invoke,x=>send("rpc",x),null,x=>send("local",x)):
      send(cmd.endsWith('retrieval rpc')?'rpc':'local',q);
    return {exit_code:0,output:JSON.stringify(result)};
  }
};
async function test(){
  const m=factory(tasks[1],io),ask=m.researchFor('cycle','a');
  const profile={op:'profile',value:'公开',index:0};
  assert.equal((await ask(profile)).status,'skipped');
  const business=factory(tasks[2],io).researchFor('cycle','b');
  const p=await business(profile);
  assert.equal(p.tool,'user_profile');assert.equal(p.status,'partial');
  assert.equal(p.candidates.length,1);assert.equal(p.parent.note,"a".repeat(24));
  const item=await business({op:'excerpt',id:p.id,key:p.candidates[0].key,hint:'结论'});
  assert((await business({op:'verify',id:p.id,...item.excerpts[0]})).proof.quote.includes('公开结论'));
  await business(profile);
  assert.deepEqual([author,visits],[1,1]);
  for(const word of ['PRIVATE_PROFILE_FIELD','foreignAuthor','SYNTHETIC_HANDLE','AUTHOR_HANDLE','e'.repeat(24)])
    assert(!fs.readFileSync(db).includes(word));
  const first=await ask({op:'source',provider:'web',tool:'open',params:{open:[{ref_id:source}]}});
  const id=first.id;
  assert.deepEqual(first.documents[0].links,[{id:3,url:target}]);
  const match=await ask({op:'web_find',id,pattern:'片段'});
  assert.equal(match.status,'partial');
  assert.equal(match.documents[0].coverage.fragment,true);
  assert.equal((await ask({op:'web_click',id,link:4})).status,'blocked');
  const clicked=await ask({op:'web_click',id,link:3});
  assert.equal(clicked.documents[0].url,target);assert.equal(clicked.parent.id,id);
  const page={op:'pdf_page',id,page:1,publicPage:true};
  assert.equal((await ask({...page,publicPage:false})).status,'blocked');
  const shot=await ask(page);
  assert.equal(shot.documents[0].coverage.visual_only,true);
  assert(!JSON.stringify(shot).includes('iVBOR'));
  assert.equal((await ask(page)).status,'recorded');
  const read={op:'image',id:shot.id,key:shot.documents[0].key};
  const image=await factory(tasks[1],io).researchFor('cycle','a')(read);
  assert.equal(image.coverage.page,1);assert.equal(image.coverage.width,12);
  assert(image.image_url.startsWith('data:image/png;base64,iVBOR'));
  await assert.rejects(m.researchFor('cycle','foreign')(read));
  const doc={op:'document',value:'https://example.org/table.pdf'};
  assert.equal((await ask(doc)).reason,'credit_unconfirmed');
  await m.call('firecrawl','firecrawl_credit_usage',{});
  const parsed=await ask(doc);
  assert.equal(parsed.status,'partial');assert.equal(parsed.documents[0].coverage.total_pages,2);
  const ex=await ask({op:'excerpt',id:parsed.id,key:parsed.documents[0].key,hint:'末尾'});
  assert((await ask({op:'verify',id:parsed.id,...ex.excerpts[0]})).proof.quote.includes('末尾条件'));
  assert.equal(requests,5);
  console.log('PASS scoped profile, Web find/click, PDF pixels, remote document, scope and limits');
}
test().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{
  assert(resolve(dir).startsWith(join(resolve(require('node:os').tmpdir()),'psm-bound-')));
  fs.rmSync(dir,{recursive:true,force:true});
});
