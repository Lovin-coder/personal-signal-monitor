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
  $('stored').textContent=storageOK?'自动保存在本浏览器 · 建议导出备份':'浏览器存储异常，请先导出再关闭';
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
  return ['岗位审核清单 · 仅供本人核对',...reviews.map(r=>[r.idx,r.name,r.batch,
    get(r.idx).state,get(r.idx).txt,r.due||'截止待核',r.extra.entry||r.url||r.locator].join('　'))].join('\n');
}
function make(tag,text,cl=''){
  const el=document.createElement(tag);
  el.textContent=text;el.className=cl;
  return el;
}
const badge=(text,cl='')=>make('span',text,'badge '+cl);
const stamp=t=>t?t.slice(0,16).replace('T',' '):'';
const priority=r=>r.extra.priority||r.summary?.match(/^P[012]/)?.[0]||'';
const closed=r=>r.revision==='recruitment_closed'||(r.due&&Date.parse(r.due)<=Date.now());
const soon=r=>!closed(r)&&r.due&&Date.parse(r.due)-Date.now()<=7*86400000;
const applied=r=>['已投','跟进中'].includes(get(r.idx).state);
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
  if(!r.due)return '截止待核';
  return (closed(r)?'已过期 · ':'截止 ')+stamp(r.due);
}
function drawList(keep=false){
  const q=$('query').value.toLowerCase().trim().split(/\s+/);
  const subset=reviews.filter(r=>{
    const range=$('period').value;
    if(range==='changed'?!updated(r):range&&Date.parse(r.seen)<Date.now()-Number(range)*86400000)return false;
    if($('task').value&&!r.tasks.includes($('task').value))return false;
    if($('status').value&&get(r.idx).state!==$('status').value)return false;
    const text=[r.name,r.key,r.summary,r.alert,r.idx,get(r.idx).txt,...Object.values(r.extra)].join(' ').toLowerCase();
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
    const head=make('div','','row'), foot=make('div','','row');
    head.append(make('span',[r.idx,...r.tasks,priority(r)].filter(Boolean).join(' · ')),badge(get(r.idx).state,'good'));
    foot.append(make('span',deadline(r),soon(r)?'badge warn':''),make('span',updated(r)?'审核后有更新':r.official?'一手来源':'待核实'));
    button.append(head,make('strong',r.title),foot);
    button.onclick=()=>{current=r;drawList();detail()};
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
function link(text,url,primary=false){
  const a=make('a',text+' ↗','link'+(primary?' primary':''));
  a.href=url;a.target='_blank';a.rel='noopener noreferrer';
  $('links').append(a);
}
function detail(){
  const r=current;
  for(const id of ['tags','org','facts','links','hint'])$(id).replaceChildren();
  $('title').textContent=r?r.title:'暂无匹配岗位';
  $('review').hidden=!r;
  if(!r)return;
  $('tags').append(...r.tasks.map(t=>badge(labels[t])),badge(r.official?'一手来源':'转述待核',r.official?'good':'warn'),badge(deadline(r),closed(r)||soon(r)?'warn':''));
  if(priority(r))$('tags').append(badge(priority(r)));
  $('org').textContent=[r.org,r.batch,r.loc,r.role].filter(Boolean).join('  /  ');
  const fact=(title,value)=>{
    if(!value)return;
    const p=make('p','');p.append(make('b',title),value);$('facts').append(p);
  };
  if(updated(r))fact('审核后有更新','保留上次选择，请重新核对岗位变化。');
  fact('岗位信息',r.summary||'详情待核');
  fact('匹配依据',r.extra.fit);
  fact('资格与考核',r.extra.conditions);
  fact('待核事项',r.extra.verify);
  fact('报名方式',r.extra.method);
  fact('变化记录',r.revision);
  fact('线索定位',r.locator);
  $('facts').append(make('p',[r.published?'发布 '+r.published.slice(0,10):'未标发布日期','首次收录 '+stamp(r.seen),
    r.seen!==r.updated?'证据更新 '+stamp(r.updated):''].filter(Boolean).join('　·　'),'small'));
  const entry=r.extra.entry;
  if(entry&&!closed(r))link('打开报名入口',entry,true);
  if(r.url&&(r.url!==entry||closed(r)))link((r.official?'查看一手来源':'查看线索来源')+' · '+new URL(r.url).hostname,r.url,!entry);
  $('hint').textContent=closed(r)?'已过记录期限或停止招募，仍可记录投后跟进。':
    entry?'提交前请核实批次、岗位、限报数量与受理状态。':'尚未单独核实报名入口，请从来源核对受理状态和申请方式。';
  $('memo').value=get(r.idx).txt;
  paintChoice();saved();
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
const transferChanged=mountReviewTransfer({label:'岗位投递',format:'job-review/1',anchor:'tabs'});
window.addEventListener('storage',e=>{
  if(!e.key?.startsWith(key+'-JOB'))return;
  const id=e.key.slice(key.length+1);
  loadReview(id);drawList(true);detail();
  transferChanged();
});
window.addEventListener('focus',()=>{drawList(true);detail()});
refresh();
