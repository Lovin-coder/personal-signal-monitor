// Offline fixture, without the real review, private notes or a browser.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const code=fs.readFileSync(path.resolve(__dirname,'../src/psm/handoff.js'),'utf8');
const data=new Map(), jobs=[{idx:'PSMWIN4',winter:true,name:'测试岗',loc:'远程'},{idx:8,name:'已发岗',loc:'成都'}];
const states={PSMWIN4:{state:'待审核',txt:'待核入口'},8:{state:'已发送',txt:''}};
let copied='',fail=false,downloads=0,written='',pendingWrite,events,dom;
function init(){
  events={}; dom={};
  function elem(){return {style:{},setAttribute(){},append(...children){for(const el of children)if(el.id)dom[el.id]=el},
    before(el){if(el.id)dom[el.id]=el},querySelector(){return null},remove(){},select(){},click(){downloads++}}}
  for(const id of ['summary','export','winter-nav'])dom[id]=elem();
  dom.summary.parentElement=elem();
  const w={addEventListener(){},showSaveFilePicker:async()=>({
    name:'寒假实习_审核同步.json',getFile:async()=>({size:written.length,text:async()=>written}),
    createWritable:async()=>({write:async s=>{written=s},close:async()=>{}})})};
  const ctx={key:'fixture',reviews:jobs,sentLog:{8:true},reviewLog:{PSMWIN4:['待审核','待核入口']},get:id=>states[id],
    $:id=>dom[id],pop(){},summary:()=>'all',window:w,document:{createElement:elem,addEventListener(k,fn){events[k]=fn},
    body:elem(),execCommand:()=>false},localStorage:{getItem:k=>data.get(k),setItem:(k,v)=>data.set(k,v)},
    navigator:{clipboard:{writeText:async t=>{if(fail)throw Error('denied');copied=t}}},
    URL:{createObjectURL:()=>'',revokeObjectURL(){}},Blob,confirm:()=>false,
    setTimeout(fn,n){if(n===450)pendingWrite=fn},clearTimeout(){pendingWrite=null}};
  vm.runInNewContext(code,ctx);
  ctx.mountReviewTransfer();
  return ctx;
}
const change=()=>events.input({target:{id:'memo'}});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  init(); assert(dom.summary.disabled);
  states.PSMWIN4.txt='';change();
  assert(dom.transferPreview.value.includes('已清空备注'));
  fail=true;await dom.summary.onclick();assert(!dom.summary.disabled);assert.equal(data.size,0);
  fail=false;await dom.summary.onclick();assert(copied.includes('已清空备注'));assert(!copied.includes('已发岗'));
  assert(dom.summary.disabled);
  jobs.unshift({idx:'PSMWIN72',winter:true,name:'新增',loc:'线上'});
  states.PSMWIN72={state:'待审核',txt:''};
  init();assert(dom.summary.disabled);
  states.PSMWIN72.state='拟投';change();await dom.export.onclick();
  assert.equal(downloads,1);assert(!dom.summary.disabled);assert(!dom.confirmSaved.hidden);
  states.PSMWIN72.txt='晚一点沟通';change();dom.confirmSaved.onclick();
  assert(!dom.summary.disabled);assert(dom.transferPreview.value.includes('改备注'));
  await dom.summary.onclick();assert(dom.summary.disabled);
  await dom.again.onclick();assert(copied.includes('晚一点沟通'));
  states.PSMWIN72.state='待审核';change();
  assert(dom.transferPreview.value.includes('拟投 → 待审核'));
  dom.whole.onclick();assert(!dom.summary.disabled);
  await dom.syncReviews.onclick();await tick();
  assert.equal(JSON.parse(written).format,'winter-review/1');
  states.PSMWIN4.state='暂缓';change();pendingWrite();await tick();
  assert(JSON.parse(written).reviews.some(r=>r.id==='PSMWIN4'&&r.state==='暂缓'));
  written='external change';change();pendingWrite();await tick();assert.equal(written,'external change');
  assert(dom.syncInfo.textContent.includes('已暂停'));
  console.log('PASS: baseline; memo clearing; copy cancellation/success; reload; download confirmation; later edits; full export; sync conflict');
})().catch(e=>{console.error(e);process.exitCode=1});
