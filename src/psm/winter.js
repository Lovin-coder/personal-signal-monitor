const winterProfile=JSON.parse(document.getElementById('winter-profile').textContent);
const winterReceiptScriptNonce=document.currentScript?.nonce;
const winterReviewScopes=new Map();
let refreshWinterReviewBatch=()=>{};
let winterReviewMarks=new Set();
let toggleWinterReviewMark=()=>{};
let winterReceiptsChanged=()=>{};

function psmWinterMailReceipts(records){
  let changed=false;
  for(const [job,receipt] of Object.entries(records)){
    const when=receipt?.sentAt;
    if(!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(when||''))continue;
    const id=/^PSMWIN[1-9]\d*$/.test(job)?job:/^JOB-\d+$/.test(job)?String(Number(job.slice(4))):'';
    if(!id||sentLog[id])continue;
    sentLog[id]=when;
    changed=true;
  }
  if(changed)winterReceiptsChanged();
}

function watchWinterMailReceipts(onChange){
  winterReceiptsChanged=onChange;
  let loading=false;
  const read=()=>{
    if(loading||document.visibilityState==='hidden')return;
    loading=true;
    const script=document.createElement('script');
    if(winterReceiptScriptNonce)script.nonce=winterReceiptScriptNonce;
    script.src='./winter-mail-receipts.js?'+Date.now();
    script.onload=script.onerror=()=>{loading=false;script.remove()};
    document.head.append(script);
  };
  read();
  window.addEventListener('focus',read);
  document.addEventListener('visibilitychange',read);
  setInterval(read,4000);
}

function winterSendLink(r,draft){
  const status=get(r.idx).state;
  if(!draft?.to||!draft.eml||!draft.filename||!draft.sha||r.manualChannel||r.expired||r.closed||
     ['不考虑','本人已投','已发送','微信已投'].includes(status)||/已(?:暂停收件|停止收件|停止招聘|截止)/.test(r.jd?.status||''))return '';
  const id=r.winter?r.idx:'JOB-'+String(r.idx).padStart(2,'0');
  const rev=r.winter?r.fp:r.rev;
  if(!/^(?:PSMWIN[1-9]\d*|JOB-\d+)$/.test(id)||!/^(?:[a-f0-9]{24}|[a-f0-9]{64})$/.test(rev||''))return '';
  return '<a class="button primary" href="psm-mail163://send/'+id+'/'+rev+'">确认发送</a>';
}

function winterSentBanner(r){
  const when=sentLog[r.idx];
  return when?'<p class="infobox">已发送 · '+esc(when)+'（北京时间） · 163 SMTP 已接收。</p>':'';
}
// The winter list shares the existing controls but keeps stable, non-numeric
// decision IDs, including after an upgrade to a new PSMWIN alert number.
function winterLegacyMode(r,k){
  return k==='online' && /全远程|^线上$|^远程$/.test(r.loc||'');
}
function winterFormat(r){
  const x=r.extra;
  const mode=x.mode || (/^(线上|远程|全远程)$/.test(r.loc)?'remote':
    /混合办公/.test(r.summary)?'hybrid':
    /标线上|可远程|标远程|是否可线上|是否全程远程/.test(r.summary)?'possible':'unknown');
  const program=x.program || (/冬令营|实训营/.test(r.title)?'camp':'internship');
  const label=[{remote:'全程线上',hybrid:'混合办公',possible:'远程待核',onsite:'现场'}[mode],
    {camp:'冬令营／实训营',project:'课题实践'}[program]].filter(Boolean).join(' · ');
  return {mode,program,label};
}

function needsWinterReview(r){
  const {state,txt}=get(r.idx);
  const reason=String(txt||'').trim().split(/[，,。！!；;\r\n]/,1)[0].trim();
  return !r.expired&&!r.closed&&['待审核','拟投','需修改'].includes(state)&&
    (state!=='待审核'||!/^(?:不感兴趣|不合适|不匹配|不考虑|已放弃|不投了|无需跟进|方向不合适|方向不匹配|偏硬件不合适)$/.test(reason))&&
    !/已(?:暂停收件|停止收件|停止招聘|截止)/.test(r.jd?.status||'');
}

function winterReviewChannel(r){
  return r.winter?r.label:r.to?'邮件投递':'微信或私信';
}

function winterReviewReason(r,state,marked){
  if(state==='需修改')return '需要修改';
  if(marked)return '手动标记';
  if(r.channel==='verify')return '入口待核';
  if(state==='拟投')return '待投递';
  return '待判断';
}

function winterReviewMarkButton(r){
  if(!needsWinterReview(r))return '';
  const marked=winterReviewMarks.has(String(r.idx));
  return '<button type="button" id="winter-review-mark" aria-pressed="'+marked+'">'+
    (marked?'取消待复核标记':'标记待复核')+'</button>';
}

