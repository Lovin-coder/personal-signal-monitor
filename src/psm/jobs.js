'use strict';
const $=id=>document.getElementById(id);
const reviews=JSON.parse($('job-data').textContent);
const key='psm-jobs-v1', reviewLog={}, sentLog={};
const labels={SC:'四川人才引进',SOE:'央国企及银行',FIT:'高匹配扫描'};
const states=['待审核','拟投','需核实','暂缓','已投','跟进中','不投','已结束'];
const get=id=>records.get(id)||{state:'待审核',txt:''};
const records=new Map();
let active='当前机会', current=null, visible=[], lastIndex=0, timer, storageOK=true;
function pop(text){
  $('notice').textContent=text;
  clearTimeout(timer);
  timer=setTimeout(()=>$('notice').textContent='',3200);
}
function loadReview(id){
  try{
    const x=JSON.parse(localStorage.getItem(key+'-'+id)||'null');
    if(!x)records.delete(id);
    else if(states.includes(x.state)&&typeof x.txt==='string')records.set(id,x);
    else throw Error('unknown review');
  }catch{storageOK=false}
}
function saved(){
  $('stored').classList.toggle('alert',!storageOK);
  $('stored').textContent=storageOK?'浏览器副本已保存':'浏览器存储异常，请先导出再关闭';
}
function changeReview(patch){
  const data={...get(current.idx),...patch};
  records.set(current.idx,data);
  try{localStorage.setItem(key+'-'+current.idx,JSON.stringify(data))}catch{storageOK=false}
  saved();
  // Finish the selected record even when a new choice removes it from the filter.
  drawList(true);
  paintChoice();
}
function summary(){
  return ['岗位审核清单 · 仅供本人核对',...reviews.map(r=>{
    const application=!closed(r)&&r.extra.entry?[entryTitle(r),r.extra.entry,r.extra.method]:
      [closed(r)?'历史来源':'入口待核',entryEvidence(r)?.url||r.url||r.locator,r.extra.verify];
    return [r.idx,r.name,r.batch,get(r.idx).state,get(r.idx).txt,get(r.idx).materials,r.due||'截止待核',
      ...application].filter(Boolean).join('　');
  })].join('\n');
}
function make(tag,text,cl=''){
  const el=document.createElement(tag);
  el.textContent=text;el.className=cl;
  return el;
}
const badge=(text,cl='')=>make('span',text,'badge '+cl);
function entryTitle(row){
  if(row.extra.entry_kind==='direct')return '打开投递入口';
  if(row.extra.entry_kind==='instructions')return '查看投递方式';
  return '查看报名入口';
}
function entryEvidence(row){
  if(row.extra.entry_source)return {url:row.extra.entry_source,label:'查看渠道依据'};
  if(row.extra.official_reference)return {url:row.extra.official_reference,label:closed(row)?'查看历史公告':'核对官方渠道'};
  if(!row.url||!row.official)return null;
  return {url:row.url,label:'查看一手来源'};
}
const stamp=t=>t?t.slice(0,16).replace('T',' '):'';
const priority=r=>r.extra.priority||r.summary?.match(/^P[012]/)?.[0]||'';
const codeOnly=/^[A-Z]*\d[A-Z\d_-]*$/i;
const jobCode=r=>r.details?.job_code||(codeOnly.test(r.role)?r.role:'');
function jobTitle(r){
  if(r.details?.role_name)return r.details.role_name;
  if(r.role&&!codeOnly.test(r.role))return r.role.replace(/\(([^()]*)\)/g,'（$1）');
  const title=r.title.replace(/^[^｜|]+[｜|]\s*/,'').trim();
  return title.split(/\s+/).filter(word=>word!==jobCode(r)).join(' ')||title||r.title;
}
function jobLocation(r){
  if(!r.loc)return '地点待核';
  const prefix=r.title.match(/^([^｜|]+)[｜|]/)?.[1];
  if(prefix?.startsWith(r.loc)&&/待确认|待核/.test(prefix)&&!/待确认|待核/.test(r.loc)){
    return r.loc+'（待确认）';
  }
  return r.loc;
}
const closed=r=>r.revision==='recruitment_closed'||(r.due&&Date.parse(r.due)<=Date.now());
const soon=r=>!closed(r)&&r.due&&Date.parse(r.due)-Date.now()<=7*86400000;
const applied=r=>!!sentLog[r.idx]||['已投','跟进中'].includes(get(r.idx).state);
const archived=r=>closed(r)||['不投','已结束'].includes(get(r.idx).state);
const pending=r=>!archived(r)&&!applied(r);
const version=r=>JSON.stringify([r.fp,r.extra]);
const updated=r=>get(r.idx).fp&&get(r.idx).fp!==version(r);
const groups={
  '当前机会':pending,
  '7 天内截止':r=>pending(r)&&soon(r),
  '有报名入口':r=>pending(r)&&r.extra.entry,
  '拟投':r=>pending(r)&&get(r.idx).state==='拟投',
  '已投与跟进':applied,
  '归档':r=>archived(r)&&!applied(r),
  '全部':()=>true
};
function deadline(r){
  if(r.revision==='recruitment_closed')return '已停止招募';
  if(r.official&&r.details?.application_period==='截止冲突待核')return '截止冲突待核';
  if(!r.due&&r.official&&r.details?.application_period==='额满即止')return '额满即止';
  if(!r.due)return '截止待核';
  const shown=r.due.endsWith('T23:59:59+08:00')?r.due.slice(0,10):stamp(r.due);
  return (closed(r)?'已过期 · ':'截止 ')+shown;
}
function drawList(keep=false){
  const q=$('query').value.toLowerCase().trim().split(/\s+/);
  const subset=reviews.filter(r=>{
    const range=$('period').value;
    if(range==='changed'?!updated(r):range&&Date.parse(r.seen)<Date.now()-Number(range)*86400000)return false;
    if($('task').value&&!r.tasks.includes($('task').value))return false;
    if($('status').value&&get(r.idx).state!==$('status').value)return false;
    const text=[r.name,r.key,r.summary,r.alert,r.idx,get(r.idx).txt,
      ...Object.values(r.extra),...Object.values(r.details||{})].join(' ').toLowerCase();
    return q.every(w=>text.includes(w));
  });
  $('tabs').replaceChildren();
  for(const [name,predicate] of Object.entries(groups)){
    const button=make('button',name);
    button.append(make('b',subset.filter(predicate).length));
    button.setAttribute('aria-pressed',name===active);
    button.onclick=()=>{active=name;refresh()};
    $('tabs').append(button);
  }
  const order=$('sort').value;
  visible=subset.filter(groups[active]).sort((a,b)=>{
    if(order==='due'||active==='7 天内截止'){
      const diff=(a.due||'z').localeCompare(b.due||'z');if(diff)return diff;
    }else if(order==='priority'){
      const diff=(priority(a)||'z').localeCompare(priority(b)||'z');if(diff)return diff;
    }
    return b.updated.localeCompare(a.updated)||b.idx.localeCompare(a.idx,'en',{numeric:true});
  });
  if(!keep&&!visible.includes(current))current=visible[0]||null;
  $('count').textContent=active+' · '+visible.length;
  const list=$('list'), top=list.scrollTop;
  list.replaceChildren();
  for(const r of visible){
    const button=make('button','');
    button.setAttribute('aria-current',current===r);
    const head=make('div','','row'), identity=make('div','','job-list-identity'), foot=make('div','','row');
    head.append(make('span',[r.idx,...r.tasks,priority(r)].filter(Boolean).join(' · ')),badge(sentLog[r.idx]?'已发送':get(r.idx).state,'good'));
    identity.append(make('span',r.org||'单位待核','job-unit'),make('span',jobLocation(r),'job-place'));
    if(jobCode(r))identity.append(make('span','岗位号 '+jobCode(r),'job-code'));
    foot.append(make('span',deadline(r),soon(r)?'badge warn':''),make('span',updated(r)?'审核后有更新':r.official?'一手来源':'待核实'));
    button.append(head,make('strong',jobTitle(r)),identity,foot);
    button.onclick=()=>{
      const hadFocus=document.activeElement===button;
      current=r;drawList();detail();
      if(hadFocus)list.querySelector('[aria-current=true]')?.focus({preventScroll:true});
    };
    list.append(button);
  }
  if(!visible.length)list.append(make('p','暂无符合条件的岗位，可切换清单或重置筛选。','empty'));
  list.scrollTop=top;
  const index=visible.indexOf(current);
  if(index>=0)lastIndex=index;
  $('prev').disabled=lastIndex===0||!visible.length;
  $('next').disabled=(index<0?lastIndex:index+1)>=visible.length;
  $('number').textContent=current?[current.idx,current.alert,index<0?'已移出当前筛选':(index+1)+' / '+visible.length].filter(Boolean).join(' · '):'';
}
function paintChoice(){
  for(const b of $('states').children)b.setAttribute('aria-pressed',b.dataset.state===get(current.idx).state);
}
function link(text,url,primary=false,container=$('links')){
  const a=make('a',text+' ↗','link'+(primary?' primary':''));
  a.href=url;a.target='_blank';a.rel='noopener noreferrer';
  container.append(a);
}
function factList(rows,layout='fact-list'){
  const facts=make('dl','',layout);
  for(const [label,value,style] of rows){
    if(!value)continue;
    const item=make('div','',style);
    item.append(make('dt',label),make('dd',value));
    facts.append(item);
  }
  return facts;
}
function factSection(heading,rows,layout,description=''){
  const facts=factList(rows,layout);
  if(!facts.childElementCount&&!description)return;
  const section=make('section','','job-section');
  section.append(make('h3',heading));
  if(facts.childElementCount)section.append(facts);
  if(description)section.append(make('p',description,'job-description'));
  $('facts').append(section);
}
function showJobFacts(r){
  const d=r.details||{}, x=r.extra;
  const batch=r.batch.replace(/^(\d{4}届)待核(?=\S)/,'$1资格待核 · ').replace(/^(\d{4}届)(?=\d{4}年)/,'$1 · ');
  if(updated(r))$('facts').append(make('p','岗位资料有更新，请复核上次的判断。','review-update'));
  factSection('岗位概况',[
    ['招聘批次',batch],['岗位编号',jobCode(r)],['招聘人数',d.headcount],
    ['招聘性质',d.employment],['薪酬参考',d.pay],
    ['招募状态',closed(r)?deadline(r):d.availability,'availability-field']
  ],'overview-fields',d.duties||r.summary||'岗位内容待核。');
  factSection('匹配与待核',[
    ['匹配依据',x.fit],['优先核实',x.verify]
  ],'fact-list decision-fields');
  factSection('资格与考核',[
    ['学历学位',d.degree],['专业要求',d.major],['届别与证书',d.graduation],
    [d.degree||d.major||d.graduation||d.assessment?'其他条件':'资格与考核',d.requirements||x.conditions],
    ['考核安排',d.assessment],['往届笔试',d.exam_reports],['备考建议',d.practice],
    ['公示样本',d.competition],['限报规则',d.choice_limit]
  ]);
  $('applicationFacts').append(factList([
    ['报名时间',d.application_period|| (r.due?deadline(r)+'（北京时间）':'')],
    ['办理方式',x.method],['申请材料',d.materials]
  ]));
  $('sourceFacts').append(factList([
    ['证据说明',d.evidence],['采集摘要',d.duties?r.summary:''],['线索定位',r.locator],['变化记录',r.revision],
    ['采集时的标题',r.title],['发布日期',r.published?.slice(0,10)||'未标注'],
    ['首次收录',stamp(r.seen)],['证据更新',r.seen!==r.updated?stamp(r.updated):'']
  ]));
  if(d.history_notice)link('往届招聘通知',d.history_notice,false,$('sourceFacts'));
  if(d.history_report)link('往届个人经历',d.history_report,false,$('sourceFacts'));
  if(d.history_context)link('九院其他面经（所别未明）',d.history_context,false,$('sourceFacts'));
  if(d.results_url)link('测试成绩公示',d.results_url,false,$('sourceFacts'));
  if(d.offer_url)link('拟录用公示',d.offer_url,false,$('sourceFacts'));
}
function detail(){
  const r=current;
  const memo=$('memo'), id=r?.idx||'';
  const sameRecord=memo.dataset.reviewId===id;
  const position=sameRecord?reviewEditorViewport(memo):null;
  memo.dataset.reviewId=id;
  for(const id of ['tags','org','facts','applicationFacts','sourceFacts','links','hint'])$(id).replaceChildren();
  for(const id of ['application','sourceHistory','toReview'])$(id).hidden=!r;
  if(!sameRecord)$('sourceHistory').open=false;
  $('title').textContent=r?jobTitle(r):'暂无匹配岗位';
  $('review').hidden=!r;
  if(!r)return;
  $('tags').append(...r.tasks.map(t=>badge(labels[t])),badge(r.official?'一手来源':'转述待核',r.official?'good':'warn'),badge(deadline(r),closed(r)||soon(r)?'warn':''));
  if(priority(r))$('tags').append(badge(priority(r)));
  $('org').append(make('span',r.org||'单位待核','job-unit'),make('span',jobLocation(r),'job-place'));
  showJobFacts(r);
  const entry=r.extra.entry;
  const action=entry&&!closed(r);
  if(action)link(entryTitle(r),entry,true);
  if(guides[r.idx])link(guides[r.idx].label,encodeURIComponent(guides[r.idx].file)+'#'+r.idx);
  showMailActions(r);
  const evidence=entryEvidence(r);
  if(evidence&&(!action||evidence.url!==entry)){
    link(evidence.label+' · '+new URL(evidence.url).hostname,evidence.url);
  }
  if(r.url&&r.url!==evidence?.url&&(!action||r.url!==entry)){
    link(r.official?'原始证据':'转载线索 · 仅供溯源',r.url,false,$('sourceFacts'));
  }
  $('hint').textContent=closed(r)?'已过记录期限或停止招募，仍可记录投后跟进。':
    entry?'提交前请核实批次、岗位、限报数量与受理状态。':'入口待核。请从可追溯的来源确认办理方式和受理状态。';
  const text=get(r.idx).txt;
  if(!sameRecord||memo.value!==text)memo.value=text;
  if(sameRecord)restoreReviewEditorViewport(memo,position);
  else{memo.setSelectionRange(0,0);memo.scrollTop=memo.scrollLeft=0}
  paintChoice();saved();showMaterials(r);
}
function refresh(){current=null;drawList();$('list').scrollTop=0;detail()}
function step(n){
  const i=visible.indexOf(current);
  current=visible[i<0?Math.min(lastIndex,visible.length)+Math.min(n,0):i+n];
  drawList();detail();
  $('list').querySelector('[aria-current=true]')?.scrollIntoView({block:'nearest'});
}
for(const r of reviews)loadReview(r.idx);
for(const state of states){
  $('status').append(new Option(state,state));
  const b=make('button',state);b.dataset.state=state;
  b.onpointerdown=e=>{if(e.button===0&&document.activeElement===$('memo'))e.preventDefault()};
  b.onclick=()=>{changeReview({state,fp:version(current)});detail()};
  $('states').append(b);
}
$('memo').oninput=e=>changeReview({txt:e.target.value});
$('prev').onclick=()=>step(-1);$('next').onclick=()=>step(1);
for(const id of ['task','query','sort'])$(id).oninput=refresh;
$('status').oninput=()=>{active='全部';refresh()};
$('period').oninput=()=>{if($('period').value==='changed')active='全部';refresh()};
$('reset').onclick=()=>{
  for(const id of ['task','query','status','period'])$(id).value='';
  $('sort').value='recent';active='当前机会';refresh();
};
$('caption').textContent='本机公开岗位 · 北京时间 · '+reviews.length+' 个岗位 · 刷新页面查看新收录';
