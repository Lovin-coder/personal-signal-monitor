function reviewEditorViewport(field){
  return field&&{top:field.scrollTop,left:field.scrollLeft,start:field.selectionStart,
    end:field.selectionEnd,direction:field.selectionDirection,focused:document.activeElement===field};
}

function restoreReviewEditorViewport(field,position){
  if(!field||!position)return;
  if(position.focused&&document.activeElement!==field)field.focus({preventScroll:true});
  if(field.selectionStart!==position.start||field.selectionEnd!==position.end||field.selectionDirection!==position.direction)
    field.setSelectionRange(position.start,position.end,position.direction);
  field.scrollTop=position.top;
  field.scrollLeft=position.left;
}

// A checkpoint tracks the user's state and memo only. Search, ranking, expiry,
// source changes, and alert aliases never create changes on their own.
function reviewDiff(list, baseline, read) {
  const changes=[];
  for(const r of list){
    const value=read(r.idx);
    const pair=[value.state,String(value.txt||'').replace(/\r\n?/g,'\n')];
    const before=baseline[String(r.idx)]||['待审核',''];
    if(before[0]!==pair[0] || before[1]!==pair[1])
      changes.push({r,pair,before});
  }
  return changes;
}

function reviewDeltaText(changes,label='寒假实习'){
  if(!changes.length)return '';
  const lines=[label+'审核增量 · '+changes.length+' 项 · 仅供核对，不授权发送'];
  for(const {r,pair,before} of changes){
    const id=r.winter?r.idx:String(r.idx).padStart(2,'0');
    const action=before[0]===pair[0]?pair[0]+'（改备注）':before[0]+' → '+pair[0];
    lines.push([id,action,r.loc,r.name].filter(Boolean).join('　'));
    if(before[1]!==pair[1])lines.push('  '+(pair[1]?'备注　'+pair[1].replace(/\n/g,'\n  '):'已清空备注'));
  }
  return lines.join('\n');
}

function reviewCheckpoint(base, changes, text, at) {
  const next={...base};
  for(const {r,pair} of changes)next[r.idx]=pair;
  return {base:next,text,at};
}

