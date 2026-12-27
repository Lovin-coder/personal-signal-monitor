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
let count=0,live=0,source="batch",fail="";
const db=path.join(parent,"gate.sqlite3");
const fixture=async()=>{
  count++;
  if(source==="error")return {isError:true,structuredContent:{error_code:"429",message:"private-error"}};
  if(source==="empty")return {structuredContent:{data:{items:[]}}};
  if(source==="bailian")return {structuredContent:{pages:[
    {title:"模拟来源",url:"https://example.org/a?utm_source=abc",snippet:"公开摘要"},
    {title:"禁用来源",url:"https://www.zhihu.com/question/1",snippet:"不可回查"}]}};
  return {structuredContent:{data:{items:Array.from({length:14},(_,i)=>({
    title:"候选"+i,url:"https://example.org/notice/"+i,summary:"摘要"+i,
    content_text:i===0?"正文开头"+"完整证据".repeat(2300)+"尾部时限":i===13?"独立确认":null,
    create_time:1704067200123,edit_time:"2031-07-01",author:{name:"private-name"},
    token:"private-access",author_avatar:"private-fixture"
  }))},metadata:{pointsUsed:4}}};
};
const io={
 mcp__zhihu__global_search:fixture,mcp__zhihu__zhihu_search:fixture,mcp__bailian_websearch__bailian_web_search:fixture,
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
const run="cycle-20310101-1000";
const call=(m,q)=>m.call("zhihu","global_search",{query:q},{onLive:()=>live++});
async function test(){
 const folder=path.join(parent,"periodic",bank);
 fs.mkdirSync(folder,{recursive:true});
 fs.writeFileSync(path.join(folder,"state.json"),JSON.stringify({mode:"trial",task:bank,current:{phase:"collect",run}}));
 const m=factory(bank,io);
 const one=await call(m,"公开试题");
 assert.equal(one.payload.items.length,14);
 assert.equal(one.payload.items[0].summary,"摘要0");
 assert.equal(one.units,4);assert.equal(one.unit,"points");
 assert.equal(one.evidence.total,14);
 assert.equal(one.evidence.candidates.length,6);
 const ask=m.researchFor(one.capture_scope.run,one.capture_scope.subject);
 const candidate=one.evidence.candidates[0];
 assert.equal(candidate.level,"returned_text");assert.equal(candidate.date_kind,"created");
 const ref=(await ask({op:"excerpt",id:one.id,key:candidate.key,hint:"尾部时限"})).excerpts[0];
 assert((await ask({op:"verify",id:one.id,...ref})).proof.quote.endsWith("尾部时限"));
 const last=await ask({op:"page",id:one.id,page:3});
 assert.equal(last.candidates.length,2);
 const restart=await call(factory(bank,io),"公开试题");
 assert.equal(restart.status,"recorded");assert.equal(restart.evidence.total,14);
 assert.deepEqual([count,live],[1,1]);
 const other=factory(prep,io).researchFor("run1","separate");
 const cached=await other({op:"source",provider:"zhihu",tool:"global_search",params:{query:"公开试题"}});
 assert.equal(cached.gap,"no_saved_text");assert.equal(count,1);
 source="bailian";
 const so=factory(soe,io).researchFor("run1","notice");
 const req={op:"source",provider:"bailian",tool:"bailian_web_search",params:{query:"公告"}};
 const out=await so(req);
 assert.equal(out.total,1);assert.equal(out.status,"partial");
 assert.equal(out.candidates[0].level,"summary_only");
 assert(!out.payload);
 assert.equal((await so({...req,provider:"zhihu",tool:"global_search"})).status,"skipped");
 source="empty";
 const z={op:"source",provider:"zhihu",tool:"zhihu_search",params:{query:"空结果"}};
 assert.equal((await other(z)).gap,"empty_search");
 fail="after";
 const lost={...z,params:{query:"中断的请求"}};
 await assert.rejects(other(lost));
 const sent=count;
 assert.equal((await other(lost)).status,"recorded");assert.equal(count,sent);
 source="error";
 const err=await other({...z,params:{query:"受限"}});
 assert.equal(err.error_code,"429");
 source="bailian";fail="stage";
 const disk={...req,params:{query:"保存失败"}};
 await assert.rejects(so(disk));
 const before=count;
 assert.equal((await so(disk)).reason,"unresolved_request");assert.equal(count,before);
 assert.equal((await so({op:"context"})).step,"RECONCILE");
 const bytes=fs.readFileSync(db);
 for(const s of ["private-access","private-fixture","private-name","private-error","不可回查"])assert(!bytes.includes(s));
 console.log("PASS: transparent scheduled m.call, scoped discovery, exact tail, pagination, no duplicate dispatch, safe failure");
}
test().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{
 for(const name of ["gate.sqlite3","gate.sqlite3-wal","gate.sqlite3-shm","gate.sqlite3-journal","periodic/"+bank+"/state.json"]){
   const p=path.join(parent,name);
   if(fs.existsSync(p))fs.unlinkSync(p);
 }
 for(const dir of [path.join(parent,"periodic",bank),path.join(parent,"periodic"),parent])
    if(fs.existsSync(dir)&&!fs.readdirSync(dir).length)fs.rmdirSync(dir);
});
