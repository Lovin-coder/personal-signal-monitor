const winterProfile=JSON.parse(document.getElementById('winter-profile').textContent);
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
  const channel=!k||k==='winter'||k===r.bucket||(k==='latest'&&r.recent)||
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

function winterDetail(r){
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
  if(get(r.idx).state==='本人已投')h+='<p class="infobox">本人已标记投递，请避免重复申请。</p>';
  if(r.closed)h+='<p class="holdmsg">本岗位已停止招聘，保留原审核意见和投递记录。</p>';
  else if(r.expired)h+='<p class="holdmsg">所列时间已过，仅供留档。补录以新公告为准。</p>';
  h+='<section class="lookup"><div class="bar"><div class="sourcehead">';
  if(r.entry)h+=openLink(r.entry,r.expired?'回看原页面 ↗':label,'button sourcelink')+cp('url','复制链接');
  if(r.source&&r.source!==r.entry)h+=openLink(r.source,'原始来源 ↗','button');
  const local=winterProfile.resources?.[r.idx];
  if(local)h+=openLink(local.href,local.label,'button');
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
  if(x.resume){
    const v=reviews.find(a=>!a.winter&&a.variant===x.resume);
    if(v)h+='<section class="fit"><div class="bar"><b>简历参考 · '+esc(v.variantTitle)+'</b>'+
      openLink(file('简历',v.filename),'查看原有 PDF ↗')+'</div><p>'+esc(x.fit||'按岗位要求核对后自行选择。')+
      '</p><div class="sub">仅供参考，未附加或上传。</div></section>';
  }
  if(!r.expired&&r.channel==='email'){
    h+='<section class="block"><div class="bar"><b>邮件参考稿 · 未发送</b>'+cp('subject','复制主题')+
      '</div><p>'+esc(words.subject)+'</p><div class="text">'+esc(words.body)+'</div>'+cp('body','复制正文')+
      '<p class="sub">发送前请核对署名、附件及用人方指定格式。未创建邮箱草稿。</p></section>';
  }
  if(!r.expired&&r.channel==='dm')h+='<div class="block"><b>首条咨询 · 未发送</b><p class="text">'+
    esc(words.dm)+'</p>'+cp('dm','复制咨询文字')+'</div>';
  return h;
}

function winterExport(r){
  return [r.codes.join(' → '),get(r.idx).state,r.loc,r.name,r.label,r.format.label,r.site,r.deadline,
    r.entry||r.locator,get(r.idx).txt].filter(Boolean).join('　');
}
