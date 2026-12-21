// The three review pages share this view. Only the receipt service computes pending work.
function reviewPanel({root, label, describe, backup, exportPending, extras=[], onPending}) {
  function el(tag, id, text='') {
    const e=document.createElement(tag);
    if(id)e.id=id;
    e.textContent=text;
    return e;
  }
  function button(id, text, action) {
    const e=el('button',id,text);
    e.type='button';
    e.onclick=action;
    return e;
  }
  const style=el('style');
  style.textContent=`
    #reviewBar,#transferBox .rvRow{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px}
    #reviewBar{font:13px/1.6 "Microsoft YaHei UI",sans-serif;color:inherit;grid-column:1/-1;min-width:0}
    #reviewBar [hidden],#transferBox [hidden]{display:none!important}
    #reviewBar button,#transferBox button{font:inherit;border:1px solid #b9d6d2;border-radius:8px;color:#164c47;background:#fff;padding:6px 12px;cursor:pointer}
    #reviewBar button:hover,#transferBox button:enabled:hover{background:#e6f6f2;color:#075d54}
    #reviewBar #pendingCount{font-weight:700;font-size:14px}
    #reviewBar #fileStatus{display:inline-flex;gap:6px;align-items:center}
    #reviewBar #fileStatus::before{content:"";width:8px;height:8px;border-radius:50%;background:#9dadb1}
    #reviewBar[data-status="ready"] #fileStatus::before{background:#34c49b}
    #reviewBar[data-status="error"] #fileStatus::before{background:#f3a43b}
    #reviewBar #syncReason{flex-basis:100%;font-size:13px;line-height:1.55}
    #transferBox{margin:auto;width:min(690px,94vw);height:auto;max-height:88vh;box-sizing:border-box;overflow:auto;border:1px solid #c9dad9;border-radius:16px;background:#fff;color:#193338;padding:20px;font:14px/1.65 "Microsoft YaHei UI",sans-serif;text-align:left}
    #transferBox::backdrop{background:#0a252d73}
    #transferBox .rvRow{justify-content:space-between}
    #transferBox .rvButtons{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
    #transferBox h2{font-size:18px;line-height:1.5;margin:0;color:#142f38}
    #transferBox p{font-size:13px;color:#496267;overflow-wrap:anywhere;margin:7px 0}
    #transferBox #syncInfo{border-left:3px solid #168270;padding:8px 12px;background:#f0f8f6;white-space:pre-line}
    #transferBox #transferPreview{width:100%;height:clamp(130px,30vh,320px);box-sizing:border-box;background:#fafcfc;font:14px/1.7 "Microsoft YaHei UI",sans-serif;padding:12px;border:1px solid #d3e3e3;border-radius:8px;color:#17333b;resize:vertical}
    #transferBox #summary{color:white;background:#066e60}
    #transferBox button:disabled{opacity:.48;cursor:default}
    #transferBox #transferStatus{color:#006757}
  `;
  document.head.append(style);
  const bar=el('div','reviewBar'), status=el('span','fileStatus','正在连接本机'),
    time=el('span','syncTime'), count=el('span','pendingCount','待处理 —'),
    reason=el('span','syncReason'), box=el('dialog','transferBox'),
    header=el('div'), title=el('h2','transferTitle',label+' · 审核意见'),
    info=el('p','syncInfo'), message=el('p','transferStatus'), preview=el('textarea','transferPreview'),
    buttons=el('div'), tools=el('div');
  let sync, current=null, savedAt='', savedInfo='', working=false;
  const clock=()=>new Date().toLocaleTimeString('zh-CN',{hour12:false});
  box.setAttribute('aria-labelledby','transferTitle');
  status.setAttribute('role','status');
  message.setAttribute('role','status');
  preview.readOnly=true;
  preview.setAttribute('aria-label','待处理意见预览');
  header.className='rvRow';
  buttons.className=tools.className='rvButtons';
  function download(value,suffix,json=false){
    const mime=json?'application/json':'text/plain';
    const content=json?JSON.stringify(value,null,2):'\ufeff'+value;
    const a=el('a');
    const url=URL.createObjectURL(new Blob([content],{type:mime+';charset=utf-8'}));
    a.download=label+'_'+suffix+'_'+new Date().toISOString().replace(/\D/g,'').slice(0,17)+(json?'.json':'.txt');
    a.href=url;
    try{document.body.append(a);a.click()}finally{a.remove();setTimeout(()=>URL.revokeObjectURL(url),5000)}
  }
  function saveAll(){
    try{download(backup(),'完整审核备份',true);message.textContent='已请求下载完整备份，请妥善保管。'}
    catch{message.textContent='备份失败，请保持页面打开后重试。'}
  }
  function retry(){return sync?.flush()}
  const more=button('moreReviews','更多操作',()=>{
    message.textContent='';
    box.showModal();
    sync?.refresh();
  });
  const retryTop=button('syncReviews','重试同步',retry), safety=button('emergencyBackup','导出备份',saveAll);
  const retryIn=button('retryInPanel','重试同步',retry);
  retryTop.hidden=safety.hidden=retryIn.hidden=reason.hidden=true;
  bar.append(status,time,count,more,retryTop,safety,reason);
  root.replaceChildren(bar);
  header.append(title,button('closeReviews','关闭',()=>box.close()));
  const copy=button('summary','复制待处理意见',async()=>{
    if(!current||working)return;
    const text=current.text;
    working=true;copy.disabled=true;
    try{
      await navigator.clipboard.writeText(text);
      message.textContent='已复制，处理进度保持不变。';
    }catch{
      if(preview.value===text){
        preview.focus();preview.select();
        let ok=false;
        try{ok=document.execCommand('copy')}catch{}
        message.textContent=ok?'已复制，处理进度保持不变。':'无法自动复制，已选中预览，可手动复制。';
      }else message.textContent='意见已更新，请重新核对后复制。';
    }finally{working=false;copy.disabled=!current}
  });
  const save=button('export','导出待处理意见',()=>{
    if(!current)return;
    try{
      if(exportPending)download(exportPending(current.items),'待处理意见',true);
      else download(current.text,'待处理意见');
      message.textContent='已请求下载，处理进度保持不变。';
    }catch{message.textContent='未能下载，请重试或复制预览。'}
  });
  copy.disabled=save.disabled=true;
  buttons.append(copy,save);
  tools.append(button('whole','备份完整审核记录',saveAll),retryIn);
  for(const [name,fn] of extras)tools.append(button('',name,()=>fn({download,close:()=>box.close()})));
  box.append(header,info,buttons,preview,message,tools,el('p','','按实际处理回执统计全部条目。复制、导出和保存复核清单均不改变处理进度。同步后可在 Codex 说「处理最新审核意见」。'));
  document.body.append(box);
  function report(text,problem=false,kind=''){
    if(kind==='saved'){
      savedAt=clock();savedInfo=text;
      time.textContent='最近同步 '+savedAt;
    }
    current=null;
    count.textContent='待处理 —';
    status.textContent=problem?(kind==='receipts'?'回执暂不可用':'本机同步暂停'):text.split(' · ')[0];
    bar.dataset.status=problem?'error':'busy';
    reason.hidden=safety.hidden=!problem;
    retryTop.hidden=retryIn.hidden=!problem||!sync;
    reason.textContent=problem?text+' 请保留当前页面，必要时先备份。':'';
    info.textContent=text;
    copy.disabled=save.disabled=true;
    preview.value=problem?'暂时无法核对待处理意见，可备份完整审核记录。':'正在核对本机处理回执…';
    onPending?.(null);
  }
  function receipts(progress,data){
    const {pending,running,waiting,missing}=progress;
    const rows=new Map((data.reviews||data.review).map(row=>[row.id,row]));
    const items=pending.map(entry=>({...entry,value:rows.get(entry.id)}));
    const text=items.length?[label+'审核增量 · '+items.length+' 项 · 仅供核对，不授权发送',
      ...items.map(describe)].join('\n'):'暂无待处理意见。';
    current=items.length?{items,text}:null;
    status.textContent='已同步至本机';
    bar.dataset.status='ready';
    count.textContent='待处理 '+items.length+' 条';
    retryTop.hidden=retryIn.hidden=safety.hidden=reason.hidden=true;
    const details=[savedInfo+' · '+savedAt,'待处理 '+items.length+' 条 · 处理中 '+running.length+' 条 · 待补充 '+waiting.length+' 条'];
    if(running.length)details.push('处理中　'+running.join('、'));
    if(waiting.length)details.push('待补充　'+waiting.join('、'));
    if(missing.length){
      details.push('同步文件缺少已有回执的编号，未按清空处理　'+missing.join('、'));
      reason.textContent='同步文件缺少 '+missing.length+' 条历史记录，详见更多操作。';
      reason.hidden=false;bar.dataset.status='error';
    }
    info.textContent=details.join('\n');
    if(preview.value!==text)preview.value=text;
    copy.disabled=working||!current;save.disabled=!current;
    onPending?.(pending.map(x=>x.id));
  }
  return options=>{
    sync=window.bindLocalReviews?.({...options,report,receipts});
    if(!sync)report('无法连接同步组件，请先备份并检查本机服务。',true);
    return sync;
  };
}
