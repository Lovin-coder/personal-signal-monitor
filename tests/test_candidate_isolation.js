// Synthetic bridge exercise. The gate and archive use disposable local databases.
'use strict';
const {strict:assert}=require("node:assert");
const fs=require("node:fs"), path=require("node:path"),{spawnSync}=require("node:child_process");
const root=path.resolve(__dirname,"..");
const factory=eval(fs.readFileSync(path.join(root,"tools/retrieve.js"),"utf8"));
const parent=fs.mkdtempSync(path.join(require("node:os").tmpdir(),"psm-discover-"));
const bank="bank_and_cmb_internship",prep="interview_inbox",soe="state_owned_recruitment";
const code=[
 'import sys,json,pathlib',
 'sys.path[:0]=["src","tools"]',
 'from psm import retrieval,zhihu_quota',
 'import research',
 'zhihu_quota.fetch=lambda names:{k:dict(total=12,used=1,remaining=11) for k in names}',
 'q=json.load(sys.stdin); db=pathlib.Path(sys.argv[1])',
 'print(json.dumps(retrieval.dispatch(q,db) if sys.argv[2]=="rpc" else research.handle(q,db,lambda *_:1/0)))'
].join('\n');
const db=path.join(parent,"gate.sqlite3");
let sent=0,callback=0,mode="mixed",fail="";
const bad="https://example.org/post/123456789012345678",ok="https://example.org/good";
const feed='f'.repeat(24);
function rows(){
  sent++;
  return [{title:'REJECT_SENTINEL',url:bad,summary:'FORBIDDEN'},
    ...(mode==='all'?[]:[{title:'safe',url:ok,summary:'public'}]),
    ...(mode==='missing'?[{title:'gap',summary:'public snippet'},null]:[])];
}
const search=async()=>({structuredContent:{data:{items:rows()}}});
const io={
  web__run:async()=>({content:[{type:'text',text:rows().map(r=>r.title+' ('+r.url+')\n'+r.summary).join('\n'+'-'.repeat(40)+'\n')}]}),
  mcp__codex_apps__firecrawl_firecrawl_search:async()=>({structuredContent:{data:{web:rows()}}}),
  mcp__bailian_websearch__bailian_web_search:search,
  mcp__zhihu__global_search:search,mcp__zhihu__zhihu_search:search,
  mcp__xiaohongshu__search_feeds:async()=>({structuredContent:{feeds:[
     null,{id:'invalid',noteCard:{user:{}}},{id:feed,xsecToken:'SYNTHETIC_ONLY',noteCard:{user:{nickname:'example'},displayTitle:'usable'}}]}}),
  mcp__xiaohongshu__get_feed_detail:async()=>({structuredContent:{data:{note:{noteId:mode==='wrong'?'9'.repeat(24):feed,desc:'valid detail'},
   comments:{list:[null,{}, {id:'p',content:'root',subComments:[null,{}, {id:'a',content:'reply'}, {id:'a',content:'bad'}]},
    {id:'b',content:'next',subComments:[{id:'d',content:'orphan',parent_id:'z'}]},{id:'c',content:'valid root',subComments:'broken'}]}}}}),
 exec_command:async({cmd})=>{
   const req=Buffer.from(cmd.match(/FromBase64String\('([^']+)'\)/)[1],"base64").toString();
   assert(!/private-(access|name|fixture|error)/.test(req));
   const q=JSON.parse(req);
   if(fail==="stage"&&q.op==="_public_part"){fail="";return {exit_code:1,output:""}}
   const p=spawnSync("python",["-B","-X","utf8","-c",code,db,cmd.endsWith("retrieval rpc")?"rpc":"local"],
                    {input:req,encoding:"utf8",cwd:root,windowsHide:true});
   if(p.status!==0)throw Error(p.stderr.slice(-180));
   if(fail==="after"&&q.op==="end"){fail="";throw Error("interrupted after settlement")}
   return {exit_code:0,output:p.stdout};
 }
};
async function test(){
 const tasks=[soe,"high_match_job_scan","sichuan_talent_introduction",prep,bank,"winter_internship"];
 for(const [i,task] of tasks.entries()){
  const m=factory(task,io);
  for(const [provider,tool] of [["web","search"],["firecrawl","firecrawl_search"],["bailian","bailian_web_search"],["zhihu","global_search"],["zhihu","zhihu_search"]]){
   mode=['web','firecrawl'].includes(provider)?'mixed':'missing';
   const ask=m.researchFor("step1","sample"),n=sent;
   const req={op:"source",provider,tool,params:{query:task+" "+tool},onLive:()=>callback++};
   const out=await ask(req);
   if(i<3&&provider==='zhihu'){assert.equal(out.status,'skipped');assert.equal(sent,n);continue}
   assert.equal(out.status,"partial");assert.equal(out.total,mode==='mixed'?1:2);
   if(mode==='missing') assert(out.candidates.some(r=>r.missing.includes('url')&&r.title==='gap'));
   assert.doesNotMatch(JSON.stringify(out),/REJECT_SENTINEL|FORBIDDEN/);
   assert.equal((await ask(req)).status,"recorded");assert.equal(sent,n+1);
   const cache=await m.researchFor("step2","sample")(req);
   assert.equal(cache.status,'cache');assert.equal(cache.total,out.total);assert.equal(sent,n+1);
  }
  if(i<3)assert.equal((await m.call('xhs','search_feeds',{keyword:'mock'})).status,'skipped');
 }
 const m=factory(bank,io);
 mode='all';
 for(const provider of ['web','firecrawl','bailian']){
   const tool={web:"search",firecrawl:"firecrawl_search",bailian:"bailian_web_search"}[provider];
   const out=await m.researchFor('step4','sample')({op:'source',provider,tool,params:{query:"all"+tool},onLive:()=>callback++});
   assert.equal(out.status,"partial");assert.equal(out.total,0);assert.equal(out.gap,'incomplete_result');
 }
 assert.equal(callback,0);
 const a=await m.call("xhs","search_feeds",{keyword:'mock'},{wait:false});
 assert.equal(a.status,"partial");assert.equal(a.payload.items.length,1);
 const detail=await m.detail(feed,false,{wait:false});
 assert.equal(detail.status,"partial");assert.equal(detail.payload.coverage.complete,false);
 assert.deepEqual(detail.payload.comments.map(x=>x.id),['p','a','b','c']);
 assert.equal(detail.payload.comments[1].parent_id,'p');
 assert.equal(detail.payload.comments[1].text,'reply');
 assert.equal(detail.payload.coverage.complete,false);
 const check=spawnSync("python",["-B","-X","utf8","-c",[
 "import sqlite3,sys","db=sqlite3.connect(sys.argv[1])",
 "for table in ('circuits','outages'):assert not db.execute('select * from '+table).fetchall()",
 "for data, in db.execute('select data from cache union all select document from ev_versions'):assert 'FORBIDDEN' not in data and 'REJECT_SENTINEL' not in data",
 "assert not db.execute(\"select 1 from calls where status in ('unknown','running')\").fetchall()",
 "assert db.execute('select count(*) from receipt_counts where received=2 and accepted=1').fetchone()[0]==12"
 ].join("\n"),db],{encoding:'utf8',windowsHide:true});
 assert.equal(check.status,0,check.stderr);
 console.log('PASS mixed, missing, all rejected, cache, same-run, community denial and nested comments',sent);
}
test().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{
 for(const name of ["gate.sqlite3","gate.sqlite3-wal","gate.sqlite3-shm","gate.sqlite3-journal","periodic/"+bank+"/state.json"]){
   const p=path.join(parent,name);
   if(fs.existsSync(p))fs.unlinkSync(p);
 }
 for(const dir of [path.join(parent,"periodic",bank),path.join(parent,"periodic"),parent])
    if(fs.existsSync(dir)&&!fs.readdirSync(dir).length)fs.rmdirSync(dir);
});