function mountWinterReviewBatch(rows,kind,nav){
  const seed=winterProfile.reviewBatch||{date:'',ids:[],drafts:{},groups:[]};
  const curated=seed.followups;
  const seedIds=new Set(seed.ids);
  const byId=new Map(rows.map(r=>[String(r.idx),r]));
  const snapshotKey=key+'-previous-review-v1', marksKey=key+'-review-marks-v1';
  const options=new Map();
  const pair=r=>{const value=get(r.idx);return [value.state,value.txt||'']};
  const defaults=r=>{
    const original=reviewLog[r.idx]||['待审核',''];
    return [sentLog[r.idx]?'已发送':r.manualChannel?'微信已投':original[0],original[1]||''];
  };
  function readSnapshot(){
    try{
      const saved=JSON.parse(localStorage.getItem(snapshotKey)||'null');
      if(typeof saved?.at==='string'&&Array.isArray(saved.items)&&saved.base&&Array.isArray(saved.marks)){
        return {...saved,items:saved.items.filter(item=>typeof item?.id==='string')};
      }
    }catch{}
    return null;
  }
  function readMarks(){
    try{
      const saved=snapshot?.manualMarks??JSON.parse(localStorage.getItem(marksKey)||'[]');
      return new Set(Array.isArray(saved)?saved.filter(id=>byId.has(id)):[]);
    }catch{return new Set()}
  }
  let snapshot=readSnapshot();
  let feedback='';
  winterReviewMarks=readMarks();
  const changes=()=>rows.filter(r=>{
    const [state,txt]=pair(r), [before,note]=snapshot?.base[r.idx]||defaults(r);
    return state!==before||txt!==note;
  });
  const markChanged=()=>JSON.stringify([...winterReviewMarks].sort())!==JSON.stringify(snapshot?.marks||[]);
  const showCurated=()=>curated&&snapshot?.curatedDate!==seed.date;
  const previousItems=()=>{
    if(showCurated())return [...Object.keys(curated).map(id=>({id})),
      ...(snapshot?.items||[]).filter(item=>!seedIds.has(item.id))];
    return snapshot?.items||seed.ids.map(id=>({id}));
  };
  const visiblePreviousItems=()=>previousItems().filter(item=>{
    const row=byId.get(item.id);
    return row&&needsWinterReview(row)&&(!item.manualOnly||winterReviewMarks.has(item.id));
  });
  function pendingManualItems(previous){
    const included=new Set(previous.map(item=>item.id));
    return [...winterReviewMarks].filter(id=>!included.has(id)&&needsWinterReview(byId.get(id)))
      .map(id=>({id,manualOnly:true,reason:'手动标记'}));
  }
  function complete(){
    const previous=visiblePreviousItems();
    const manual=pendingManualItems(previous);
    if(snapshot&&!showCurated()&&previous.length===snapshot.items.length&&!manual.length&&!markChanged()&&!changes().length){
      feedback='本批没有新的审核改动。下方仍显示尚未处理的条目。';
      refreshWinterReviewBatch();
      return;
    }
    const items=[...previous,...manual].map(({id,manualOnly})=>{
      const [state,txt]=pair(byId.get(id));
      return {id,state,txt,manualOnly:manualOnly===true,reason:winterReviewReason(byId.get(id),state,winterReviewMarks.has(id))};
    });
    const next={at:new Date().toISOString(),items,marks:[...winterReviewMarks].sort(),manualMarks:[...winterReviewMarks],
      ...(curated?{curatedDate:seed.date}:{}),
      base:Object.fromEntries(rows.map(r=>[String(r.idx),pair(r)]))};
    try{localStorage.setItem(snapshotKey,JSON.stringify(next))}
    catch{feedback='浏览器未能保存复核清单。请保留此页，或导出审核意见。';refreshWinterReviewBatch();return}
    snapshot=next;
    feedback=items.length?'已保存本批。'+items.length+' 项仍需后续处理。':'已保存本批。本批没有待复核条目。';
    filter();
  }
  function clearPrevious(){
    const ids=new Set(previousItems().map(item=>item.id));
    const manualMarks=[...winterReviewMarks].filter(id=>!ids.has(id));
    const next={at:new Date().toISOString(),items:[],base:snapshot?.base||{},
      marks:(snapshot?.marks||[]).filter(id=>!ids.has(id)),manualMarks,
      ...(curated?{curatedDate:seed.date}:{})};
    try{localStorage.setItem(snapshotKey,JSON.stringify(next))}
    catch{feedback='浏览器未能保存清空结果。上一批清单仍在。';refreshWinterReviewBatch();return}
    snapshot=next;
    winterReviewMarks=new Set(manualMarks);
    feedback='已清空上一批待复核清单。';
    filter();
  }
  toggleWinterReviewMark=row=>{
    if(!needsWinterReview(row))return;
    const id=String(row.idx), next=new Set(winterReviewMarks);
    if(next.has(id))next.delete(id);else next.add(id);
    try{
      if(Array.isArray(snapshot?.manualMarks)){
        const updated={...snapshot,manualMarks:[...next]};
        localStorage.setItem(snapshotKey,JSON.stringify(updated));
        snapshot=updated;
      }else localStorage.setItem(marksKey,JSON.stringify([...next]));
    }
    catch{pop('浏览器未能保存复核标记');return}
    winterReviewMarks=next;
    feedback='';
    refreshWinterReviewBatch();
    pop(next.has(id)?'已标记，可在页顶待复核区域查看':'已取消待复核标记');
  };
  const addScope=(name,label,items)=>{
    if(!items.length){
      if(kind.value===name)kind.value='';
      winterReviewScopes.delete(name);
      options.get(name)?.remove();
      options.delete(name);
      return;
    }
    winterReviewScopes.set(name,new Set(items.map(item=>byId.get(item.id).idx)));
    const title=label+'（'+items.length+'）';
    if(options.has(name)){options.get(name).text=title;return}
    const option=new Option(title,name);
    options.set(name,option);
    kind.add(option,kind.querySelector('[value="org"]'));
  };
  const open=(id,label,target='')=>'<button type="button" data-review-id="'+esc(id)+'"'+
    (target==='draft'?' data-show-draft="true"':target==='entry'?' data-show-entry="true"':'')+
    '>'+esc(label)+'</button>';
  const scope=(name,label)=>'<button type="button" data-review-scope="'+name+'">'+label+'</button>';
  const panel=document.createElement('section');
  panel.id='winter-review-batch';
  panel.setAttribute('aria-labelledby','winter-review-batch-title');
  let rendered='';
  refreshWinterReviewBatch=()=>{
    const items=visiblePreviousItems();
    const manual=pendingManualItems(items);
    const edited=changes().length, marked=markChanged();
    const signature=JSON.stringify([snapshot?.at,items.map(x=>[x.id,pair(byId.get(x.id))[0],winterReviewMarks.has(x.id)]),manual.map(x=>[x.id,pair(byId.get(x.id))[0]]),edited,marked,feedback]);
    if(rendered===signature)return;
    rendered=signature;
    const drafts=items.filter(item=>byId.get(item.id).winter&&byId.get(item.id).channel==='email'&&checkedPacket(byId.get(item.id))?.kind==='email-draft');
    const draftIds=new Set(drafts.map(item=>item.id));
    const groups=snapshot||curated?[]:seed.groups.map(g=>({...g,items:items.filter(item=>g.ids.includes(item.id))})).filter(g=>g.items.length);
    const entryChecks=items.filter(item=>curated?.[item.id]?.target==='entry');
    const checkedIds=new Set([...groups.flatMap(g=>g.items),...entryChecks].map(item=>item.id));
    const other=items.filter(item=>!draftIds.has(item.id)&&!checkedIds.has(item.id));
    addScope('review-batch','上一批待复核',items);
    addScope('review-drafts','待确认邮件草稿',drafts);
    addScope('review-checks','入口与岗位复核',items.filter(item=>checkedIds.has(item.id)));
    addScope('review-manual','本批手动标记',manual);
    const time=snapshot&&!showCurated()?new Date(snapshot.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):seed.date;
    const rowLine=item=>{
      const row=byId.get(item.id), [state]=pair(row);
      const reason=item.reason||winterReviewReason(row,state,winterReviewMarks.has(item.id));
      const info=curated?.[item.id];
      const hasDraft=row.channel==='email'&&checkedPacket(row)?.kind==='email-draft';
      const target=info?.target||(hasDraft?'draft':'');
      return '<div class="batch-row">'+open(item.id,row.name||item.id,target)+
        '<span class="sub">'+esc(item.id+' · '+winterReviewChannel(row)+' · '+reason)+
        (item.state&&item.state!==state?' · 当前 '+esc(state):'')+'</span>'+
        (info?'<dl class="batch-checklist"><dt>当时的意见</dt><dd>'+esc(info.opinion)+
          '</dd><dt>已更新</dt><dd>'+esc(info.updated)+
          '</dd><dt>待你确认</dt><dd>'+esc(info.confirm)+'</dd></dl>':
          item.txt?'<details><summary>审核时备注</summary><p>'+esc(item.txt)+'</p></details>':'')+'</div>';
    };
    panel.innerHTML='<div class="batch-header"><div><h2 id="winter-review-batch-title">上一批待复核</h2>'+
      '<span class="sub">'+(time?esc(time)+' · ':'')+'上一批 '+items.length+' 项'+
      (manual.length?' · 本批手动标记 '+manual.length+' 项':'')+
      (edited?' · 本批 '+edited+' 项已改':'')+'</span></div><div class="action">'+
      (items.length?scope('review-batch','筛选这 '+items.length+' 项'):'')+
      '<button type="button" data-review-finish>保存本批复核清单</button>'+
      (items.length?'<button type="button" class="primary" data-review-clear>清空上一批待复核</button>':'')+'</div></div>'+
      '<p class="sub" role="status" id="winter-batch-feedback">'+esc(feedback||'保存本批复核清单时，带入手动标记和上一批未办完的条目。')+'</p>'+
      (!items.length?'<p class="sub">上一批没有待复核条目。</p>':
       '<div class="batch-columns">'+(drafts.length?'<section><div class="batch-heading"><h3>本机邮件草稿</h3>'+
          scope('review-drafts','筛选 '+drafts.length+' 封')+'</div><div class="batch-drafts">'+drafts.map(rowLine).join('')+'</div></section>':'')+
        (groups.length?'<section><div class="batch-heading"><h3>入口与岗位复核</h3>'+
          scope('review-checks','筛选 '+checkedIds.size+' 项')+'</div><div class="batch-groups">'+groups.map(g=>
          '<div><b>'+esc(g.label)+'</b><p class="sub">'+esc(g.summary)+'</p><div class="batch-jobs">'+
          g.items.map(item=>open(item.id,item.id)).join('')+'</div></div>').join('')+'</div></section>':'')+
        (entryChecks.length?'<section><div class="batch-heading"><h3>入口与岗位复核</h3>'+
          scope('review-checks','筛选 '+entryChecks.length+' 项')+'</div><div class="batch-drafts">'+
          entryChecks.map(rowLine).join('')+'</div></section>':'')+
        (other.length?'<section class="batch-drafts">'+other.map(rowLine).join('')+'</section>':'')+'</div>')+
      (manual.length?'<section class="batch-manual"><div class="batch-heading"><h3>本批手动标记</h3>'+
        scope('review-manual','筛选本批标记 '+manual.length+' 项')+'</div><div class="batch-drafts">'+
        manual.map(rowLine).join('')+'</div></section>':'');
  };
  refreshWinterReviewBatch();
  window.addEventListener('storage',e=>{
    if(e.key===snapshotKey){snapshot=readSnapshot();winterReviewMarks=readMarks();filter()}
    if(e.key===marksKey){winterReviewMarks=readMarks();filter()}
  });
  const style=document.createElement('style');
  style.textContent=`
#winter-review-batch {margin:12px 0 6px;padding:14px 16px;border:1px solid #c8ddd8;border-left:4px solid var(--green);border-radius:9px;background:#f4faf8}
#winter-review-batch .batch-header,#winter-review-batch .batch-heading {display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
#winter-review-batch h2 {font-size:19px;margin:0 0 2px;color:#234d47}
#winter-review-batch h3 {font-size:14px;margin:0}
#winter-review-batch .batch-columns {display:grid;grid-template-columns:minmax(225px,1fr) minmax(0,2.35fr);gap:18px;margin-top:12px}
#winter-review-batch .batch-columns > section:only-child {grid-column:1/-1}
#winter-review-batch .batch-drafts {display:grid;gap:6px;margin-top:6px}
#winter-review-batch .batch-drafts button {text-align:left}
#winter-review-batch .batch-row {display:grid;gap:3px;justify-items:start}
#winter-review-batch .batch-row p {margin:4px 0;white-space:pre-wrap;overflow-wrap:anywhere}
#winter-review-batch .batch-checklist {display:grid;grid-template-columns:max-content minmax(0,1fr);gap:3px 10px;margin:2px 0 9px;font-size:13px}
#winter-review-batch .batch-checklist dt {font-weight:600}
#winter-review-batch .batch-checklist dd {margin:0;overflow-wrap:anywhere}
#winter-review-batch .batch-manual {border-top:1px solid #c8ddd8;margin-top:12px;padding-top:10px}
#winter-review-batch .batch-groups {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px 12px;margin-top:6px}
#winter-review-batch .batch-groups > div {padding:7px 9px;border:1px solid #dbe8e4;border-radius:6px;background:#fff}
#winter-review-batch .batch-groups p {margin:4px 0 6px}
#winter-review-batch .batch-jobs {display:flex;flex-wrap:wrap;gap:4px}
#winter-review-batch button {font-size:13px;padding:5px 8px}
@media(max-width:790px) {#winter-review-batch .batch-columns {grid-template-columns:1fr;gap:12px}}
@media(max-width:460px) {#winter-review-batch .batch-groups {grid-template-columns:1fr}}
@media print {#winter-review-batch {display:none}}
`;
  document.head.append(style);
  nav.before(panel);
  panel.addEventListener('click',event=>{
    const button=event.target.closest('button');
    if(!button)return;
    if(Object.hasOwn(button.dataset,'reviewClear'))clearPrevious();
    else if(Object.hasOwn(button.dataset,'reviewFinish'))complete();
    else if(button.dataset.reviewId){
      const row=byId.get(button.dataset.reviewId);
      if(!row)return;
      jump(row.idx);
      if(button.dataset.showDraft)$('winter-draft-attachment')?.scrollIntoView({block:'start'});
      if(button.dataset.showEntry)$('winter-job-entry')?.scrollIntoView({block:'start'});
    }else if(button.dataset.reviewScope){
      $('q').value=$('filter').value=$('fitFilter').value='';
      kind.value=button.dataset.reviewScope;
      selected=null;
      filter();
      $('list').scrollTop=0;
      $('list').parentElement.scrollIntoView({block:'start'});
    }
  });
}