function mountReviewTransfer({label='寒假实习',format='winter-review/1',anchor='winter-nav'}={}){
  const root=$('summary').parentElement;
  const storageKey=key+'-increment-v1';
  const initial={};
  for(const r of reviews){
    const orig=reviewLog[r.idx]||['待审核',''];
    initial[r.idx]=[sentLog[r.idx]?'已发送':r.manualChannel?'微信已投':orig[0],orig[1]||''];
  }
  let checkpoint={base:initial,text:'',at:''}, working=false, pending=null;
  function readCheckpoint(){
    try{
      const x=JSON.parse(localStorage.getItem(storageKey)||'null');
      if(x&&x.base&&typeof x.base==='object'&&typeof x.text==='string')checkpoint=x;
    }catch{}
  }
  readCheckpoint();
  const diff=()=>reviewDiff(reviews,checkpoint.base,get);
  const newEl=(tag,attrs,txt='')=>Object.assign(document.createElement(tag),attrs,{textContent:txt});
  const box=newEl('details',{id:'transferBox'});
  const title=newEl('summary',{id:'transferTitle'});
  const actions=newEl('div',{className:'action'});
  const hint=newEl('p',{className:'sub'},'增量覆盖全部岗位，只比较状态与备注。成功复制或确认已下载后开始下一批。需要相同内容可重取上次增量，完整导出不会重置进度。');
  const preview=newEl('textarea',{readOnly:true,id:'transferPreview',rows:5});
  preview.setAttribute('aria-label','当前增量预览');
  const info=newEl('p',{className:'sub',id:'transferStatus'});
  info.setAttribute('role','status');
  const syncInfo=newEl('p',{className:'sub',id:'syncInfo'});
  syncInfo.setAttribute('role','status');
  const message=txt=>{info.textContent=txt;pop(txt)};
  const button=(id,txt,fn)=>{const b=newEl('button',{id,type:'button',onclick:fn},txt);actions.append(b);return b};
  const last=button('again','复制上次增量',async()=>{
    if(!checkpoint.text)return;
    const ok=await put(checkpoint.text);
    if(!ok){box.open=true;preview.value=checkpoint.text;preview.select()}
    message(ok?'已复制上次增量':'请在文本框中手动复制上次内容');
  });
  button('whole','下载完整清单',()=>download(summary(),'完整清单'));
  const manual=button('confirmSaved','确认已保存本次下载',()=>{
    if(pending)commit(pending,'已按确认的下载更新进度');
  });
  manual.className='primary';manual.hidden=true;
  const cancel=button('cancelSaved','取消本次下载标记',()=>{
    pending=null;paint();message('仍保留全部未交接的变化');
  });
  box.append(title,hint,preview,actions,info,syncInfo);
  $(anchor).before(box);
  const tip=$(anchor).querySelector('.sub'); if(tip)tip.textContent='仅记录审核选择。点击岗位链接不会自动投递。';
  root.style.flexWrap='wrap';
  async function put(txt){
    try{await navigator.clipboard.writeText(txt);return true}catch{}
    const t=newEl('textarea',{});t.value=txt;t.style.position='fixed';t.style.top='0';
    document.body.append(t);
    try{t.select();return document.execCommand('copy')===true}catch{return false}finally{t.remove()}
  }
  function download(txt,suffix){
    const url=URL.createObjectURL(new Blob(['\ufeff',txt],{type:'text/plain;charset=utf-8'}));
    const a=newEl('a',{href:url,download:label+'_'+suffix+'_'+new Date().toISOString().replace(/\D/g,'').slice(0,17)+'.txt'});
    try{document.body.append(a);a.click()}finally{a.remove();setTimeout(()=>URL.revokeObjectURL(url),5000)}
  }
  function paint(){
    const changes=diff(), n=changes.length;
    $('summary').textContent='复制增量（'+n+'）';
    $('export').textContent='导出增量（'+n+'）';
    $('summary').disabled=$('export').disabled=working||!n;
    last.disabled=!checkpoint.text;
    manual.hidden=cancel.hidden=!pending;
    title.textContent='变更预览与同步　·　'+(n?n+' 项待交接':'暂无变化')+
      (checkpoint.at?'　·　上次 '+checkpoint.at:'');
    preview.value=reviewDeltaText(changes,label)||'目前没有待交接的改动。新岗位尚未审核时不计入增量。';
    for(const b of [$('summary'),$('export'),last])b.style.opacity=b.disabled?'0.52':'1';
  }
  function commit(batch,txt){
    const next=reviewCheckpoint(checkpoint.base,batch.rows,batch.text,new Date().toLocaleString('zh-CN',{hour12:false}));
    try{
      localStorage.setItem(storageKey,JSON.stringify(next));
      checkpoint=next;pending=null;message(txt);
    }catch{box.open=true;message('内容已交付，但浏览器无法保存进度，未清除增量。')}
    paint();
  }
  async function transfer(type){
    if(working)return;
    const rows=diff();if(!rows.length)return;
    const batch={rows,text:reviewDeltaText(rows,label)};
    working=true;paint();
    try{
      if(type==='copy'){
        if(await put(batch.text))commit(batch,'已复制 '+rows.length+' 项，可在此处重取');
        else{box.open=true;preview.value=batch.text;preview.select();message('复制失败，增量已保留。可手动复制或导出。')}
      }else{
        download(batch.text,'审核增量');
        pending=batch;box.open=true;
        message('已请求下载。文件保存成功后，点「确认已保存本次下载」。');
      }
    }catch{box.open=true;message('操作失败，未清除增量')}
    finally{working=false;paint()}
  }
  $('summary').onclick=()=>transfer('copy');
  $('export').onclick=()=>transfer('export');
  // Optional user-granted single-file mirroring. No directory enumeration, server,
  // or automatic access to existing files. The handle lives only in this tab.
  let handle=null, delayed, chain=Promise.resolve(), priorText=null;
  const syncName=label+'_审核同步.json';
  const canSync=typeof window.showSaveFilePicker==='function';
  const syncButton=button('syncReviews','连接本机同步文件',async()=>{
    if(handle){clearTimeout(delayed);queueWrite();await chain;if(!handle)return;handle=null;syncButton.textContent='连接本机同步文件';
      syncInfo.textContent='同步已停止。文件保留上次写入内容。';return}
    try{
      const picked=await window.showSaveFilePicker({suggestedName:syncName,types:[{description:'本地审核状态',accept:{'application/json':['.json']}}]});
      if(picked.name!==syncName)throw Error('name');
      const file=await picked.getFile();
      if(file.size>2000000)throw Error('occupied');
      const existing=await file.text();
      if(existing){
        const old=JSON.parse(existing);
        if(old.format!==format||old.batch!==key||!Array.isArray(old.reviews))throw Error('occupied');
        const now=mirror();
        if(JSON.stringify(old.reviews)!==JSON.stringify(now.reviews)&&
           !confirm('已有同批次的同步文件，内容不同。用当前页面的审核选择和备注覆盖这份同步文件吗？'))return;
      }
      handle=picked;priorText=existing;syncButton.textContent='停止本机同步';queueWrite();
    }catch(err){syncInfo.textContent=err.name==='AbortError'?'已取消，不会同步。':'未连接。请选择专用文件名 '+syncName+'，或使用复制增量。'}
  });
  const guidance='可选。仅在本标签页打开期间写入你选择的 '+syncName+'。建议放在 personal-signal-monitor 的 runtime 目录。只同步审核状态和备注，不含附件、邮件或联系方式字段。备注如含私人信息也会原样保存。不会自动发信。';
  syncInfo.textContent=canSync?guidance:'当前浏览器未开放文件写入。可复制增量，或导出后由 Codex 读取。';
  syncButton.hidden=!canSync;
  if(canSync){
    root.append(syncButton);
    syncButton.onclick=((connect)=>async()=>{box.open=true;await connect()})(syncButton.onclick);
  }
  function mirror(){
    return {format,batch:key,updated:new Date().toISOString(),reviews:reviews.map(r=>{
      const {state,txt}=get(r.idx);
      return {id:String(r.idx),state,txt:txt||''};
    }).filter(r=>r.state!=='待审核'||r.txt)};
  }
  function queueWrite(){
    if(!handle)return;
    const dest=handle;
    syncInfo.textContent='正在保存到本机…';
    chain=chain.then(async()=>{
      if(handle!==dest)return;
      const existing=await (await dest.getFile()).text();
      if(existing!==priorText)throw Error('conflict');
      const content=JSON.stringify(mirror(),null,2);
      if(handle!==dest)return;
      const out=await dest.createWritable();
      try{await out.write(content);await out.close()}catch(err){try{await out.abort()}catch{}throw err}
      priorText=content;
      if(handle===dest)syncInfo.textContent='已同步至 '+syncName+' · '+new Date().toLocaleTimeString('zh-CN')+'。关闭或刷新页面后需重新连接。';
    }).catch(()=>{
      if(handle!==dest)return;
      handle=null;syncButton.textContent='连接本机同步文件';
      syncInfo.textContent='文件已被其他窗口更改或写入失败。已暂停同步，本页增量保留。';
    });
  }
  function changed(){
    paint();
    if(handle){clearTimeout(delayed);syncInfo.textContent='有改动待保存…';delayed=setTimeout(queueWrite,450)}
  }
  document.addEventListener('input',ev=>{if(ev.target.id==='memo')changed()});
  document.addEventListener('click',ev=>{if(ev.target.closest('[data-state]'))changed()});
  window.addEventListener('storage',e=>{if(e.key===storageKey){readCheckpoint();paint()}});
  paint();
  return changed;
}
