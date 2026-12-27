// Real JS -> Python -> temporary SQLite. The only external source is an in-memory fixture.
const assert=require('node:assert/strict');
const {createHash}=require('node:crypto');
const {readFileSync,mkdtempSync,rmSync}=require('node:fs');
const {join}=require('node:path');
const {tmpdir}=require('node:os');
const {spawnSync}=require('node:child_process');
const root=join(__dirname,'..');
const dir=mkdtempSync(join(tmpdir(),'psm-note-'));
const db=join(dir,'isolated.db');
const factory=eval(readFileSync(join(root,'tools/retrieve.js'),'utf8'));
const hash=s=>createHash('sha256').update(s).digest('hex');
const runner=[
  "from psm import retrieval as r",
  "from pathlib import Path",
  "import sys,json,datetime",
  "clock=datetime.datetime(2030,1,1,10,50,tzinfo=r.CST)+datetime.timedelta(hours=int(sys.argv[2]))",
  "print(json.dumps(r.dispatch(json.load(sys.stdin),Path(sys.argv[1]),clock)))"
].join('\n');
const key='9a'.repeat(12), marker='UNSAVED_MIDDLE';
const first='甲🏆'.repeat(310)+marker+'乙'.repeat(1010);
let body=first,title='银行反馈',hours=0,reads=0,lastMeta;
const wrap=data=>({content:[{type:'text',text:JSON.stringify({data})}]});
const io={
  exec_command:async({cmd})=>{
    const input=Buffer.from(cmd.match(/FromBase64String\('([^']+)'\)/)[1],'base64').toString();
    assert(!input.includes(marker)&&!input.includes('local-handle'));
    assert(Buffer.byteLength(input)<=18000);
    const req=JSON.parse(input);
    if(req.note_meta)lastMeta=req.note_meta;
    const r=spawnSync('python',['-B','-X','utf8','-c',runner,db,String(hours)],
      {cwd:root,encoding:'utf8',input,env:{...process.env,PYTHONPATH:'src'}});
    assert.equal(r.status,0,r.stderr);
    return {exit_code:r.status,output:r.stdout};
  },
  mcp__xiaohongshu__search_feeds:async()=>wrap({feeds:[
    {id:key,xsecToken:'local-handle',noteCard:{displayTitle:title,user:{nickname:'示例'}}}]}),
  mcp__xiaohongshu__get_feed_detail:async a=>{
    reads++;
    assert.equal(a.xsec_token,'local-handle');
    return wrap({note:{noteId:key,title,desc:body,interactInfo:{commentCount:1}},
      comments:{list:[{id:"one",content:"提问"}]}});
  }
};
async function run(){
  const bank=factory('bank_and_cmb_internship',io), win=factory('winter_internship',io);
  const list=await bank.search('示例');
  assert.equal(list.status,'success');
  assert.deepEqual((await bank.plan([key,key])).screen,[key]);
  const a=await bank.detail(key,true);
  assert.equal(lastMeta.body_hash,hash(first));
  assert.equal(a.post.kind,'baseline');
  assert.equal(a.post.revision,1);
  assert.equal((await bank.watch(key,'P0','等待录用','deep')).priority,'P0');
  assert.equal((await win.detail(key,true)).status,'cache');
  assert.equal(reads,1);
  // A new version arrives in the other depth while the deep entry is still fresh.
  body=first+' 二编：已收到 offer';
  assert.equal((await bank.detail(key)).reused_depth,true);
  const b=await bank.detail(key,'focused');
  assert.equal(b.post.revision,2);
  assert.equal(lastMeta.body_hash,hash(body.normalize('NFKC')));
  assert.equal(a.payload.items[0].summary,b.payload.items[0].summary);
  assert(b.post.after.tail.includes('offer'));
  assert(!b.post.before.tail.includes('offer'));
  const updated=await win.detail(key,true);
  assert.equal(updated.status,'cache');
  assert.equal(updated.origin,b.id);
  assert.equal(updated.payload.note_revision,2);
  assert.equal((await win.detail(key,'deep')).status,'blocked');
  assert.equal((await win.plan()).pending.length,2);
  assert.equal((await bank.plan()).pending.length,2);
  assert.equal(reads,2);
  hours=2;
  body+='！ #求职[话题]#';
  const c=await bank.detail(key,true);
  assert.equal(c.post.kind,'cosmetic');
  assert.equal(c.post.revision,2);
  hours=4;
  title='更正：未收到录用';
  const d=await bank.detail(key,true);
  assert.deepEqual(d.post.fields,['title']);
  assert.equal(d.post.revision,3);
  hours=6;
  body=body.replace(marker,'CHANGED_MIDDLE');
  const e=await bank.detail(key,true);
  assert.equal(e.post.revision,4);
  assert.equal(e.post.after.tail,e.post.before.tail);
  assert.equal(e.post.excerpt_only,true);
  hours=8;
  body+=' 联系人 test@example.org 电话 13800000000';
  const f=await bank.detail(key,true);
  for(const literal of [marker,'CHANGED_MIDDLE','local-handle','test@example.org','13800000000']){
    assert(!JSON.stringify(f).includes(literal));
    assert(!readFileSync(db).includes(Buffer.from(literal)));
  }
  console.log('PASS: full SHA-256, appended offer, edit beyond excerpts, cosmetics, cross-task and redaction');
}
run().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{
  for(const file of [db,db+'-journal'])rmSync(file,{force:true});
  require('node:fs').rmdirSync(dir);
});
