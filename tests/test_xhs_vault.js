// Synthetic MCP, isolated SQLite and real per-user DPAPI. Never contacts a server.
const assert=require('node:assert/strict');
const {join}=require('node:path'),fs=require('node:fs'),{spawnSync}=require('node:child_process');
const {run}=require('../tools/xhs_session.cjs');
const dir=fs.mkdtempSync(join(require('node:os').tmpdir(),'psm-notes-'));
const root=join(__dirname,'..'),db=join(dir,'test.db');
const py=join(process.env.LOCALAPPDATA,'CodexResearchMCP','venv','Scripts','python.exe');
const urls={xiaohongshu:'http://127.0.0.1:1/mcp',xiaohongshu_b:'http://127.0.0.1:2/mcp'};
const note='ab'.repeat(12),task='phd_admissions',other='public_search_manual',bank='winter_internship';
const sentinel='synthetic-secret-'+Date.now();
let time=1700000000,version=1,mode='ok',hits=0;
function invoke(bin,args,obj){
 const r=spawnSync(bin,args,{cwd:root,input:JSON.stringify(obj),encoding:'utf8',windowsHide:true});
 assert.equal(r.status,0,r.stderr.slice(-220));return JSON.parse(r.stdout);
}
function gate(r){
 assert(!JSON.stringify(r).includes(sentinel));
 return invoke('python',['-B','-X','utf8','run_psm.py','retrieval','--db',db,'rpc'],r);
}
function vault(task,r){
 const binding=urls[r.instance==='A'?'xiaohongshu':'xiaohongshu_b'];
 return invoke(py,['-B','-I','-X','utf8','-c',
 "import sys,json,pathlib;sys.path.insert(0,'tools');import xhs_vault as v;print(json.dumps(v.operate(json.load(sys.stdin),pathlib.Path(sys.argv[1]),float(sys.argv[2]))))",dir,String(time)],{...r,binding,task});
}
function fake(url){
 const slot=url===urls.xiaohongshu?'A':'B';
 return async(tool,args)=>{
  hits++;
  if(tool==='search_feeds')return {structuredContent:{feeds:[{id:note,xsecToken:sentinel+slot+version,noteCard:{user:{nickname:'demo'},displayTitle:'公开'}}]}};
  assert.equal(tool,'get_feed_detail');
  if(args.xsec_token!==sentinel+slot+version)throw Error('wrong slot');
  if(mode==='expired')return {isError:true,content:[{type:'text',text:'xsec_token 已过期'}]};
  if(mode==='verify')return {isError:true,content:[{type:'text',text:'需要安全验证'}]};
  return {structuredContent:{data:{note:{noteId:note,title:'公开笔记',interactInfo:{commentCount:1}},comments:{list:[{id:'c1',content:'评论'}]}}}};
 };
}
async function read(t,q,level){
 const v=await run({task:t,op:'read',tool:q?'search_feeds':'get_feed_detail',args:q?{keyword:q}:{feed_id:note,load_all_comments:!!level},options:{level}},urls,fake,gate,r=>vault(t,r));
 assert(!JSON.stringify(v).includes(sentinel));return v;
}
async function main(){
 assert.equal((await read(task,'one')).status,'success');
 assert.equal((await read(bank)).reason,'needs_live_search');
 assert.equal((await read('high_match_job_scan')).status,'skipped');
 assert.equal(hits,1);
 time+=3600;
 let v=await read(other);assert.equal(v.privateCache,'success');
 assert.equal((await read(task)).status,'cache');assert.equal(hits,2);
 assert.equal(vault(task,{op:'stats',instance:'B'}).estimated_search_groups,1);
 await read(bank,'two');
 const originA=vault(bank,{op:'lookup',instance:'A',note}).origin;
 const originB=vault(task,{op:'lookup',instance:'B',note}).origin;
 assert.equal(gate({op:'xhs_note_source',task,note,origins:[originA,originB]}).instance,'B');
 assert.equal(gate({op:'xhs_note_source',task:bank,note,origins:[originA,originB]}).instance,'A');
 assert.deepEqual(gate({op:'xhs_note_source',task:other,note,origins:[originA]}),{});

 assert.equal(vault(task,{op:'stats',instance:'A'}).active,1);
 mode='expired';v=await read(task,null,'deep');assert.equal(v.needs_relocation,true);
 let info=vault(task,{op:'stats',instance:'B'});
 assert.equal(info.bounded_versions,1);assert.equal(info.active,0);assert.equal(info.events.reuse_invalid,1);
 assert.equal(vault(task,{op:'stats',instance:'A'}).active,1);
 mode='verify';v=await read(bank,null,'deep');assert.equal(v.status,'verification');
 assert.equal(vault(task,{op:'stats',instance:'A'}).active,1);
 const before=hits;await read(other,null,'deep');assert.equal(hits,before);
 time+=604801;assert.equal(vault(task,{op:'stats',instance:'A'}).events.retired,1);
 for(const name of fs.readdirSync(dir))assert(!fs.readFileSync(join(dir,name)).includes(sentinel));
 console.log('PASS DPAPI: cross-task hit, separate A/B, expiry vs verification, no plaintext, retention');
}
main().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>fs.rmSync(dir,{recursive:true,force:true}));
