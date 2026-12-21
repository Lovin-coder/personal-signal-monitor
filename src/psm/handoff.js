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

function mountReviewTransfer({label='寒假实习',format='winter-review/1',anchor='winter-nav'}={}){
  const root=$('reviewTools');
  const tip=$(anchor).querySelector('.sub');
  if(tip)tip.textContent='仅记录审核选择。点击岗位链接不会自动投递。';
  const byId=new Map(reviews.map(r=>[String(r.idx),r]));
  function describe({id,value,changed,before}){
    const r=byId.get(id);
    const action=changed.includes('state')?(before?.state||'待审核')+' → '+value.state:
      value.state+(changed.includes('txt')?'（改备注）':'（材料标记变化）');
    const lines=[[id,action,r?.loc,r?.name].filter(Boolean).join('　')];
    if(changed.includes('txt'))lines.push('  '+(value.txt?'备注　'+value.txt.replace(/\r?\n/g,'\n  '):'已清空备注'));
    if(changed.includes('materials'))lines.push('  材料　'+
      (Object.hasOwn(value,'materials')?(value.materials||'已取消准备'):'原记录缺少材料字段，待核实'));
    return lines.join('\n');
  }
  function mirror(){
    return {format,batch:key,updated:new Date().toISOString(),reviews:reviews.map(r=>{
      const {state,txt,materials}=get(r.idx);
      const reviewed=format==='job-review/1'?records.has(r.idx):
        typeof note!=='undefined' && Object.hasOwn(note,r.idx);
      if(!reviewed && state==='待审核' && !txt && !materials)return null;
      return {id:String(r.idx),state,txt:txt||'',materials:materials||''};
    }).filter(Boolean)};
  }
  function restore(data){
    const byId=new Map(data.reviews.map(item=>[item.id,item]));
    for(const r of reviews){
      const item=byId.get(String(r.idx))||{state:'待审核',txt:''};
      const old=get(r.idx);
      if(old.state===item.state && (old.txt||'')===item.txt &&
          (old.materials||'')===(item.materials||''))continue;
      const value={...old,state:item.state,txt:item.txt,materials:item.materials||''};
      if(format==='job-review/1'){
        records.set(r.idx,value);
        localStorage.setItem(key+'-'+r.idx,JSON.stringify(value));
      }else{
        note[r.idx]=value;
      }
    }
    if(format==='job-review/1'){
      drawList(true);detail();drawBatch();
    }else{
      localStorage.setItem(key,JSON.stringify(note));
      filter(true);
    }
  }
  const bind=reviewPanel({root,label,describe,backup:mirror,
    extras:[['下载完整清单 TXT',({download})=>download(summary(),'完整清单')]]});
  const sync=bind({
    snapshot:mirror,restore,storageKey:key,
    pristine:()=>format==='job-review/1'?records.size===0:!reviews.some(r=>{
      if(!Object.hasOwn(note,r.idx))return false;
      const v=get(r.idx), orig=reviewLog[r.idx]||['待审核',''];
      const state=sentLog[r.idx]?'已发送':r.manualChannel?'微信已投':orig[0];
      return v.state!==state || v.txt!==(orig[1]||'') || v.materials;
    })
  });
  function changed(){sync?.changed()}
  document.addEventListener('input',ev=>{if(ev.target.id==='memo')changed()});
  document.addEventListener('click',ev=>{if(ev.target.closest('[data-state]'))changed()});
  return changed;
}