function winterResearchSections(sections){
  return sections.map(([heading,body])=>'<h3>'+esc(heading)+'</h3><p>'+esc(body)+'</p>').join('');
}

function winterResearchLinks(links){
  return links.length?'<div class="action">'+links.map(([label,url])=>openLink(url,label+' ↗')).join('')+'</div>':'';
}

const winterReadingPosition=new Map();
function winterResearchNote(note){
  const chapters=note.chapters||[];
  const active=winterReadingPosition.get(note.title)||0;
  const navigation=chapters.length?'<div class="research-switch" role="group" aria-label="调研章节">'+
    chapters.map(({title},i)=>'<button type="button" data-chapter="'+i+'" aria-pressed="'+(i===active)+
      '" aria-controls="research-part-'+i+'">'+esc(title)+'</button>').join('')+'</div>':'';
  return '<details id="winter-inline-research" class="winter-research block"><summary>'+esc(note.title)+
    '</summary><p>'+esc(note.summary)+'</p>'+winterResearchSections(note.sections)+navigation+
    chapters.map((chapter,i)=>'<section class="research-part" id="research-part-'+i+'" aria-label="'+
      esc(chapter.title)+'"'+(i===active?'':' hidden')+'>'+winterResearchSections(chapter.sections)+
      winterResearchLinks(chapter.links)+'</section>').join('')+winterResearchLinks(note.links)+'</details>';
}

