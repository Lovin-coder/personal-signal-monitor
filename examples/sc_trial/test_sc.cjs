const fs=require('node:fs'), assert=require('node:assert/strict'), path=require('node:path');
const factory=eval(fs.readFileSync(path.join(__dirname,"../../tools/retrieve.js"),"utf8"));
const wrapper=eval(fs.readFileSync(path.join(__dirname,"sc.js"),"utf8"));
const run="sc37-20300101-0915";
let web=0,gateway=0,operations=[];
const host={
 async web__run(q){
   web++;
   return {content:[{type:"text",text:"模拟标题 (https://example.org/s)\n模拟正文"}]};
 },
 async exec_command({cmd}){
   const q=JSON.parse(Buffer.from(cmd.match(/FromBase64String\('([a-zA-Z0-9+/=]+)'\)/)[1],'base64').toString('utf8'));
   const suffix=cmd.split("personal-signal-monitor/examples/sc_trial/trial.py ")[1];
   assert(suffix);
   const [kind,slot]=suffix.split(" ");
   assert.equal(slot,run);
   if(kind==="research"){
     assert.equal(q.task,"sichuan_talent_introduction");
     assert.equal(q.scope.subject,"notice1");
     assert.equal(q.scope.run,run);
     operations.push(q.op);
     return {exit_code:0,output:JSON.stringify({status:"success"})}
   }
   assert.equal(kind,"compat");
   gateway++;
   return {exit_code:0,output:JSON.stringify(q.op==="begin"?{id:"f".repeat(32),status:"running"}:{id:q.id,status:q.status})};
 }
};
async function offlineTrial(){
 const responses=require("node:readline").createInterface({input:process.stdin})[Symbol.asyncIterator]();
 let sent=0;
 const body="公开岗位说明".repeat(1200)+"末尾补充";
 const io={
   async exec_command({cmd}){
     const kind=cmd.split("personal-signal-monitor/examples/sc_trial/trial.py ")[1];
     const q=JSON.parse(Buffer.from(cmd.match(/FromBase64String\('([^']+)'\)/)[1],"base64"));
     assert.equal(kind.split(" ")[1],run);
     console.log(JSON.stringify([kind.split(" ")[0],q]));
     return {exit_code:0,output:(await responses.next()).value};
   },
   async web__run(q){
     sent++;
     if(q.search_query)return {content:[{type:'text',text:'bad (https://example.org/123456789012345678)\nHIDDEN\n'+'-'.repeat(36)+'\nGood (https://example.org/ok)\nsafe'}]};
     if(q.screenshot)return {content:[{type:"image",data:"iVBORw0KGgoAAAANSUhEUgAAAAwAAAASCAIAAADgy6hbAAAAGUlEQVR4nGP8//8/AyHARFDFqKJRRVRWBADyDwMhZO3C6QAAAABJRU5ErkJggg==",mimeType:"image/png"}]};
     const url=q.click?"https://example.org/detail":"https://example.org/main.pdf";
     return {content:[{type:"text",text:"公告 ("+url+")\n"+body+" 【2†原件】(https://example.org/detail)"}]};
   },
   async mcp__codex_apps__firecrawl_firecrawl_credit_usage(){return {structuredContent:{remainingCredits:4}}},
   async mcp__codex_apps__firecrawl_firecrawl_search(){
     sent++;
     return {structuredContent:{data:{web:[{title:"bad",url:"https://example.org/123456789012345678",snippet:"HIDDEN"},
       {title:"good",url:"https://example.org/ok",snippet:"safe"}]}}};
   },
   async mcp__codex_apps__firecrawl_firecrawl_scrape(){
     sent++;
     return {structuredContent:{data:{markdown:body,metadata:{title:"材料"}}}};
   }
 };
 const m=wrapper(factory,run,io), ask=m.researchFor(run,"notice");
 const source={op:"source",provider:"web",tool:"open",params:{open:[{ref_id:"https://example.org/main.pdf"}]}};
 const result=await ask(source);
 assert.equal(result.same_response.matched,true);
 assert.equal((await ask(source)).status,"recorded");
 const fc=await m.call("firecrawl","firecrawl_scrape",{url:"https://example.org/attach"});
 assert.equal(fc.same_response.matched,true);
 assert.equal(fc.capture_scope.run,run);
 assert.equal(fc.evidence.documents.length,1);
 const id=result.id;
 assert.equal((await ask({op:"web_find",id,pattern:"岗位"})).status,"partial");
 assert.equal((await ask({op:"web_click",id,link:2})).same_response.matched,true);
 const shot=await ask({op:"pdf_page",id,page:0,publicPage:true});
 const im=await ask({op:"image",id:shot.id,key:shot.documents[0].key});
 assert.equal(im.coverage.width,12);
 await m.call("firecrawl","firecrawl_credit_usage",{});
 const doc=await ask({op:"document",value:"https://example.org/public.xlsx"});
 assert.equal(doc.same_response.matched,true);
 let callback=0;
 for(const [provider,tool,params] of [["web","search",{search_query:[{q:"fixture"}]}],["firecrawl","firecrawl_search",{query:"public"}]]){
   const result=await ask({op:"source",provider,tool,params,onLive:()=>callback++});
   assert.equal(result.status,"partial");
   assert.equal(result.total,1);
   assert.equal(result.candidates[0].url,"https://example.org/ok");
 }
 assert.deepEqual([sent,callback],[8,0]);
 process.stdin.destroy();
}
(async()=>{
 if(process.argv[2]==="--trial")return offlineTrial();
 assert.throws(()=>wrapper(factory,run));
 const m=wrapper(factory,run,host);
 const ask=m.researchFor(run,"notice1");
 for(const op of ["context","find","open","page","excerpt","verify"])await ask({op,value:"测试"});
 assert.deepEqual(operations,["context","find","open","page","excerpt","verify"]);
 assert.throws(()=>ask({op:"search"}));
 await ask({op:"tavily",value:"公开招聘"});
 await ask({op:"extract",value:"https://example.org/s"});
 assert.deepEqual(operations.slice(-2),["tavily","extract"]);
 assert.throws(()=>ask({op:"source",provider:"zhihu",tool:"zhihu_search"}));
 assert.throws(()=>ask({op:"source",provider:"firecrawl",tool:"firecrawl_credit_usage",params:{}}));
 assert.throws(()=>m.call("xhs","search_feeds",{}));
 assert.throws(()=>m.call("zhihu","zhihu_search",{}));
 let observed=0;
 await m.call("web","open",{open:[{ref_id:"https://example.org/s"}]},{onLive:()=>observed++});
 assert.deepEqual([web,gateway,observed],[1,2,1]);
 let allowance;
 host.mcp__codex_apps__firecrawl_firecrawl_credit_usage=async()=>({structuredContent:{remainingCredits:7}});
 await m.call("firecrawl","firecrawl_credit_usage",{},{onLive:r=>allowance=r.structuredContent.remainingCredits});
 assert.equal(allowance,7);
 console.log("PASS SC scoped bridge and original onLive with one mocked dispatch, no network");
})().catch(e=>{console.error(e);process.exitCode=1})
