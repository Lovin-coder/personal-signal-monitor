// Isolated UI test. The service is the only source of pending IDs and deltas.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const asset=name=>fs.readFileSync(path.resolve(__dirname,'../src/psm',name),'utf8');
const eq=(x,y)=>JSON.stringify(x)===JSON.stringify(y);
const jobs=[{idx:'PSMWIN4',winter:true,name:'测试岗',loc:'远程'},{idx:8,name:'已发岗',loc:'成都'}];
const states={PSMWIN4:{state:'待审核',txt:''},8:{state:'已发送',txt:''}};
const storage=new Map([['fixture-increment-v1','{"base":{},"at":"old","text":"old"}']]);
let disk={format:'winter-review/1',batch:'fixture',reviews:[]},revision=0;
let progress={pending:[],running:[],waiting:[],missing:[]},failure=0,deny=false,dom,events,write,poll,copy,blob,downloads=0;
function init(withService=true){
  dom={};events={};write=poll=null;
  function elem(){return {style:{},dataset:{},children:[],set id(v){this.key=v;dom[v]=this},get id(){return this.key},
    setAttribute(){},append(...children){this.children.push(...children)},replaceChildren(...children){this.children=children},
    showModal(){this.open=true},close(){this.open=false},querySelector(){return null},remove(){},select(){},focus(){},
    click(){downloads++}}}
  for(const id of ['reviewTools','winter-nav'])dom[id]=elem();
  const ctx={key:'fixture',reviews:jobs,note:states,reviewLog:{},sentLog:{8:true},get:id=>states[id],
    $:id=>dom[id],pop(){},summary:()=>'all',window:{addEventListener(){}},
    document:{head:elem(),createElement:elem,addEventListener(k,fn){events[k]=fn},body:elem(),execCommand:()=>false},
    localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)},
    navigator:{clipboard:{writeText:async t=>{if(deny)throw Error();copy=t}}},
    URL:{createObjectURL:b=>{blob=b;return 'blob:'},revokeObjectURL(){}},Blob,confirm:()=>false,
    setTimeout(fn,n){if(n!==5000)write=fn},clearTimeout(){write=null},setInterval(fn){poll=fn},AbortSignal,
    fetch:async (url,options)=>{
      const req=JSON.parse(options.body);
      if(failure&&(!req.progress?failure!==503:true))return {ok:false,status:failure};
      if(req.revision!=null&&req.revision!==String(revision))return {ok:false,status:409};
      if(req.data){revision++;disk=req.data}
      const res={revision:String(revision),...req.progress?{progress}:{data:disk}};
      return {ok:true,json:async()=>JSON.parse(JSON.stringify(res))};
    }};
  if(withService)vm.runInNewContext(asset('review-sync.js').replace('/*CONFIG*/',JSON.stringify({page:'winter',name:'test.json',token:'fixture',port:1234})),ctx);
  vm.runInNewContext(asset('review-panel.js')+'\n'+asset('handoff.js'),ctx);
  ctx.mountReviewTransfer();
}
const change=()=>events.input({target:{id:'memo'}});
(async()=>{
  init();
  assert(dom.summary.disabled);
  progress.pending=[{id:'PSMWIN4',changed:['state','txt'],before:{state:'拟投'}}];
  await write();
  assert(dom.transferPreview.value.includes('已清空备注'));
  assert(dom.transferPreview.value.includes('拟投 → 待审核'));
  assert.equal(dom.pendingCount.textContent,'待处理 1 条');
  assert(!dom.again&&!dom.confirmSaved);
  const baseline=Array.from(storage);
  deny=true;await dom.summary.onclick();assert(!dom.summary.disabled);
  deny=false;await dom.summary.onclick();assert(copy.includes('已清空备注'));assert(!copy.includes('已发岗'));
  dom.export.onclick();assert.equal(downloads,1);assert.equal(await blob.text(),copy);
  dom.whole.onclick();assert.equal(JSON.parse(await blob.text()).reviews.length,2);
  assert(!dom.summary.disabled);assert(eq(baseline,Array.from(storage)));
  init();await write();assert(!dom.summary.disabled);
  progress.pending=[];progress.running=['PSMWIN4'];await poll();
  assert.equal(dom.pendingCount.textContent,'待处理 0 条');assert(dom.syncInfo.textContent.includes('处理中 1 条'));
  assert(dom.summary.disabled);
  progress.running=[];progress.waiting=['PSMWIN4'];await poll();
  assert(dom.syncInfo.textContent.includes('待补充 1 条'));
  states.PSMWIN4.materials='准备投递材料';change();assert(dom.summary.disabled);
  progress.waiting=[];progress.pending=[{id:'PSMWIN4',changed:['materials']}];
  await write();assert(dom.transferPreview.value.includes('准备投递材料'));
  states.PSMWIN4.materials='';change();await write();assert(dom.transferPreview.value.includes('已取消准备'));
  failure=503;await poll();assert(dom.summary.disabled);assert(!dom.syncReviews.hidden);
  assert.equal(dom.pendingCount.textContent,'待处理 —');assert(dom.fileStatus.textContent.includes('回执'));
  failure=0;await poll();assert(!dom.summary.disabled);assert(dom.syncReviews.hidden);
  failure=422;states.PSMWIN4.txt='离线备份';change();await write();
  assert(dom.summary.disabled);assert(dom.syncInfo.textContent.includes('已暂停'));
  dom.emergencyBackup.onclick();assert((await blob.text()).includes('离线备份'));
  failure=0;disk.reviews[0].txt='另一窗口';revision++;
  await dom.syncReviews.onclick();assert(dom.syncInfo.textContent.includes('冲突'));assert.equal(disk.reviews[0].txt,'另一窗口');
  init(false);assert(!dom.emergencyBackup.hidden);assert(dom.summary.disabled);
  dom.whole.onclick();assert((await blob.text()).includes('离线备份'));
  console.log('PASS: receipts, preview, copy, export, reload, pending transitions, conflicts, offline backup');
})().catch(e=>{console.error(e);process.exitCode=1});
