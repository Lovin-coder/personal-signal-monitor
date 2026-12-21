
const {packets,issues,guides={},materialsUri}=JSON.parse($('job-mail').textContent);
const batchKey=key+'-pending-batch-v1';
const noInterest=/^(?:不感兴趣|不合适|不考虑|不投|已放弃|已投递)[。！，、,\s]*$/;
let previousBatch=readBatch();
let reviewChanges={};
let mailTarget=null;

function readBatch(){
  try{return JSON.parse(localStorage.getItem(batchKey)||'null')}catch{return null}
}
function reviewPair(id){
  const {state,txt,materials}=get(id);
  return JSON.stringify([state,txt||'',materials||'']);
}
function isReviewable(r){
  const {state,txt,materials}=get(r.idx);
  if(closed(r)||applied(r)||['不投','已结束','暂缓'].includes(state)||noInterest.test(txt.trim().split(/[\n。！，、,]/)[0]))return false;
  if(state==='需核实'||materials==='准备投递材料')return true;
  return state==='拟投'&&materials!=='材料已备齐';
}
function fallbackBatch(){
  // Legacy review-list recovery only. Pending work always comes from receipts.
  let checkpoint;
  try{checkpoint=JSON.parse(localStorage.getItem(key+'-increment-v1')||'null')}catch{}
  // Older handoffs have changed IDs in the exported text, but no separate snapshot.
  const ids=[...new Set((checkpoint?.text||'').match(/^JOB\d+(?=　)/gm)||[])];
  return {ids,at:checkpoint?.at||'',base:{}};
}
function finishBatch(ids){
  const old=previousBatch||fallbackBatch();
  const nextIds=[...new Set([...old.ids,...ids])];
  const snapshot={
    ids:reviews.filter(r=>nextIds.includes(r.idx)&&isReviewable(r)).map(r=>r.idx),
    at:new Date().toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}),
    base:{...old.base,...Object.fromEntries(ids.map(id=>[id,reviewPair(id)]))},
  };
  try{
    localStorage.setItem(batchKey,JSON.stringify(snapshot));
    previousBatch=snapshot;
    for(const id of ids)delete reviewChanges[id];
    saveOpenBatch();
    drawBatch();
    pop('已保存仍需复核的条目');
  }catch{pop('无法保存本批复核，请先导出审核意见。')}
}
function drawBatch(){
  const snapshot=previousBatch||fallbackBatch();
  const rows=reviews.filter(r=>snapshot.ids.includes(r.idx)&&isReviewable(r));
  $('lastBatchTitle').textContent='上一批待复核 · '+rows.length+' 项';
  $('batchEntries').replaceChildren();
  $('batchStatus').textContent=rows.length?(snapshot.at?'上次完成 '+snapshot.at:''):'上一批没有待复核条目。';
  for(const r of rows){
    const row=make('li','');
    const button=make('button',r.idx+' · '+r.title);
    button.onclick=()=>{
      for(const field of ['task','query','status','period'])$(field).value='';
      active='全部';current=r;drawList();detail();
      $('title').scrollIntoView({block:'nearest'});
    };
    const entry=get(r.idx);
    row.append(button,badge(entry.materials==='准备投递材料'?'待准备材料':entry.state==='需核实'?'待核实':'拟投 · 待准备'));
    if(entry.txt)row.append(make('span',entry.txt,'sub'));
    $('batchEntries').append(row);
  }
  $('finishBatch').disabled=!Object.keys(reviewChanges).length;
}
function saveOpenBatch(){
  try{localStorage.setItem(batchKey+'-open',JSON.stringify(Object.keys(reviewChanges)))}catch{}
}
function recordChange(id){
  const before=previousBatch?.base[id];
  if(before===reviewPair(id))delete reviewChanges[id];
  else reviewChanges[id]=true;
  saveOpenBatch();
  drawBatch();
}
function loadOpenBatch(){
  try{
    const open=localStorage.getItem(batchKey+'-open');
    const ids=open===null&&!previousBatch&&!fallbackBatch().at
      ? [...records.keys()] : JSON.parse(open||'[]');
    for(const id of ids){
      if(reviews.some(r=>r.idx===id)&&previousBatch?.base[id]!==reviewPair(id))reviewChanges[id]=true;
    }
  }catch{}
}
function showMaterials(r){
  const controls=$('materialControls'), prompt=$('materialPrompt');
  controls.replaceChildren();
  const entry=get(r.idx);
  const available=!closed(r)&&!applied(r)&&!['待审核','不投','已结束','暂缓'].includes(entry.state);
  if(!available){
    prompt.textContent=entry.state==='待审核'?'初审后可指定要准备材料的岗位。':'';
    return;
  }
  for(const [state,label] of [['准备投递材料','准备投递材料'],['材料已备齐','标记材料已备齐'],['','取消材料标记']]){
    if(!state&&!entry.materials || state==='材料已备齐'&&!entry.materials)continue;
    const button=make('button',label);
    button.setAttribute('aria-pressed',entry.materials===state);
    button.onclick=()=>{
      changeReview({materials:state});
      recordChange(r.idx);
      transferChanged();
      showMaterials(r);
    };
    controls.append(button);
  }
  if(entry.materials && materialsUri){
    const directory=make('a','招聘电子附件 ↗','link');
    directory.href=materialsUri;
    directory.target='_blank';directory.rel='noopener noreferrer';controls.append(directory);
  }
  prompt.textContent=entry.materials==='准备投递材料'
    ?'显示已同步后，在 Codex 说「处理最新审核意见」，即可按岗位要求准备材料。'
    :entry.materials==='材料已备齐'?'材料已备齐，请按岗位公布的入口提交。':'需要准备材料时再标记。';
}
function showMailActions(r){
  const packet=packets[r.idx];
  if(sentLog[r.idx])$('tags').append(badge('163 已接受 · '+sentLog[r.idx]+'（北京时间）','good'));
  if(!packet){
    if(issues[r.idx])$('links').append(make('span',issues[r.idx],'badge warn'));
    return;
  }
  const state=get(r.idx).state;
  if(closed(r)||applied(r)||['不投','已结束','暂缓'].includes(state))return;
  const button=make('button','确认发送','primary');
  button.onclick=()=>previewMail(r,packet);
  $('links').append(button);
}
function previewMail(r,packet){
  mailTarget={r,packet};
  $('mailTitle').textContent='确认发送 · '+r.org;
  $('mailPreview').replaceChildren();
  for(const [label,value] of [['收件人',packet.to],['抄送',packet.cc],['主题',packet.subject]]){
    if(value)$('mailPreview').append(make('p',label+'　'+value));
  }
  const body=make('pre',packet.body);$('mailPreview').append(body);
  for(const file of packet.files){
    const a=make('a',file.name+' ↗','link');
    if(/^file:\/\/\/[A-Za-z]:\//.test(file.uri))a.href=file.uri;
    a.target='_blank';a.rel='noopener noreferrer';
    $('mailPreview').append(a);
  }
  $('mailStatus').textContent='';
  $('mailBox').showModal();
}
$('open163').onclick=()=>{
  const {r,packet}=mailTarget;
  if(sentLog[r.idx]){$('mailStatus').textContent='此岗位已有成功回执。';return}
  const target='psm-job-mail163://send/'+r.idx+'/'+packet.token;
  if(!/^psm-job-mail163:\/\/send\/JOB\d+\/[a-f0-9]{64}$/.test(target))return;
  $('mailStatus').textContent='请在本机 163 窗口核对并确认。';
  location.href=target;
};
$('closeMail').onclick=()=>$('mailBox').close();
$('finishBatch').onclick=()=>finishBatch(Object.keys(reviewChanges));
const transferChanged=mountReviewTransfer({label:'岗位投递',format:'job-review/1',anchor:'tabs'});

function readPsmJobMailReceipts(receipts){
  let changed=false;
  for(const r of reviews){
    const time=receipts[r.idx]?.sentAt;
    if(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(time||'')&&sentLog[r.idx]!==time){
      sentLog[r.idx]=time;changed=true;
    }
  }
  if(changed){drawList(true);detail();drawBatch()}
}
function checkMailReceipts(){
  if(document.hidden||$('jobReceiptLoader'))return;
  const script=document.createElement('script');
  script.id='jobReceiptLoader';
  script.src='./job-mail-receipts.js?'+Date.now();
  script.onload=script.onerror=()=>script.remove();
  document.head.append(script);
}
document.addEventListener('input',ev=>{if(ev.target.id==='memo'&&current)recordChange(current.idx)});
document.addEventListener('click',ev=>{if(ev.target.closest('[data-state]')&&current)recordChange(current.idx)});
window.addEventListener('storage',e=>{
  if(e.key===batchKey){previousBatch=readBatch();drawBatch();return}
  if(!e.key?.startsWith(key+'-JOB'))return;
  const id=e.key.slice(key.length+1);
  loadReview(id);drawList(true);detail();drawBatch();transferChanged();
});
window.addEventListener('focus',()=>{drawList(true);detail();checkMailReceipts()});
document.addEventListener('visibilitychange',checkMailReceipts);
loadOpenBatch();
drawBatch();refresh();checkMailReceipts();