function bindWinterResearchNote(detail,wasOpen){
  const note=$('winter-inline-research');
  if(!note)return;
  note.open=!!wasOpen;
  const button=detail.querySelector('[data-show-research]');
  button.onclick=()=>{
    note.open=true;
    note.querySelector('summary').focus({preventScroll:true});
    note.scrollIntoView({block:'start'});
  };
  const controls=note.querySelectorAll('[data-chapter]');
  for(const control of controls){
    control.onclick=()=>{
      winterReadingPosition.set(note.querySelector('summary').textContent,Number(control.dataset.chapter));
      for(const other of controls){
        other.setAttribute('aria-pressed',other===control);
        $(other.getAttribute('aria-controls')).hidden=other!==control;
      }
    };
  }
}

function mountWinterResearch(nav){
  if(!winterProfile.researchNotes)return;
  const style=document.createElement('style');
  style.textContent=`
.winter-research {scroll-margin-top:12px}
.winter-research summary {font-weight:650;cursor:pointer}
.winter-research h3 {font-size:14px;margin:14px 0 3px}
.winter-research p {margin:5px 0 10px;color:#2c4c53;overflow-wrap:anywhere}
.winter-research .action {margin:8px 0 2px}
.winter-research .research-switch {display:flex;flex-wrap:wrap;gap:6px;margin:12px 0}
.winter-research .research-switch button {min-height:34px;padding:6px 11px;font-weight:600}
.winter-research .research-switch button[aria-pressed=true] {background:var(--green);border-color:var(--green);color:white}
.winter-research .research-part {padding:0 14px 12px;border:1px solid var(--line);border-radius:8px;background:white}
.winter-research .research-part h3 {color:var(--green);font-size:15px}
.winter-research .research-part p {white-space:pre-line;line-height:1.75;font-size:14px;color:var(--ink)}
.winter-research .research-part .action {line-height:1.45;column-gap:16px;row-gap:0}
.winter-research .research-part p+h3 {border-top:1px solid #e1ede9;padding-top:10px}
.winter-research summary:focus-visible {outline:2px solid var(--green);outline-offset:3px}
.winter-research-table {overflow:auto;margin:7px 0 10px}
.winter-research table {width:100%;min-width:640px;border-collapse:collapse}
.winter-research th,.winter-research td {text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line)}
.winter-research th {background:#edf6f3}
.winter-research .comparison-job {text-align:left;padding:5px 7px}
`;
  document.head.append(style);
  const positions=new Map(reviews.map(r=>[r.idx,r]));
  function showResearch(id){
    if(!positions.has(id))return;
    jump(id);
    $('detail').querySelector('[data-show-research]')?.click();
  }
  for(const [id,note] of Object.entries(winterProfile.researchNotes)){
    if(!note.chapters?.length||!positions.has(id))continue;
    const shortcut=document.createElement('button');
    shortcut.type='button';
    shortcut.className='primary';
    shortcut.textContent=note.title;
    shortcut.onclick=()=>showResearch(id);
    nav.insertBefore(shortcut,nav.querySelector('.sub'));
  }
  const comparison=winterProfile.researchComparison;
  if(!comparison)return;
  const rows=comparison.rows.filter(([id])=>positions.has(id));
  if(!rows.length)return;
  const panel=document.createElement('details');
  panel.className='original-notes winter-research';
  panel.id='winter-project-comparison';
  panel.innerHTML='<summary>'+esc(comparison.title)+'</summary><p>'+esc(comparison.summary)+
    '</p><div class="winter-research-table" tabindex="0" role="region" aria-label="四项实践对照">'+
    '<table><thead><tr><th scope="col">项目</th><th scope="col">能复用</th><th scope="col">单独交付</th>'+
    '<th scope="col">时间</th></tr></thead><tbody>'+
    rows.map(([id,name,reuse,deliverable,time])=>'<tr><td><button type="button" class="comparison-job" data-research-job="'+
      esc(id)+'">'+esc(name)+'</button></td><td>'+esc(reuse)+'</td><td>'+esc(deliverable)+'</td><td>'+
      esc(time)+'</td></tr>').join('')+'</tbody></table></div>'+winterResearchSections(comparison.sections);
  nav.after(panel);
  panel.addEventListener('click',e=>{
    const id=e.target.closest('[data-research-job]')?.dataset.researchJob;
    showResearch(id);
  });
}

