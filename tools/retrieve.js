(// Load as a function in Codex Code Mode. Each instance lasts for one exec cell.
// Only sanitized public fields cross the RPC boundary; ephemeral handles stay here.
(task, io = tools, announcementGap = '') => {
  const handles = new Map();
  const utf8 = s => encodeURIComponent(s).replace(/%([a-f\d]{2})/gi, (_,v)=>String.fromCharCode(parseInt(v,16)));
  const b64 = bytes => {
    const map='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
    let out='';
    for(let i=0;i<bytes.length;i+=3){
      const n=bytes.charCodeAt(i)<<16|bytes.charCodeAt(i+1)<<8|bytes.charCodeAt(i+2);
      out+=map[n>>18]+map[n>>12&63]+(i+1<bytes.length?map[n>>6&63]:'=')+(i+2<bytes.length?map[n&63]:'=');
    }
    return out;
  };
  async function rpc(req) {
    const bytes=utf8(JSON.stringify(req));
    if(bytes.length>18000)throw Error("PSM input too large");
    const cmd="$OutputEncoding=[Text.UTF8Encoding]::new($false);[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"+b64(bytes)+"')) | python -B -X utf8 personal-signal-monitor/run_psm.py retrieval rpc";
    const r=await io.exec_command({cmd,max_output_tokens:30000});
    if(r.exit_code!==0)throw Error("PSM gate unavailable. Stop MCP requests and report the gap.");
    return JSON.parse(r.output);
  }
  const scrub = (s,n=520)=>String(s??'').replace(/https?:\/\/\S+/gi,'[链接]')
    .replace(/(?:xsec[_-]?token|cookie|bearer|api[_-]?key|authorization|signature|secret|password).*/gi,'[略]')
    .replace(/\S+@\S+|1[3-9]\d{9}/g,'[略]').slice(0,n);
  const publicURL=u=>/^https?:\/\//i.test(u||'')&&!/[@\s]|token|session|signature|api[-_]?key|secret|cookie|password|bearer/i.test(u)?u:'';
  const ident=id=>/^[a-zA-Z0-9_.:-]{1,90}$/.test(String(id||''))?String(id):'';
  function project(data) {
    const payload={items:[],comments:[],partial:!!data.partial};
    let remaining=14600;
    for (const sub of ['items','comments']){
      for(const x of data[sub]||[]){
        const a={id:ident(x.id),date:typeof x.date==='number'?x.date:scrub(x.date,40)};
        if(sub==='items')Object.assign(a,{title:scrub(x.title,160),author:scrub(x.author,52),
          summary:scrub(x.summary),url:publicURL(x.url),comment_count:Number.isInteger(x.comment_count)?x.comment_count:undefined});
        else Object.assign(a,{parent_id:ident(x.parent_id),text:scrub(x.text,390)});
        const cost=utf8(JSON.stringify(a)).length+2;
        if(cost>remaining){payload.partial=true;continue}
        remaining-=cost;payload[sub].push(a);
      }
    }
    return payload;
  }
  function failure(s){
    if(/未登录|未登陆|请先登[录陆]|已退出登[录陆]|登[录陆](?:状态)?(?:已)?(?:失效|过期)|not logged|login required|session expired/i.test(s))return 'login';
    if(/安全验证|需要验证|验证码|扫码验证|人机验证|captcha|security verification/i.test(s))return 'verification';
    if(/quota|insufficient credits|余额不足|额度不足|额度耗尽/i.test(s))return 'quota';
    if(/触发风控|风控限制|访问受限|操作频繁|安全限制|账号异常|登录状态异常|300011|access denied|restricted|too many requests|\b429\b/i.test(s))return 'restricted';
    if(/超时|timeout|timed out|deadline exceeded/i.test(s))return 'timeout';
    return 'error';
  }
  function parse(s){try{return JSON.parse(s)}catch{return null}}
  function decode(p,t,args,r){
    const str=typeof r==='string'?r:(r?.content||[]).filter(a=>typeof a.text==='string').map(a=>a.text).join('\n');
    const d=r?.structuredContent?.structuredContent??r?.structuredContent??parse(str);
    const data=d?.data??d;
    const msg=d?.error?.message||d?.message||str;
    if(r?.isError||d?.isError||d?.success===false||d?.error||(!d&&/^(?:错误|Error|Internal Error|失败|❌|访问受限|安全验证|需要验证|请先登录|验证码|触发风控|登录失效|操作频繁|登录状态异常|未登录|已退出登录|登录已过期|登录过期)/i.test(str.trim())))
      return {status:failure(msg)};
    if(p==='xhs'){
      if(t==='search_feeds'&&Array.isArray(data?.feeds)){
        if(!data.feeds.length&&failure(msg)!=='error')return {status:failure(msg)};
        const items=[];
        for(const x of data.feeds){
          if(!x.noteCard?.user||!/^[0-9a-f]{24}$/i.test(x.id))continue;
          if(x.xsecToken)handles.set(x.id,x.xsecToken);
          items.push({id:x.id,title:x.noteCard.displayTitle,author:x.noteCard.user.nickname,
            url:'https://www.xiaohongshu.com/explore/'+x.id,comment_count:parseInt(x.noteCard.interactInfo?.commentCount,10)});
        }
        return {status:items.length?'success':'partial',items};
      }
      if(t==='get_feed_detail'&&data?.note){
        const n=data.note;
        if(n.noteId&&n.noteId!==args.feed_id)return {status:'error'};
        const id=args.feed_id, count=parseInt(n.interactInfo?.commentCount,10);
        const list=data.comments?.list;
        const comments=[];
        let partial=!Array.isArray(list)||!!data.comments?.hasMore;
        for(const c of list||[]){
          comments.push({id:c.id,text:c.content,date:c.createTime});
          for(const reply of c.subComments||[])comments.push({id:reply.id,parent_id:c.id,text:reply.content,date:reply.createTime});
          if(c.subCommentHasMore||Number(c.subCommentCount)>(c.subComments||[]).length)partial=true;
        }
        if(count>comments.length)partial=true;
        if(!n.title&&!n.desc&&!(n.imageList||[]).length)return {status:failure(msg)};
        return {status:partial?'partial':'success',partial,comments,items:[{id,title:n.title,author:n.user?.nickname,date:n.time,
          url:'https://www.xiaohongshu.com/explore/'+id,summary:n.desc,comment_count:count}]};
      }
      if(t==='check_login_status')return {status:/已登录|已登陆|logged in/i.test(str)&&!/未登录|not logged/i.test(str)?'success':failure(str)};
      return {status:failure(msg)};
    }
    if(t.endsWith('connection_status')||t==='firecrawl_credit_usage'){
      if(failure(msg)!=='error')return {status:failure(msg)};
      return {status:(str||d)?'success':'error'};
    }
    if(p==='web'){
      const chunks=str.split(/-{30,}/).map(x=>x.trim());
      const items=chunks.map(x=>{
        const first=x.split('\n')[0],found=first.match(/\((https?:\/\/[^\s)]+)/);
        if(!found||/^Internal Error/.test(first))return null;
        return {url:found[1],title:first.split(' (http')[0],summary:x.slice(first.length)};
      }).filter(Boolean);
      return items.length?{status:'success',items,partial:items.length<chunks.length}:{status:'error'};
    }
    const arr=Array.isArray(data)?data:[data?.web,data?.results,data?.items,data?.documents].find(Array.isArray);
    if(arr)return {status:'success',items:arr.map(x=>({title:x.title,url:x.url||x.link,summary:x.description||x.snippet||x.content||x.markdown,date:x.date}))};
    if(typeof data?.markdown==='string')return {status:'success',items:[{url:args.url,title:data.metadata?.title,summary:data.markdown}]};
    if(!str.trim()||(!d&&str.length<120&&failure(msg)!=='error'))return {status:failure(msg)};
    // Unknown textual schema is usable live but not suitable as a full cached result.
    return {status:'partial',items:[{summary:str}],partial:true};
  }
  function usage(r){
    const d=r?.structuredContent?.structuredContent??r?.structuredContent??parse(r?.content?.[0]?.text);
    const measured=d?.metadata??d?.data?.metadata??d;
    for(const [name,unit] of [['creditsUsed','credits'],['pointsUsed','points'],['requestsUsed','requests'],['tokensUsed','tokens']]){
      const n=measured?.[name]??d?.data?.[name]??d?.[name];
      if(Number.isFinite(n)&&n>=0)return {units:n,unit};
    }
    return {};
  }
  async function call(provider,tool,args={},options={}){
    const prefixes={xhs:'mcp__xiaohongshu__',zhihu:'mcp__zhihu__',bailian:'mcp__bailian_websearch__',firecrawl:'mcp__codex_apps__firecrawl_'};
    const params={...args};
    delete params.conversationId;
    if(params.xsec_token||params.xsecToken)throw Error("Use detail(id), never pass a token.");
    if(provider==='xhs'&&tool==='search_feeds'){
      params.keyword=String(args.keyword).trim().replace(/\s+/g,' ');
      params.filters={location:'不限',note_type:'不限',publish_time:'不限',search_scope:'不限',sort_by:'综合',...args.filters};
    }
    if(provider==='xhs'&&tool==='get_feed_detail'){
      params.load_all_comments=!!args.load_all_comments;
      if(!params.load_all_comments){delete params.limit;delete params.click_more_replies;delete params.reply_limit;delete params.scroll_speed}
    }
    const canRead=tool!=='get_feed_detail'||handles.has(args.feed_id);
    const fn=provider==='web'?io.web__run:io[prefixes[provider]+tool];
    const missing=typeof fn!=='function';
    const ticket=await rpc({op:'begin',task,provider,tool,params,announcement_gap:announcementGap,
      tool_missing:missing&&!options.cacheOnly,cache_only:missing||!canRead||!!options.cacheOnly});
    if(ticket.status!=='running'){
      if(ticket.reason==='cache_only')ticket.reason=missing?'tool_unavailable':!canRead?'needs_live_search':'cache_only';
      return ticket;
    }
    let r,info;
    try {
      r=await fn(tool==='get_feed_detail'?{...args,xsec_token:handles.get(args.feed_id)}:args);
      info=decode(provider,tool,args,r);
    }catch(e){info={status:failure(e?.message||'')}}
    const cost=usage(r);
    const result=await rpc({op:'end',id:ticket.id,status:info.status,payload:project(info),...cost});
    // Never serialize raw responses or the note handles into history or cache.
    if(provider!=='xhs'&&options.onLive&&['success','partial'].includes(result.status))options.onLive(r);
    return {...result,...cost};
  }
  async function search(keyword, filters={}, fallbackQuery=''){
    const first=await call('xhs','search_feeds',{keyword,filters});
    if(first.status==='skipped')return first;
    if(!fallbackQuery||['success','cache'].includes(first.status)||first.payload?.items?.length&&first.status==='partial')return first;
    // A separately authored public query only. Do not retry a blocked site.
    if(/小红书|xiaohongshu|xhslink/i.test(fallbackQuery))return first;
    return {...first,fallback:await call('web','search',{search_query:[{q:fallbackQuery}],response_length:'short'})};
  }
  const detail=(feed_id,deep=false)=>call('xhs','get_feed_detail',deep?
    {feed_id,load_all_comments:true,limit:20,click_more_replies:true,reply_limit:8,scroll_speed:'normal'}:
    {feed_id,load_all_comments:false});
  return {call,search,detail,credit:(id,event)=>rpc({op:'credit',task,id,event}),status:()=>rpc({op:'status'})};
})
