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
(async()=>{
 assert.throws(()=>wrapper(factory,run));
 const m=wrapper(factory,run,host);
 const ask=m.researchFor(run,"notice1");
 for(const op of ["context","find","open","page","excerpt","verify"])await ask({op,value:"测试"});
 assert.deepEqual(operations,["context","find","open","page","excerpt","verify"]);
 assert.throws(()=>ask({op:"search"}));
 assert.throws(()=>ask({op:"tavily"}));
 assert.throws(()=>m.call("xhs","search_feeds",{}));
 assert.throws(()=>m.call("zhihu","zhihu_search",{}));
 let observed=0;
 await m.call("web","open",{open:[{ref_id:"https://example.org/s"}]},{onLive:()=>observed++});
 assert.deepEqual([web,gateway,observed],[1,2,1]);
 console.log("PASS SC scoped bridge and original onLive with one mocked dispatch, no network");
})().catch(e=>{console.error(e);process.exitCode=1})