function winterInit(){
  const rows=JSON.parse($('winter-psm').textContent);
  const options={winter:'监控岗位',online:'线上／远程',camp:'冬令营与课题',hybrid:'混合办公',platform:'平台投递',official:'官网投递',
    email:'邮件投递 · 新线索',dmLead:'私信咨询 · 新线索',verify:'入口待核',original:'原审核岗位'};
  const kind=$('kind'), nav=$('winter-nav'), originalCount=reviews.length;
  const cutoff=Date.now();
  for(const r of rows){
    r.rev=r.idx;
    r.format=winterFormat(r);
    r.expired=!!r.closed || (!!r.due && Date.parse(r.due)<=cutoff);
    r.days=r.due?Math.ceil((Date.parse(r.due)-cutoff)/86400000):null;
    r.bucket=r.channel==='dm'?'dmLead':r.channel;
    r.deadline=r.due?(r.expired?'已截止 · ':'截止 ')+r.due.slice(0,10)+
      (r.due.includes('T23:59:59')?'':' '+r.due.slice(11,16)):'未见截止时间';
    if(r.closed)r.deadline='已停止招聘';
    r.search=[...r.codes,r.title,r.summary,r.name,r.loc,r.site,r.entry,r.source,r.locator,r.format.label,
      r.label,r.deadline,...Object.values(r.extra)].join(' ').toLowerCase();
    r.jd={status:r.deadline};
  }
  const latest=rows.map(r=>r.seen).sort().at(-1);
  const platform=rows.filter(r=>r.channel==='platform').length;
  const groups={
    online:rows.filter(r=>['remote','possible'].includes(r.format.mode)).length+reviews.filter(r=>winterLegacyMode(r,'online')).length,
    camp:rows.filter(r=>['camp','project'].includes(r.format.program)).length,
    hybrid:rows.filter(r=>r.format.mode==='hybrid').length
  };
  const recent=rows.filter(r=>r.seen===latest);
  const expiry=rows.filter(r=>r.due&&!r.expired&&r.days<=7).sort((a,b)=>a.due.localeCompare(b.due));
  const total=rows.length+originalCount;
  kind.options[0].textContent='全部渠道（'+total+'）';
  kind.querySelector('[value="mail"]').textContent='原邮件草稿（'+reviews.filter(r=>r.to).length+'）';
  kind.querySelector('[value="dm"]').textContent='原微信与私信（'+reviews.filter(r=>!r.to).length+'）';
  for(const [k,label] of Object.entries({...options,latest:'最近一轮有更新',soon:'监控 · 7 天内截止',expired:'监控 · 已截止'})){
    const count=k in groups?groups[k]:k==='original'?originalCount:k==='winter'?rows.length:k==='latest'?recent.length:
      k==='soon'?expiry.length:k==='expired'?rows.filter(r=>r.expired).length:rows.filter(r=>r.bucket===k).length;
    if(count) kind.add(new Option(label+'（'+count+'）',k),kind.querySelector('[value="org"]'));
  }
  $('filter').add(new Option('本人已投','本人已投'));
  $('q').placeholder='输入 PSMWIN 编号、公司、城市或岗位';
  $('fitFilter').options[0].textContent='原批次简历与进展';
  const stamp=latest?latest.slice(0,16).replace('T',' '):'';
  document.querySelector('header .eyebrow').textContent=winterProfile.heading+ '　/　最近岗位更新 '+stamp;
  nav.setAttribute('aria-label','快速筛选');
  for(const [k,label] of [['latest','最近更新 '+recent.length],['platform','平台投递 '+platform],
                         ['online','线上／远程 '+groups.online],['camp','冬令营与课题 '+groups.camp],
                         ['soon','监控临期 · 7 天内 '+expiry.length],['original','原审核 '+originalCount]]){
    if(!kind.querySelector('[value="'+k+'"]')) continue;
    const button=document.createElement('button');
    button.type='button'; button.dataset.scope=k; button.textContent=label;
    button.onclick=()=>{
      $('q').value=$('filter').value=$('fitFilter').value='';
      kind.value=kind.value===k?'':k;
      selected=null; filter(); $('list').scrollTop=0;
    };
    nav.append(button);
  }
  const tip=document.createElement('span');
  tip.className='sub'; tip.textContent='打开链接后请自行投递。审核选择仅保存在当前浏览器，可随时导出。';
  nav.append(tip);
  for(const r of rows) r.recent=r.seen===latest;
  const rank=r=>r.expired?3:r.due&&r.days<=7?0:r.recent?1:2;
  rows.sort((a,b)=>rank(a)-rank(b)||(rank(a)===0?a.due.localeCompare(b.due):0));
  reviews.unshift(...rows);
  mountWinterReviewBatch(reviews,kind,nav);
  mountWinterResearch(nav);
  const fromHash=()=>{
    const id=location.hash.toUpperCase().replace(/^#(JOB-)?/,'');
    return reviews.find(r=>r.winter?r.codes.includes(id):no(r)===id);
  };
  selected=(fromHash()||reviews[0]).idx;
  if(fromHash()) requestAnimationFrame(()=>$('list').querySelector('.active')?.scrollIntoView({block:'nearest'}));
  window.addEventListener('hashchange',()=>{const r=fromHash();if(r)jump(r.idx)});
}

function winterCounts(){
  const rows=reviews.filter(r=>r.winter);
  const sent=reviews.filter(r=>['微信已投','已发送','本人已投'].includes(get(r.idx).state)).length;
  const waiting=rows.filter(r=>!r.expired&&get(r.idx).state==='待审核').length;
  $('review-totals').textContent=reviews.length+' 个岗位　·　监控收录 '+rows.length+
    ' 项　·　监控待审核 '+waiting+' 项　·　共已投 '+sent+' 项';
  for(const b of $('winter-nav').querySelectorAll('button')){
    const on=$('kind').value===b.dataset.scope;
    b.classList.toggle('primary',on); b.setAttribute('aria-pressed',String(on));
  }
}

function winterMatch(r,k,term,f){
  if($('fitFilter').value || (f && get(r.idx).state!==f))return false;
  const channel=!k||k==='winter'||k===r.bucket||winterReviewScopes.get(k)?.has(r.idx)||(k==='latest'&&r.recent)||
    (k==='online'&&['remote','possible'].includes(r.format.mode))||
    (k==='camp'&&['camp','project'].includes(r.format.program))||
    (k==='hybrid'&&r.format.mode==='hybrid')||
    (k==='expired'&&r.expired)||(k==='soon'&&r.due&&!r.expired&&r.days<=7);
  if(!channel)return false;
  return /^psmwin\d+$/.test(term)?r.codes.includes(term.toUpperCase()):r.search.includes(term);
}

function winterButton(r){
  return '<button class="job '+(selected===r.idx?'active':'')+'" data-idx="'+esc(r.idx)+'">'+
    '<span class="meta"><span>'+esc(r.code)+'　'+esc(r.loc)+'</span><span>'+esc(get(r.idx).state)+
    '</span></span><strong>'+esc(r.name)+'</strong><span class="micro"><span class="tag">'+
    esc([r.label,r.format.label].filter(Boolean).join(' · '))+'</span> · '+esc(r.site)+'<span class="tag '+(r.expired?'hold':r.due&&r.days<=7?'urgent':'dim')+
    '">'+esc(r.deadline)+'</span></span></button>';
}

function winterWords(r){
  const position=r.role.includes('实习')?r.role:r.role+'实习';
  const request=winterProfile.greeting+position+
    '。请问目前还在招吗？';
  return {url:r.entry,lookup:[r.extra.author,r.extra.post||r.title].filter(Boolean).join(' '),
    ref:r.source.split('/').pop(),alt:r.name+' '+r.loc+' 实习',
    subject:position+winterProfile.subjectSuffix,
    body:request+'\n'+winterProfile.emailClosing,
    dm:request+winterProfile.dmClosing};
}

function winterDetail(r,draft=null){
  const x=r.extra, words=winterWords(r);
  const row=(k,v)=>v?'<div><dt>'+k+'</dt><dd>'+esc(v)+'</dd></div>':'';
  const label={platform:'前往'+r.site+'岗位页 ↗',official:'打开官方岗位页 ↗',
     email:'核对原帖与邮箱 ↗',dm:'查看招募原帖 ↗',verify:'查看线索来源 ↗'}[r.channel];
  const method={platform:'目前仅收录平台入口。请在岗位页自行完成投递，回来后可标记「本人已投」。',
    official:'请在官网核对在招状态和申请条件，自行提交。',
    email:'请先在公开来源核实招聘方、收件地址和材料要求。',
    dm:'请先核实发帖人身份和招聘渠道。首条建议先询问，不附个人材料。',
    verify:'尚未核实正式投递入口，请先核对原始信息。'}[r.channel];
  let h='<div class="bar"><span class="eyebrow">'+esc(r.code)+'　/　'+esc(r.loc)+
    '</span><span class="pill">'+esc(r.label)+(r.site?' · '+esc(r.site):'')+'</span></div>'+
    '<div class="jobtitle"><h2>'+esc(r.name)+'</h2></div>';
  h+=winterSentBanner(r);
  if(get(r.idx).state==='本人已投')h+='<p class="infobox">本人已标记投递，请避免重复申请。</p>';
  if(r.closed)h+='<p class="holdmsg">本岗位已停止招聘，保留原审核意见和投递记录。</p>';
  else if(r.expired)h+='<p class="holdmsg">所列时间已过，仅供留档。补录以新公告为准。</p>';
  h+='<section class="lookup" id="winter-job-entry"><div class="bar"><div class="sourcehead">';
  if(r.entry)h+=openLink(r.entry,r.expired?'回看原页面 ↗':label,'button sourcelink')+cp('url','复制链接');
  if(r.source&&r.source!==r.entry)h+=openLink(r.source,'原始来源 ↗','button');
  const local=winterProfile.resources?.[r.idx];
  if(local)h+=openLink(local.href,local.label,'button');
  const research=winterProfile.researchNotes?.[r.idx];
  if(research)h+='<button type="button" data-show-research aria-controls="winter-inline-research">查看本条调研</button>';
  h+='</div><strong class="tag '+(r.expired?'hold':r.due&&r.days<=7?'urgent':'')+'">'+
    esc(r.deadline)+'</strong></div><p>'+esc(r.closed?'如有重新开放，以最新招募信息为准。':x.method||method)+'</p>';
  if(r.locator)h+='<p>'+esc(r.locator)+'</p>';
  if(r.source.includes('xiaohongshu.com/explore/')){
    h+='<div class="clue"><p>'+esc(words.lookup)+'</p><div class="row">'+cp('lookup','复制检索词')+
      cp('alt','复制备用检索词')+cp('ref','复制笔记号')+'<span class="micro">'+esc(words.ref)+'</span></div></div>';
  }
  h+='</section><div class="jd"><dl>'+row('实习类型',r.format.label)+row('岗位信息',r.summary||r.title)+
    row('出勤要求',x.conditions)+row('薪资食宿',x.pay)+
    row('分工与考核',x.team)+row('证明与签章',x.proof)+
    row('来源进展',[r.confidence,r.reason,r.published?'发布 '+r.published.slice(0,10):'',
      '收录 '+r.seen.slice(0,16).replace('T',' '),r.codes.length>1?r.codes.join(' → '):''].filter(Boolean).join(' · '))+
    '</dl></div>';
  if(research)h+=winterResearchNote(research);
  if(r.channel==='official'&&draft?.kind==='official-pdf'){
    h+='<section class="fit" id="winter-draft-attachment"><div class="bar"><b>网申简历</b>'+
      openLink(file('简历',draft.filename),'打开所选 PDF ↗','button')+'</div><p>'+esc(draft.why)+'</p></section>';
  }else if(local?.resume){
    const {topic,filename}=local.resume;
    h+='<section class="fit"><div class="bar"><b>课题简历 · '+esc(topic)+'</b>'+
      openLink(file('简历',filename),'查看简历 PDF ↗','button')+'</div>'+
      '<p class="sub">'+esc(filename)+'</p></section>';
  }else if(x.resume){
    const v=reviews.find(a=>!a.winter&&a.variant===x.resume);
    if(v)h+='<section class="fit"><div class="bar"><b>简历参考 · '+esc(v.variantTitle)+'</b>'+
      openLink(file('简历',v.filename),'查看原有 PDF ↗')+'</div><p>'+esc(x.fit||'按岗位要求核对后自行选择。')+
      '</p><div class="sub">仅供参考，未附加或上传。</div></section>';
  }
  if(r.channel==='email'&&(!r.expired||draft)){
    if(draft){
      const sendControl=winterSendLink(r,draft);
      h+='<section class="fit" id="winter-draft-attachment"><div class="bar"><b>投递简历</b>'+
        openLink(file('简历',draft.filename),'打开附件 PDF ↗','button')+'</div>'+
        '<p>'+esc(draft.why)+'</p><p class="sub">'+esc(draft.filename)+'</p></section>'+
        '<section class="block"><div class="bar"><b>本机邮件草稿 · '+(r.expired||sentLog[r.idx]?'留档':'待审核')+'</b>'+cp('email','复制邮箱')+
        '</div><p class="addr">'+esc(draft.to)+'</p><div class="bar"><span>'+esc(draft.subject)+'</span>'+
        cp('subject','复制主题')+'</div><div class="text">'+esc(draft.body)+'</div><div class="row">'+
        sendControl+
        cp('body','复制正文')+'<a class="button" href="'+esc(file('邮件草稿',draft.eml))+
        '" download>下载邮件草稿（含附件）</a></div>'+
        (sendControl?'<p class="sub">在本机弹窗核对并点击「确认发送」，这封邮件就会通过 163 发出。</p>':'')+'</section>';
    }else{
      h+='<section class="block"><div class="bar"><b>邮件参考稿 · 未发送</b>'+cp('subject','复制主题')+
        '</div><p>'+esc(words.subject)+'</p><div class="text">'+esc(words.body)+'</div>'+cp('body','复制正文')+
        '<p class="sub">发送前请核对署名、附件及用人方指定格式。未创建邮箱草稿。</p></section>';
    }
  }
  if(!r.expired&&r.channel==='dm')h+='<div class="block"><b>首条咨询 · 未发送</b><p class="text">'+
    esc(words.dm)+'</p>'+cp('dm','复制咨询文字')+'</div>';
  return h;
}

function winterExport(r){
  return [r.codes.join(' → '),get(r.idx).state,r.loc,r.name,r.label,r.format.label,r.site,r.deadline,
    r.entry||r.locator,get(r.idx).txt].filter(Boolean).join('　');
}
