(async (task, full=false, io=tools, spansOnly=false) => {
  // Work from the parent workspace. Keep private thread and path bindings local.
  const allowed=new Set(['hainan666','sichuan_talent_introduction','winter_internship',
    'bank_and_cmb_internship','state_owned_recruitment','high_match_job_scan','interview_inbox']);
  if(!allowed.has(task))throw Error('Unknown PSM task');
  const source=await io.exec_command({
    cmd:"Get-Content -Raw -Encoding UTF8 -ErrorAction Stop -LiteralPath personal-signal-monitor/config/local.audit.json"
  });
  let binding;
  try{
    if(source.exit_code!==0)throw Error();
    binding=JSON.parse(source.output);
  }catch{
    throw Error("Local audit configuration unavailable");
  }
  const threadId=binding?.threads?.[task], cwd=binding?.cwd;
  const since=Date.parse(binding?.since)/1000, until=Date.parse(binding?.until)/1000;
  if(typeof threadId!=='string'||!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(threadId)||
     typeof cwd!=='string'||!cwd.trim()||!(since<until)||
     ![binding.since,binding.until].every(x=>typeof x==='string'&&/(?:Z|[+-]\d\d:\d\d)$/.test(x)))
    throw Error("Missing or invalid local audit binding");
  const stats={task,turns:0,added:0,updated:0,unchanged:0};
  const spans=[];
  async function read(opts){
    const r=await io.mcp__codex_app__read_thread({threadId,hostId:'local',includeOutputs:false,
        turnLimit:full?10:2,itemLimit:100,maxOutputCharsPerItem:0,...opts});
    if(r.isError)throw Error("Local thread metadata inaccessible");
    return JSON.parse(r.content[0].text);
  }
  let cursor, done=false;
  do{
    const page=await read(cursor?{cursor}:{});
    if(page.thread?.id!==threadId || page.thread.cwd!==cwd)throw Error("Wrong project");
    const rows=[];
    for(const t of page.turns){
      if(!t.startedAt)continue;
      if(t.startedAt<since){done=true;break}
      if(t.startedAt>=until || !t.completedAt)continue;
      let part=t;
      const batch=[];
      let interactive=false;
      do{
        for(const item of part.items){
          if(item.type==='userMessage')interactive=true;
          if(item.type!=='mcpToolCall'||item.server==='codex_app')continue;
          const {id,server,tool,status}=item;
          batch.push({id,server,tool,status,started:t.startedAt});
        }
        if(!part.nextItemCursor)break;
        part=await read({itemCursor:part.nextItemCursor});
        if(part.threadId!==threadId||part.turnId!==t.id)throw Error("Pagination mismatch");
      }while(true);
      if(!interactive){
        if(spansOnly){
          const xhs=new Set(batch.filter(b=>/^(?:mcp__)?xiaohongshu(?:_b)?$/.test(b.server)).map(b=>b.id));
          spans.push([t.startedAt,t.completedAt,xhs.size]);
        }else{stats.turns++;rows.push(...batch)}
      }
    }
    for(let i=0;i<rows.length;i+=30){
      const j=JSON.stringify(rows.slice(i,i+30));
      if(!/^[A-Za-z0-9_.,":{}\[\]-]+$/.test(j))throw Error("Unexpected metadata");
      const r=await io.exec_command({cmd:"'"+j+"' | python -B -X utf8 personal-signal-monitor/tools/trial_audit.py capture "+task+" -"});
      if(r.exit_code!==0)throw Error("Unable to record audit batch");
      const a=JSON.parse(r.output);
      for(const k of ['added','updated','unchanged'])stats[k]+=a[k];
    }
    cursor=page.page.nextCursor;
  }while(full&&cursor&&!done);
  return spansOnly?spans:stats;
})
