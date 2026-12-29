(// Load as a function in Codex Code Mode. Each instance lasts for one exec cell.
// Public RPCs never carry access credentials. Local note reads use the private client.
(task, io = tools, announcementGap = '', localRpc = null, contactHost = null, vault = null) => {
  const handles = new Map();
  const localReads=!localRpc&&!contactHost&&typeof tools!=='undefined'&&io===tools&&typeof io.exec_command==='function';
  const searchSources=new Map();
  const authors = new Map();
  const xhsNames = {A:'mcp__xiaohongshu__', B:'mcp__xiaohongshu_b__'};
  const localAvailability = new Map();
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
    if(localRpc)return localRpc(req);
    const cmd="$OutputEncoding=[Text.UTF8Encoding]::new($false);[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"+b64(bytes)+"')) | python -B -X utf8 personal-signal-monitor/run_psm.py retrieval rpc";
    let r=await io.exec_command({cmd,max_output_tokens:260000,yield_time_ms:30000});
    let output=r.output||'';
    while(Number.isInteger(r.session_id)){
      r=await io.write_stdin({session_id:r.session_id,chars:'',yield_time_ms:20000,max_output_tokens:260000});
      output+=r.output||'';
    }
    let result;
    try { result=JSON.parse(output); } catch { /* Never echo process output. */ }
    if(r.exit_code===0 && result!=null)return result;
    if(result?.error==='RouteRejected' && req.op==='begin'){
      if(result.reason==='provider_disabled')return {status:'skipped',reason:'provider_disabled'};
      if(result.reason==='unknown_task')throw Error("PSM 未知任务，请核对任务名。");
      if(result.reason==='unknown_tool')throw Error("PSM 未知服务或工具，请核对调用名称。");
    }
    if(['ValueError','KeyError','TypeError','OverflowError','JSONDecodeError'].includes(result?.error))
      throw Error("PSM 请求校验失败，请检查参数和调用状态。");
    throw Error("PSM gate unavailable. Stop MCP requests and report the gap.");
  }
  // Registered local MCPs can be discovered on a new desktop session. An
  // already-open chat may have a stale tool inventory, so invoke the very
  // same stdio server via its local MCP client, still after obtaining a ticket.
  const connectorPython="$psmSearchPython=Join-Path $env:LOCALAPPDATA 'CodexResearchMCP/venv/Scripts/python.exe';";
  async function localAvailable(provider) {
    if(localAvailability.has(provider))return localAvailability.get(provider);
    let available=false;
    try{
      const r=await io.exec_command({cmd:connectorPython+"& $psmSearchPython -B -I -X utf8 personal-signal-monitor/tools/search_mcp_call.py --available "+provider,max_output_tokens:200});
      available=r.exit_code===0&&JSON.parse(r.output).available===true;
    }catch{}
    localAvailability.set(provider,available);
    return available;
  }
  async function localCall(provider,tool,args){
    const bytes=utf8(JSON.stringify({provider,tool,args}));
    if(bytes.length>18000)throw Error('PSM input too large');
    const cmd=connectorPython+"$OutputEncoding=[Text.UTF8Encoding]::new($false);[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"+b64(bytes)+"')) | & $psmSearchPython -B -I -X utf8 personal-signal-monitor/tools/search_mcp_call.py";
    let r=await io.exec_command({cmd,max_output_tokens:30000,yield_time_ms:30000});
    let output=r.output||'';
    while(Number.isInteger(r.session_id)){
      r=await io.write_stdin({session_id:r.session_id,chars:'',yield_time_ms:20000,max_output_tokens:30000});
      output+=r.output||'';
    }
    if(r.exit_code!==0)throw Error('Registered search MCP failed');
    return JSON.parse(output);
  }
  const scrub = (s,n=520)=>String(s??'').replace(/https?:\/\/\S+/gi,'[链接]')
    .replace(/(?:xsec[_-]?token|cookie|bearer|api[_-]?key|authorization|signature|secret|password).*/gi,'[略]')
    .replace(/\S+@\S+|1[3-9]\d{9}/g,'[略]').slice(0,n);
  const publicURL=u=>/^https?:\/\//i.test(u||'')&&!/[@\s]|token|session|signature|api[-_]?key|secret|cookie|password|bearer/i.test(u)?u:'';
  const ident=id=>/^[a-zA-Z0-9_.:-]{1,90}$/.test(String(id||''))?String(id):'';
  // The host's isolated JS runtime has no crypto, TextEncoder or node:crypto.
  // SHA-256 over UTF-8, before excerpting. Only the digest crosses the RPC.
  function sha256(value) {
    const k=[
      0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
      0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
      0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
      0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
      0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
      0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
      0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
      0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
    const h=[0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
    let bytes=utf8(value);
    const bits=bytes.length*8;
    bytes+='\x80';
    while(bytes.length%64!==56)bytes+='\x00';
    for(let i=7;i>=0;i--)bytes+=String.fromCharCode(Math.floor(bits/2**(8*i))&255);
    const rot=(x,n)=>(x>>>n)|(x<<(32-n)), w=new Int32Array(64);
    for(let pos=0;pos<bytes.length;pos+=64){
      let [a,b,c,d,e,f,g,z]=h;
      for(let i=0;i<64;i++){
        if(i<16){
          const j=pos+4*i;
          w[i]=(bytes.charCodeAt(j)<<24)|(bytes.charCodeAt(j+1)<<16)|
            (bytes.charCodeAt(j+2)<<8)|bytes.charCodeAt(j+3);
        }else{
          const x=w[i-15],y=w[i-2];
          w[i]=w[i-16]+(rot(x,7)^rot(x,18)^(x>>>3))+w[i-7]+(rot(y,17)^rot(y,19)^(y>>>10));
        }
        const t1=z+(rot(e,6)^rot(e,11)^rot(e,25))+((e&f)^(~e&g))+k[i]+w[i];
        const t2=(rot(a,2)^rot(a,13)^rot(a,22))+((a&b)^(a&c)^(b&c));
        z=g;g=f;f=e;e=(d+t1)|0;d=c;c=b;b=a;a=(t1+t2)|0;
      }
      [a,b,c,d,e,f,g,z].forEach((x,i)=>{h[i]=(h[i]+x)|0});
    }
    return h.map(x=>(x>>>0).toString(16).padStart(8,'0')).join('');
  }
  function noteMeta(n,deep) {
    if(typeof n.desc!=='string'||!n.desc.trim())return undefined;
    const norm=s=>s.replace(/[\ud800-\udfff]/gu,'\ufffd').normalize('NFKC')
      .replace(/[\u200b-\u200f\ufeff]/g,'').trim().replace(/\s+/gu,' ');
    const title=norm(typeof n.title==='string'?n.title:''),body=norm(n.desc);
    // Keep numbers, dates, +/- signs and question marks significant.
    const core=s=>s.replace(/#[^#\n]{1,64}\[话题\]#/gu,' ')
      .replace(/(?:\s+#[^\s#]{1,48}#?)+$/gu,'')
      .replace(/[!,。；;、:~…]+/gu,' ').replace(/[.]+$/u,'').replace(/\s+/gu,' ').trim();
    const excerpt=scrub(body,body.length+1);
    const tail=Array.from(excerpt).slice(-240).join('');
    const cues=excerpt.match(/(?:[二三四五六七八九\d]+编|更新|更正|补充|招满|截止|递补|签约|录用|offer|补招|停止招聘|撤回)[^。！？]{0,54}/gi)||[];
    return {title_hash:sha256(title),body_hash:sha256(body),core_hash:sha256(JSON.stringify([core(title),core(body)])),
      tail:excerpt.length>520?tail:'',cues:Array.from(cues.slice(-3).join(' / ')).slice(0,160).join(''),
      long:body.length>520,deep:!!deep};
  }
  // Search APIs use snake_case, camelCase and PascalCase across endpoints.
  // Project only public fields; author profiles and comment trees stay upstream.
  function searchRow(src) {
    const x=Object.create(null);
    for (const [k,v] of Object.entries(src)) x[k.replace(/_/g,'').toLowerCase()]=v;
    const first=(...vals)=>vals.find(v=>typeof v==='string'&&v.trim())?.trim();
    const stamp=(...vals)=>vals.find(v=>
      (typeof v==='string'||Number.isSafeInteger(v)) &&
      /^(?:\d{9,10}|\d{12,13}|\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})?)?)$/.test(String(v)));
    const id=x.contentid??x.id;
    return {
      id:typeof id==='string'||Number.isSafeInteger(id)?String(id):'',
      invalidURL:[x.url,x.link,x.contenturl,x.sourceurl].some(v=>v!=null&&typeof v!=='string'),
      title:first(x.title,x.contenttitle),url:first(x.url,x.link,x.contenturl,x.sourceurl),
      summary:first(x.summary,x.contenttext,x.snippet,x.description,x.content,x.markdown),
      abstract:first(x.summary,x.snippet,x.description),
      body:first(x.contenttext,x.rawcontent,x.body,x.content,x.markdown,x.answertext),
      summary_truncated:x.livetruncated===true||x.summarytruncated===true||x.truncated===true||x.hasmore===true,
      published_at:stamp(x.publishedat,x.publishtime,x.publishedtime,x.publishdate),
      created_at:stamp(x.createtime,x.createdat),edited_at:stamp(x.edittime,x.editedat,x.updatetime,x.updatedat),
      date:stamp(x.date)
    };
  }
  function project(data,chunked=false) {
    const payload={items:[],comments:[],partial:!!data.partial};
    let remaining=14600;
    for (const sub of ['items','comments']){
      let rows=data[sub]||[];
      if(chunked&&sub==='comments'){
        // Limit the result like the Python projector. The transport below
        // chunks only sanitized comments, never a credential or raw reply.
        if(rows.length>300){rows=rows.slice(0,300);payload.partial=true}
        remaining=Infinity;
      }
      for(const [index,x] of rows.entries()){
        const a={id:ident(x.id),date:typeof x.date==='number'?x.date:scrub(x.date,40)};
        if(sub==='items')Object.assign(a,{title:scrub(x.title,160),author:scrub(x.author,52),
          summary:scrub(x.summary),url:publicURL(x.url),comment_count:Number.isInteger(x.comment_count)?x.comment_count:undefined});
        else {
          const cleaned=scrub(x.text,481);
          if(cleaned.length>480||(x.parent_id&&!ident(x.parent_id)))payload.partial=true;
          Object.assign(a,{parent_id:ident(x.parent_id),text:cleaned.slice(0,480)});
        }
        if(data.searchRows && sub==='items'){
          Object.assign(a,{published_at:x.published_at,created_at:x.created_at,edited_at:x.edited_at,
            date:x.date,date_kind:x.date!==undefined?'unspecified':undefined});
          if(x.summary_truncated||scrub(x.summary,521).length>520)a.summary_truncated=true;
          // Share the existing RPC budget across results, including long CJK excerpts.
          const share=Math.floor(remaining/(rows.length-index));
          if(a.summary && utf8(JSON.stringify(a)).length+2>share){
            const chars=Array.from(a.summary);
            a.summary_truncated=true;
            let low=0,high=chars.length;
            while(low<high){
              const mid=Math.ceil((low+high)/2);
              a.summary=chars.slice(0,mid).join('');
              if(utf8(JSON.stringify(a)).length+2<=share)low=mid;
              else high=mid-1;
            }
            a.summary=chars.slice(0,low).join('');
          }
        }
        const cost=utf8(JSON.stringify(a)).length+2;
        if(cost>remaining){payload.partial=true;continue}
        remaining-=cost;payload[sub].push(a);
      }
    }
    return payload;
  }
  const boundSource=Symbol('periodic public source');
  const searchPair=(p,t)=>(p==='bailian'&&t==='bailian_web_search')||
    (p==='zhihu'&&['zhihu_search','global_search'].includes(t));
  const officialOnly=['sichuan_talent_introduction','state_owned_recruitment','high_match_job_scan'].includes(task);
  const managedSearch=officialOnly||['bank_and_cmb_internship','winter_internship','interview_inbox'].includes(task);
  function eligibleRow(x){
    if(!officialOnly)return true;
    const value=String(x.url||'').normalize('NFKC');
    return !/(?:^|[:./])(?:zhihu\.com|xiaohongshu\.com|xhslink\.com)\.?(?=[:/?#]|$)/i.test(value);
  }
  function candidateAllowed(x,allowMissing){
    if(x.invalidURL)return false;
    if(!x.url)return allowMissing&&!!(x.body||x.abstract||x.summary);
    if(!publicURL(x.url)||!eligibleRow(x))return false;
    let u=x.url;
    try{for(let n=0;n<3&&/%[\da-f]{2}/i.test(u);n++)u=decodeURIComponent(u)}
    catch{return false}
    return !/(?<![0-9a-z])(?:\d{17}[\dx]|1[3-9]\d{9})(?![0-9a-z])|@|(?:[?&])(?:access_key|password|token|cookie|sessionid|uid|userid|openid|auth|sig|sign|ticket|key)=/i.test(u)
      && !(allowMissing&&/\/(?:people|profile|users?)\//i.test(u));
  }
  function selected(info,rows,sourceCount,missingOK=false){
    const items=rows.filter(x=>candidateAllowed(x,missingOK));
    const filtered=items.length!==sourceCount;
    const partial=!!(filtered||info.partial||items.some(x=>!x.url||x.summary_truncated));
    return {...info,status:partial?'partial':'success',partial,items,filtered,received:sourceCount};
  }
  function confirmCapture(reply,info,items,canDrop){
    const excluded=reply.excluded_indices;
    if(excluded===undefined){
      if(reply.stored!==items.length)throw Error('incomplete capture');
      return;
    }
    if(!canDrop||!Array.isArray(excluded)||!excluded.length||
       excluded.some(n=>!Number.isSafeInteger(n)||n<0||n>=items.length)||
       new Set(excluded).size!==excluded.length||reply.stored!==items.length-excluded.length)
      throw Error('invalid capture exclusions');
    info.items=items.filter((_,n)=>!excluded.includes(n));
    info.filtered=info.partial=true;
    info.status='partial';
  }
  function cleaned(value){
    return String(value||'').normalize('NFKC')
      .replace(/<script\b[^>]*>[\s\S]*?<\/script>|<[^>]*>/gi,' ')
      .replace(/(?:https?:\/\/|www\.)[^\s<>"'，。；、？！）】)]+/gi,'[链接]')
      .replace(/(?:xsec[_-]?token|cookie|bearer|api[_-]?key|authorization|signature|secret|password|sessionid|access_token|验证码|密钥)[^\r\n]*/gi,'[略]')
      .replace(/[\w.+-]+@[\w.-]+|(?:\+?86[- ]?)?1[3-9](?:[- ]?\d){9}|0\d{2,3}[- ]?\d{7,8}|\d{17}[\dXx]|(?:sk-|ghp_|tvly-|github_pat_|eyJ)[\w.-]{8,}/gi,'[略]')
      .replace(/(?:联系人|联系电话|微信号|身份证号|真实姓名|个人邮箱)\s*[:：]\s*[^,;。；\s]+/g,'[略]')
      .replace(/\s+/gu,' ').trim();
  }
  async function captureSearch(ticket,info,scope,bytes){
    // Never split an unsanitized envelope or send arbitrary metadata to the local sink.
    const chunks=[];
    let group=[];
    const encode=items=>JSON.stringify({items,partial:!!info.partial,tool_bytes:bytes});
    const fits=items=>utf8(JSON.stringify(encode(items))).length<=7750;
    const flush=()=>{chunks.push(encode(group));group=[]};
    for(const [ordinal,item] of (info.items||[]).entries()){
      const url=publicURL(item.url);
      const meta={ordinal,position:item.position??ordinal,url:url.replace(/([?&])(?:uid|userid|openid|signature|auth|access_key)=[^&#]*/gi,'$1'),
        date:item.date,published_at:item.published_at,
        created_at:item.created_at,edited_at:item.edited_at,summary_truncated:item.summary_truncated};
      const values={title:cleaned(item.title),summary:cleaned(item.abstract),body:cleaned(item.body)};
      const row={...meta,...values};
      if(fits([...group,row])){group.push(row);continue}
      if(group.length)flush();
      if(fits([row])){group.push(row);continue}
      if(!fits([meta]))throw Error("oversize public locator");
      group.push(meta);
      for(const [key,value] of Object.entries(values)){
        const text=Array.from(value);
        for(let i=0;i<text.length;){
          let lo=1,hi=Math.min(text.length-i,7400);
          const piece=n=>({ordinal,[key]:text.slice(i,i+n).join('')});
          while(lo<hi){
            const n=Math.ceil((lo+hi)/2);
            if(fits([piece(n)]))lo=n;else hi=n-1;
          }
          flush();group.push(piece(lo));i+=lo;
        }
      }
    }
    flush();
    if(chunks.length>512)throw Error('public capture too large');
    for(const [part,chunk] of chunks.entries()){
      const reply=await subprocess({op:'_public_part',scope,id:ticket.id,...info.usage,part,total:chunks.length,chunk},
        'python -B -X utf8 personal-signal-monitor/tools/research.py');
      if(part+1===chunks.length)confirmCapture(reply,info,info.items,true);
      else if(reply.next!==part+1||reply.excluded_indices!==undefined)throw Error('incomplete discovery capture');
    }
  }
  const followups={web_find:'find',web_click:'click',pdf_page:'screenshot'};
  const liveRefs=new Map();
  let firecrawlLeft=null;
  function observeCredit(raw){
    const x=raw?.structuredContent?.structuredContent??raw?.structuredContent??parse(raw?.content?.[0]?.text);
    const left=x?.data?.remainingCredits??x?.remainingCredits??x?.data?.remaining_credits;
    firecrawlLeft=Number.isSafeInteger(left)&&left>=0?left:null;
  }
  function pageLinks(text,explicit){
    const links=[];
    function add(id,url){
      if(Number.isSafeInteger(id)&&publicURL(url)&&eligibleRow({url}))links.push({id,url});
    }
    if(Array.isArray(explicit))for(const x of explicit)add(x?.id,x?.url??x?.href);
    for(const m of text.matchAll(/【(\d+)†[^】\n]*?(?:†(https?:\/\/[^\s】]+)】|】\s*\((https?:\/\/[^\s)]+)\))/gu))
      add(Number(m[1]),m[2]||m[3]);
    for(const m of text.matchAll(/\[(\d+)(?:†[^\]\n]+)?\]\((https?:\/\/[^\s)]+)\)/gu))add(Number(m[1]),m[2]);
    return links;
  }
  function nativeArgs(provider,tool,args){
    if(provider==='web'&&['find','click','screenshot'].includes(tool)){
      const ref_id=liveRefs.get(args.parent)||args.url;
      if(tool==='find')return {find:[{ref_id,pattern:args.pattern}]};
      if(tool==='click')return {click:[{ref_id,id:args.link}]};
      return {screenshot:[{ref_id,pageno:args.page}]};
    }
    if(provider==='firecrawl'&&args.document){
      const pdf=/\.pdf(?:\?|$)/i.test(args.url);
      return {url:args.url,formats:['markdown'],redactPII:true,storeInCache:false,
              ...(pdf?{parsers:['pdf'],pdfOptions:{maxPages:args.pages}}:{})};
    }
    return args;
  }
  function followupResult(tool,p,r,info){
    if((info.status==='error'&&tool!=='screenshot')||r?.isError||r?.structuredContent?.success===false||r?.structuredContent?.error||
       !['error','success','partial'].includes(info.status))return info;
    const x=r?.structuredContent?.structuredContent??r?.structuredContent??parse(r?.content?.[0]?.text);
    const meta=x?.data?.metadata??x?.metadata??{};
    const gap={status:'partial',partial:true,items:[],filtered:true,action:p};
    if(tool==='screenshot'){
      const images=(r?.content||[]).filter(v=>v.type==='image'||v.type==='image_url');
      const src=images[0]?.image_url?.url??images[0]?.image_url;
      const pixels=images[0]?.data??(typeof src==='string'?src.match(/^data:image\/(?:png|jpeg|webp);base64,(.+)$/i)?.[1]:null);
      if(images.length!==1||typeof pixels!=='string'||!pixels.length||pixels.length>3000000||
         !/^[A-Za-z0-9+/]+=*$/.test(pixels)||(meta.pageno!=null&&meta.pageno!==p.page)||
         (meta.url&&meta.url!==p.url))return gap;
      return {status:'success',items:[{title:'PDF',url:p.url}],action:p,pixels};
    }
    if(tool==='find'||tool==='click'){
      if(info.items?.length!==1||info.items[0].url!==(p.target||p.url))return gap;
      if(tool==='find'){info.partial=true;info.status='partial'}
    }else if(p.document){
      const data=x?.data??x;
      const total=meta.numPages??meta.totalPages??meta.pdfPages??meta.pageCount??meta.pages;
      if(typeof data?.markdown!=='string'||!data.markdown.trim()||
          [meta.sourceURL,meta.url].some(u=>u&&u!==p.url)||meta.statusCode>=400)return gap;
      info.items=[{title:meta.title,url:p.url,summary:data.markdown,date:meta.publishedTime}];
      if(Number.isSafeInteger(total)&&total>0)info.total_pages=total;
      if((/\.pdf(?:\?|$)/i.test(p.url)&&(!info.total_pages||total>p.pages))||
          x?.warning||data?.warning||meta.truncated||data?.partial||info.partial){
        info.partial=true;info.status='partial';
      }
    }
    return {...info,action:p};
  }
  async function boundAction(req,scope){
    if(!scope||!managedSearch)throw Error('Periodic binding required');
    if(req.op==='image'){
      const {id,key}=req;
      let page=1,base,bytes='';
      do{
        const out=await subprocess({op:'image',scope,id,key,page},'python -B -X utf8 personal-signal-monitor/tools/research.py');
        if(out?.gap)return out;
        if(!out?.coverage?.visual_only||out.id!==id||out.key!==key||!out.chunk||
           (base&&out.coverage.sha256!==base.coverage.sha256))throw Error('Invalid page receipt');
        if(!base){const {chunk,next_page,...meta}=out;base=meta}
        bytes+=out.chunk;
        if(!out.next_page)break;
        if(out.next_page!==++page||page>170)throw Error('Invalid visual sequence');
      }while(true);
      return {...base,image_url:'data:image/png;base64,'+bytes};
    }
    if(req.op==='profile'){
      if(officialOnly)return {status:'skipped',reason:'provider_disabled'};
      const pick=req.index;
      if(!Number.isSafeInteger(pick)||pick<0||pick>=80||typeof req.value!=='string'||!req.value.trim())
        throw Error('Public search and a zero-based note index required');
      return session({op:'research',scope,tool:'search_feeds',args:{keyword:req.value,filters:req.filters||{}},
        profileIndex:pick,options:{wait:req.wait,cacheProfile:req.cacheProfile}});
    }
    let provider='web',tool=followups[req.op],params;
    if(req.op==='document'){
      provider='firecrawl';tool='firecrawl_scrape';
      const pages=req.pages??1;
      if(!publicURL(req.value)||!Number.isSafeInteger(pages)||pages<1||pages>2)throw Error('Public attachment required');
      if(!eligibleRow({url:req.value}))return {status:'skipped',reason:'provider_disabled'};
      if(firecrawlLeft===null||firecrawlLeft<pages)return {status:'blocked',reason:'credit_unconfirmed'};
      params={url:req.value,document:true,pages};
    }else{
      const parent=await research({op:'page',id:req.id},scope);
      const doc=parent.documents?.[0];
      if(!doc||parent.documents.length!==1||!['open','click'].includes(parent.tool)||
         !['partial','success'].includes(parent.status))return {status:'blocked',reason:'missing_web_parent'};
      params={parent:req.id,url:doc.url};
      if(tool==='find'){
        if(typeof req.pattern!=='string'||!req.pattern.trim()||req.pattern.length>120)throw Error('Public phrase required');
        params.pattern=req.pattern;
      }else if(tool==='click'){
        const link=doc.links?.find(x=>x.id===req.link);
        if(!link)return {status:'blocked',reason:'unverified_link'};
        Object.assign(params,{link:link.id,target:link.url});
      }else{
        if(req.publicPage!==true||!Number.isSafeInteger(req.page)||req.page<0||req.page>=10000||
           !/\.pdf(?:\?|$)/i.test(doc.url))return {status:'blocked',reason:'public_pdf_required'};
        Object.assign(params,{page:req.page,public:true});
      }
    }
    const result=await call(provider,tool,params,{[boundSource]:scope});
    const {payload,origin,...receipt}=result;
    if(!['cache','stale','partial','success'].includes(result.status))return receipt;
    return {...receipt,...await research({op:'page',id:receipt.id},scope)};
  }
  async function capturePublic(ticket,info,scope,bytes){
    const rows=info.items||[];
    const items=[];
    let partial=!!info.partial||info.status==='partial'||rows.length>80;
    for(const x of rows.slice(0,80)){
      const url=publicURL(x.url);
      if(!url||!eligibleRow({url})){
        info.filtered=true;
        partial=true;
        continue;
      }
      const body=String(x.summary||'');
      const title=String(x.title||'');
      const safe=text=>scrub(text,text.length+1).replace(/0\d{2,3}[- ]?\d{7,8}/g,'[略]');
      items.push({url,title:safe(title),summary:safe(body),links:x.links,position:x.position,
        summary_truncated:!!x.summary_truncated,date:scrub(x.published_at??x.date,48)});
    }
    // Do not reintroduce an item rejected by publicURL when projecting the cache.
    if(info.received!==undefined||info.filtered)info.items=items;
    const json=JSON.stringify({items,partial,tool_bytes:bytes,action:info.action,pixels:info.pixels,total_pages:info.total_pages});
    const pieces=[];
    let part='',length=0;
    for(const ch of json){
      const n=utf8(JSON.stringify(ch).slice(1,-1)).length;
      if(length+n>7500){pieces.push(part);part='';length=0}
      part+=ch;length+=n;
    }
    if(part)pieces.push(part);
    if(pieces.length>512)throw Error('public capture too large');
    for(let i=0;i<pieces.length;i++){
      const reply=await subprocess({op:'_public_part',scope,id:ticket.id,...info.usage,part:i,total:pieces.length,chunk:pieces[i]},
        'python -B -X utf8 personal-signal-monitor/tools/research.py');
      if(i+1!==pieces.length){
        if(reply.next!==i+1||reply.excluded_indices!==undefined)throw Error('incomplete transport');
        continue;
      }
      confirmCapture(reply,info,items,info.received!==undefined);
    }
    if(partial||info.partial){info.partial=true;info.status='partial'}
  }
  async function finishRead(ticket,info,cost,detail,raw,binding,searchCapture){
    if(binding&&['success','partial'].includes(info.status)){
      info.usage=cost;
      try{await (searchCapture?captureSearch:capturePublic)(ticket,info,binding,utf8(JSON.stringify(raw)).length)}
      catch{
        await rpc({op:'end',id:ticket.id,status:'unknown',capture_failure:'archive_error',capture_scope:binding,...cost});
        throw Error('Public capture unavailable. Reconcile the original receipt.');
      }
    }
    // Opt-in, process-local sink. No raw tool envelope on the CLI or shell.
    if(localRpc?.capture && ['success','partial'].includes(info.status)){
      await localRpc.capture(ticket,info,detail,utf8(JSON.stringify(raw)).length);
    }
    const payload=project(info,detail);
    const req={op:'end',id:ticket.id,status:info.status,error_code:info.error_code,
      payload,note_meta:info.note_meta,...cost};
    if(Number.isSafeInteger(info.received))req.candidates={received:info.received,accepted:info.items.length};
    if(info.parseGap)req.parse_gap=true;
    if(detail&&utf8(JSON.stringify(req)).length>17000){
      const comments=payload.comments;
      payload.comments=[];
      let part=0,group=[],size=0;
      async function flush(){
        const result=await rpc({op:'xhs_chunk',task,id:ticket.id,part,comments:group});
        if(result.part!==part)throw Error("PSM comment transfer failed");
        part++;group=[];size=0;
      }
      for(const row of comments){
        const n=utf8(JSON.stringify(row)).length+2;
        if(size+n>15000)await flush();
        group.push(row);size+=n;
      }
      if(group.length)await flush();
      req.parts=part;
    }
    return rpc(req);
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
  // Only inspect the outer error envelope. Never derive codes from article text.
  const errorKinds=new Map();
  for(const [kind,codes] of Object.entries({
    error:'InvalidParameter InvalidParameter.DataInspection InvalidApiKey InvalidAccessKeyId.NotFound AccessDenied Forbidden NotFound ServiceUnavailable InternalError InternalServerError BadRequest DataInspectionFailed UnsupportedOperation ModelNotFound NO_AUTH INVALID_RESPONSE INVALID_RESERVATION TAVILY_USAGE_UNAVAILABLE',
    timeout:'408 504 RequestTimeout Timeout GatewayTimeout',
    restricted:'429 30001 Throttling Throttling.RateQuota Throttling.RateLimit Throttling.AllocationQuota LimitExceeded TooManyRequests RateLimitExceeded RATE_LIMIT_SEARCH_QPS',
    quota:'402 432 433 Arrearage InsufficientBalance QuotaExceeded FreeTierOnly AllocationQuota.FreeTierOnly AllocationQuotaExceeded Throttling.RejectInArrearage QUOTA_USER_DAILY_FREE BILLING_INSUFFICIENT_BALANCE TAVILY_FREE_LIMIT'
  }))for(const code of codes.split(' '))errorKinds.set(code,kind);
  function providerError(p,r){
    if(!['zhihu','bailian','baidu','tavily'].includes(p))return null;
    const first=typeof r==='string'?r:r?.content?.find(c=>typeof c.text==='string')?.text;
    const d=r?.structuredContent?.structuredContent??r?.structuredContent??parse(first);
    const value=d?.error_code??d?.errorCode??d?.ErrorCode??d?.error?.code??d?.error?.Code??d?.code??d?.Code??
                (/^[45]\d\d$/.test(d?.status)?d.status:undefined);
    const badCode=value!=null&&!/^(?:0|200|ok|success|)$/i.test(String(value));
    if(!badCode&&!r?.isError&&!d?.isError&&d?.success!==false&&!d?.error)return null;
    const code=badCode&&(/^-?[0-9]{1,6}$/.test(String(value))||errorKinds.has(value))?String(value):undefined;
    const status=['login','verification','restricted','timeout','quota','error'].includes(d?.error_kind)?
      d.error_kind : errorKinds.get(code)||failure(d?.error?.message||d?.message||d?.Message||first||'');
    return {status,error_code:code};
  }
  function decode(p,t,args,r,newHandles){
    const str=typeof r==='string'?r:(r?.content||[]).filter(a=>typeof a.text==='string').map(a=>a.text).join('\n');
    const d=r?.structuredContent?.structuredContent??r?.structuredContent??parse(str);
    const data=d?.data??d?.Data??d;
    const msg=d?.error?.message||d?.message||str;
    if(r?.isError||d?.isError||d?.success===false||d?.error||(!d&&/^(?:错误|Error|Internal Error|失败|❌|访问受限|安全验证|需要验证|请先登录|验证码|触发风控|登录失效|操作频繁|登录状态异常|未登录|已退出登录|登录已过期|登录过期)/i.test(str.trim())))
      {
        const status=failure(msg);
        if(p==='xhs'&&t==='get_feed_detail'&&status==='error'){
          const invalidNote=/xsec[_ ]?token.{0,15}(?:过期|失效|无效|expired|invalid)|(?:invalid|expired) xsec[_ ]?token/i.test(msg)?'invalid':
            /笔记不可访问|笔记暂时无法浏览|暂时无法浏览该笔记/.test(msg)?'unavailable':null;
          if(invalidNote)return {status,invalidNote};
        }
        return {status};
      }
    if(p==='xhs'){
      if((t==='search_feeds'||t==='user_profile')&&Array.isArray(data?.feeds)){
        if(!data.feeds.length&&failure(msg)!=='error')return {status:failure(msg)};
        const items=[];
        const seenNotes=new Set();
        const scopedProfile=t==='user_profile'&&managedSearch&&!!localRpc?.capture;
        for(const [position,x] of data.feeds.entries()){
          if(!x?.noteCard||typeof x.noteCard!=='object'||Array.isArray(x.noteCard)||
             (!scopedProfile&&(!x.noteCard.user||typeof x.noteCard.user!=='object'))||
             typeof x.id!=='string'||!/^[0-9a-f]{24}$/i.test(x.id)||seenNotes.has(x.id))continue;
          if(scopedProfile){
            const owner=x.noteCard.user?.userId||x.noteCard.user?.user_id;
            if(owner&&owner!==args.user_id)continue;
            seenNotes.add(x.id);
            items.push({id:x.id,position,title:x.noteCard.displayTitle??x.noteCard.title,
              url:'https://www.xiaohongshu.com/explore/'+x.id,
              summary:x.noteCard.desc??x.noteCard.description,date:x.noteCard.time??x.noteCard.publishTime});
            continue;
          }
          seenNotes.add(x.id);
          const user=x.noteCard.user;
          if(t==='search_feeds' && x.xsecToken)
            newHandles.set(x.id,{token:x.xsecToken,userId:user.userId||user.user_id,
                                 profileToken:user.xsecToken||x.xsecToken});
          items.push({id:x.id,position,title:x.noteCard.displayTitle,author:x.noteCard.user.nickname,
            url:'https://www.xiaohongshu.com/explore/'+x.id,comment_count:parseInt(x.noteCard.interactInfo?.commentCount,10)});
        }
        const partial=!!(data.hasMore||data.has_more||data.partial||items.length!==data.feeds.length);
        return {status:partial?'partial':'success',partial,items,received:data.feeds.length};
      }
      if(t==='get_feed_detail'&&data?.note){
        const n=data.note;
        if([n.noteId,n.note_id,n.id].some(v=>v!=null&&v!==args.feed_id))return {status:'error'};
        const id=args.feed_id, count=parseInt(n.interactInfo?.commentCount,10);
        const list=data.comments?.list;
        const comments=[];
        let partial=!Array.isArray(list)||!!data.comments?.hasMore||!!data.comments?.has_more||
          !!data.comments?.truncated||!!data.partial||!!n.truncated;
        const seen=new Set();
        function append(row,parent){
          const key=ident(row?.id);
          const explicit=row?.parent_id??row?.parentId??row?.parentCommentId;
          if(!key||seen.has(key)||/xsec|token|secret|cookie|authorization|signature|bearer|api[_-]?key/iu.test(key)||
             typeof row?.content!=='string'||!row.content.trim()||
             (explicit&&explicit!==parent)||row.noteId&&row.noteId!==id){
            partial=true;return false;
          }
          seen.add(key);
          if(row.truncated||row.contentTruncated||row.hasMore)partial=true;
          comments.push({id:key,...(parent?{parent_id:parent}:{}),text:row.content,date:row.createTime});
          return true;
        }
        for(const c of Array.isArray(list)?list:[]){
          if(!append(c,'')&&(!ident(c?.id)||seen.has(ident(c.id))||c.parentId||c.parent_id||c.noteId&&c.noteId!==id))continue;
          const sub=c.subComments;
          if(sub!=null&&!Array.isArray(sub)){partial=true;continue}
          for(const reply of sub||[])append(reply,c.id);
          if(c.subCommentHasMore||c.sub_comment_has_more||Number(c.subCommentCount)>(sub||[]).length)partial=true;
        }
        if(count>comments.length)partial=true;
        if(!n.title&&!n.desc&&!(n.imageList||[]).length)return {status:failure(msg)};
        return {status:partial?'partial':'success',partial,comments,note_meta:noteMeta(n,args.load_all_comments),items:[{id,title:n.title,author:n.user?.nickname,date:n.time,
          url:'https://www.xiaohongshu.com/explore/'+id,summary:n.desc,comment_count:count}]};
      }
      if(t==='search_feeds'&&d&&failure(msg)==='error')
        return {status:'partial',items:[],partial:true,parseGap:true};
      if(t==='check_login_status')return {status:/已登录|已登陆|logged in/i.test(str)&&!/未登录|not logged/i.test(str)?'success':failure(str)};
      return {status:failure(msg)};
    }
    if(t.endsWith('connection_status')||t==='firecrawl_credit_usage'||t==='tavily_usage'){
      if(failure(msg)!=='error')return {status:failure(msg)};
      return {status:(str||d)?'success':'error'};
    }
    if(p==='web'){
      const chunks=str.split(/-{30,}/).map(x=>x.trim());
      const items=chunks.map((x,position)=>{
        const first=x.split('\n')[0],found=first.match(/\((https?:\/\/[^\s)]+)/);
        if(!found||/^Internal Error/.test(first))return null;
        return {position,url:found[1],title:first.split(' (http')[0],summary:x.slice(first.length),
          links:pageLinks(x, data?.links)};
      }).filter(Boolean);
      if(t==='search'&&managedSearch){
        if(!items.length){
          if(Array.isArray(data?.items)&&!data.items.length)return selected({},[],0);
          return {status:'partial',partial:true,parseGap:true,items:[],filtered:true};
        }
        return selected({},items,chunks.length);
      }
      return items.length?{status:'success',items,partial:items.length<chunks.length}:{status:'error'};
    }
    if(['zhihu','bailian','baidu','tavily'].includes(p)){
      const rows=Array.isArray(data)?data:[data?.items,data?.Items,data?.pages,data?.Pages,
        data?.results,data?.web,data?.documents].find(Array.isArray);
      if(rows){
        const all=rows.flatMap((x,position)=>x&&typeof x==='object'&&!Array.isArray(x)?[{...searchRow(x),position}]:[]);
        const partial=[data.has_more,data.hasMore,data.HasMore,data.partial,d?.partial].includes(true);
        const result=selected({partial,searchRows:true},all,rows.length,searchPair(p,t));
        if((p==='baidu'||p==='tavily')&&partial)delete result.received;
        return result;
      }
    }
    const arr=Array.isArray(data)?data:[data?.web,data?.results,data?.items,data?.documents].find(Array.isArray);
    if(arr){
      const hits=arr.flatMap((x,position)=>x&&typeof x==='object'&&!Array.isArray(x)?[{
        position,title:x.title,url:x.url||x.link,summary:x.description||x.snippet||x.content||x.markdown,date:x.date}]:[]);
      if(t==='firecrawl_search'&&managedSearch)return selected({partial:data?.partial||data?.hasMore},hits,arr.length);
      return {status:'success',items:hits};
    }
    if(managedSearch&&(searchPair(p,t)||t==='firecrawl_search'))
      return {status:'partial',items:[],partial:true,filtered:true,parseGap:true};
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
    // Keep outbound text out of the generic read RPC, including its shell input.
    if(provider==='xhs' && !['search_feeds','get_feed_detail','user_profile','check_login_status'].includes(tool))
      return {status:'skipped',reason:'not_public_read'};
    const prefixes={xhs:'mcp__xiaohongshu__',zhihu:'mcp__zhihu__',bailian:'mcp__bailian_websearch__',firecrawl:'mcp__codex_apps__firecrawl_',baidu:'mcp__baidu_search__',tavily:'mcp__tavily__'};
    if(((provider==='web'&&['find','click','screenshot'].includes(tool))||
        (provider==='firecrawl'&&args.document))&&!options[boundSource])throw Error('Use a bound public operation');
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
    const xhs=provider==='xhs';
    if(localReads&&xhs&&['search_feeds','get_feed_detail'].includes(tool)&&!options.cacheOnly&&!options.interactive&&!handles.has(params.feed_id)){
      const local=await session({op:'read',tool,args:params,options:{
        level:options.level,wait:options.wait,cacheProfile:options.cacheProfile,noRetry:options.noRetry,
        source:tool==='get_feed_detail'?searchSources.get(params.feed_id):undefined
      }});
      if(!local?.nativeOnly){
        if(tool==='search_feeds'&&['success','partial'].includes(local.status)){
          for(const item of local.payload?.items||[])searchSources.set(item.id,{id:local.id,instance:local.instance,query:params});
        }
        return local
      }
    }
    const profile=xhs&&tool==='user_profile';
    let handle=profile?authors.get(args.user_id):xhs&&tool==='get_feed_detail'?handles.get(args.feed_id):null;
    let saved=null;
    if(vault&&xhs&&tool==='get_feed_detail'&&!handle&&!options.cacheOnly&&/^[a-f0-9]{24}$/.test(params.feed_id)){
      const policy=await rpc({op:'policy',task});
      if(policy.tools?.xhs?.includes(tool)&&(!policy.xhs_gaps.length||policy.xhs_gaps.includes(announcementGap))){
        let slot=options.source?.instance||policy.xhs_primary;
        let origin=options.source?.id;
        if(!options.source){
          const candidates={};
          for(const side of ['A','B'])candidates[side]=vault({op:'lookup',instance:side,note:params.feed_id});
          const origins=Object.values(candidates).map(x=>x?.origin).filter(Boolean);
          if(origins.length){
            const source=await rpc({op:'xhs_note_source',task,note:params.feed_id,origins,announcement_gap:announcementGap});
            if(source?.id&&candidates[source.instance]?.origin===source.id){
              slot=source.instance;
              origin=source.id;
            }
          }
          saved=candidates[slot];
        }else saved=vault({op:'lookup',instance:slot,note:params.feed_id});
        if(saved?.version){
          handle={instance:slot,searchId:origin};
          if(options.source?.id)handle.query=options.source.query
        }else saved=null;
      }
    }
    const canRead=(!profile&&tool!=='get_feed_detail')||!!handle;
    const available=xhs?Object.keys(xhsNames).filter(k=>typeof io[xhsNames[k]+tool]==='function'):undefined;
    let fn=provider==='web'?io.web__run:io[prefixes[provider]+tool];
    if(typeof fn!=='function'&&!options.cacheOnly&&['baidu','tavily'].includes(provider)&&await localAvailable(provider))
      fn=args=>localCall(provider,tool,args);
    const missing=xhs?!available.length:typeof fn!=='function';
    const scope=provider==='baidu'&&tool==='baidu_web_fetch'?'baidu_fetch':provider;
    const ticket=await rpc({op:'begin',task,provider:scope,tool,params,announcement_gap:announcementGap,
      ...(managedSearch&&!options[boundSource]&&(searchPair(provider,tool)||
        (task==='sichuan_talent_introduction'&&['web','firecrawl'].includes(provider)&&tool!=='firecrawl_credit_usage'))?{capture_periodic:true}:{}),
      ...(options[boundSource]?{research_scope:options[boundSource]}:{}),
      ...(xhs?{xhs_instances:available,search_id:handle?.searchId,retry_of:options.retryOf,
        wait:options.wait!==false&&!options.retryOf,reuse_depth:true,comment_level:options.level,
        cache_profile:options.cacheProfile??(['bank_and_cmb_internship','winter_internship'].includes(task)?'live':'standard'),
        cache_cause:options.cacheOnly?'cache_only':missing?'tool_unavailable':!canRead?'needs_live_search':undefined}:{}),
      tool_missing:missing&&!options.cacheOnly,cache_only:missing||!canRead||!!options.cacheOnly});
    if(ticket.status!=='running'){
      if(!canRead&&ticket.reason==='needs_live_search')return ticket;
      if(ticket.reason==='cache_only')ticket.reason=missing?'tool_unavailable':!canRead?'needs_live_search':'cache_only';
      if(ticket.capture_scope && ['cache','stale','recorded'].includes(ticket.status)){
        ticket.evidence=await research({op:'page',id:ticket.id},ticket.capture_scope);
        if(ticket.evidence.gap==='no_saved_text')delete ticket.origin;
      }
      return ticket;
    }
    const newHandles=new Map();
    let r,info;
    try {
      if(xhs){
        fn=io[xhsNames[ticket.instance]+tool];
        if(!fn || (handle && handle.instance!==ticket.instance))throw Error('XHS route mismatch');
      }
      if(saved){
        const h=vault({op:'read',instance:ticket.instance,note:params.feed_id,version:saved.version});
        if(!h?.token)throw Error('private handle unavailable');
        handle.token=h.token;
      }
      const actual=profile?{user_id:args.user_id,tab:'note',xsec_token:handle.profileToken}:
        handle?{...args,...ticket.detail_params,xsec_token:handle.token}:
        ['baidu','tavily'].includes(provider)?{...args,psm_call_id:ticket.id}:args;
      const sent=nativeArgs(provider,tool,actual);
      if(provider==='firecrawl'&&tool==='firecrawl_credit_usage')firecrawlLeft=null;
      if(provider==='firecrawl'&&tool!=='firecrawl_credit_usage'&&firecrawlLeft!==null)
        firecrawlLeft=Math.max(0,firecrawlLeft-(args.pages??1));
      r=await fn(sent);
      info=providerError(provider,r)||decode(provider,tool,sent,r,newHandles);
      if(provider==='web'&&['open','click'].includes(tool)){
        const ref=r?.structuredContent?.ref_id??r?.ref_id;
        if(/^turn\d+view\d+$/.test(ref))liveRefs.set(ticket.id,ref);
      }
      if((provider==='web'&&['find','click','screenshot'].includes(tool))||(provider==='firecrawl'&&args.document))
        info=followupResult(tool,args,r,info);
    }catch(e){
      const code=e?.error_code??e?.error?.code??e?.status??e?.response?.status??e?.code;
      info=providerError(provider,{isError:true,structuredContent:{code,message:e?.message}})||
        {status:failure(e?.message||'')};
      if(xhs && e?.outcomeUnknown)info={status:'unknown'};
      else if(xhs && info.status==='error' && (e?.cause?.code==='ECONNREFUSED'||code==='ECONNREFUSED'))
        info.error_code='CONNECT_FAILED';
    }
    const cost=usage(r);
    const binding=options[boundSource]||ticket.capture_scope;
    const discovery=searchPair(provider,tool);
    if(discovery&&binding&&['success','partial'].includes(info.status)){
      if(!info.searchRows){info.items=[];info.partial=true}
      if(info.items.some(x=>!publicURL(x.url)||(!x.abstract&&!x.body)||x.summary_truncated))info.partial=true;
    }
    if(info.partial&&info.status==='success')info.status='partial';
    const result=await finishRead(ticket,info,cost,xhs&&tool==='get_feed_detail',r,binding,discovery);
    // Never serialize raw responses or the note handles into history or cache.
    if(provider==='firecrawl'&&tool==='firecrawl_credit_usage'&&result.status==='success')observeCredit(r);
    if(!xhs&&options.onLive&&!info.filtered&&!result.filtered&&['success','partial'].includes(result.status))options.onLive(r);
    if(ticket.capture_scope && ['success','partial'].includes(result.status)){
      result.capture_scope=ticket.capture_scope;
      result.evidence=await research({op:'page',id:result.id},ticket.capture_scope);
    }
    if(!xhs)return {...result,...cost};
    const routed={...result,preferred:ticket.preferred,route:ticket.route,wait_ms:ticket.wait_ms};
    if(vault&&tool==='search_feeds'&&newHandles.size&&['success','partial'].includes(result.status)){
      const summary=vault({op:'save',instance:ticket.instance,call:ticket.id,
        items:[...newHandles].map(([id,h])=>[id,h.token])});
      if(!summary)routed.privateCache='unavailable';
    }
    if(vault&&result.status==='login'&&!saved)vault({op:'clear',instance:ticket.instance});
    if(saved&&handle?.instance===ticket.instance&&(!options.source?.id||info.invalidNote||result.status==='login')){
      let outcome=result.status;
      if(result.status==='error'&&info.invalidNote)outcome=info.invalidNote;
      const recorded=vault({op:'result',instance:ticket.instance,note:params.feed_id,
        version:saved.version,outcome,call:ticket.id,direct:!options.source});
      routed.privateCache=recorded?.recorded?outcome:'unrecorded';
      if(['invalid','unavailable'].includes(outcome))routed.needs_relocation=true;
    }
    if(['success','partial'].includes(result.status)){
      for(const [id,info] of newHandles){
        const live={...info,instance:ticket.instance,searchId:ticket.id,query:params};
        handles.set(id,live);
        if(/^[0-9a-f]{24}$/i.test(info.userId||''))authors.set(info.userId,live);
      }
      if(handle && tool==='get_feed_detail')
        handle.comments=new Set(result.payload?.comments?.map(c=>c.id)||[]);
    }
    const other=ticket.instance==='A'?'B':'A';
    if((result.status!=='timeout'&&result.error_code!=='CONNECT_FAILED')||
       (saved&&!handle.query)||options.noRetry||options.retryOf||ticket.instance!==ticket.preferred||
       !available.includes(other)||!['search_feeds','get_feed_detail'].includes(tool))return routed;
    // A second *admitted* search. Never move a search credential between sessions.
    if(handle && typeof io[xhsNames[other]+'search_feeds']!=='function')return routed;
    const handoff=await call('xhs','search_feeds',handle?handle.query:params,{retryOf:ticket.id});
    const previous={id:ticket.id,instance:ticket.instance,status:result.status};
    if(!handle)return {...handoff,previous};
    const next=handles.get(args.feed_id);
    if(next?.instance!==other||next.searchId!==handoff.id)
      return {...routed,relocation:{id:handoff.id,instance:handoff.instance,status:handoff.status},needs_review:true};
    const detail=await call('xhs',tool,args,{...options,noRetry:true});
    return {...detail,previous,relocated_by:handoff.id};
  }
  async function search(keyword, filters={}, fallbackQuery='',options={}){
    const first=await call('xhs','search_feeds',{keyword,filters},options);
    if(first.status==='skipped')return first;
    if(!fallbackQuery||['success','cache'].includes(first.status)||first.payload?.items?.length&&first.status==='partial')return first;
    // A separately authored public query only. Do not retry a blocked site.
    if(/小红书|xiaohongshu|xhslink/i.test(fallbackQuery))return first;
    return {...first,fallback:await call('web','search',{search_query:[{q:fallbackQuery}],response_length:'short'})};
  }
  const detail=(feed_id,deep=false,options={})=>{
    if(![false,true,'standard','focused','deep'].includes(deep))throw Error("Unknown comment level");
    return call('xhs','get_feed_detail',{feed_id,load_all_comments:!!deep},
      {...options,level:deep===true?'auto':deep||undefined});
  };
  // Old chats may see just A. Run the entire read in one local process so that
  // credentials never travel through shell input, stdout or across instances.
  async function xhsBatch(keyword,{filters={},details=[],deep=false,profile=false,cacheProfile,wait}={}){
    if(typeof keyword!=='string'||!keyword.trim()||!Array.isArray(details)||
       details.some(x=>!(Number.isInteger(x)&&x>=0)&&!(typeof x==='string'&&/^[a-f0-9]{24}$/i.test(x))))
      throw Error('Invalid public query');
    return session({op:'search',keyword,filters,details,deep,profile,cacheProfile,wait})
  }
  async function session(input){
    return subprocess(input,'node personal-signal-monitor/tools/xhs_session.cjs');
  }
  // Opt-in only. Legacy call/search/detail and the leased PhD host keep their contracts.
  function researchFor(run,subject){
    const ok=x=>typeof x==='string'&&/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(x);
    if(!ok(run)||!ok(subject)||task==='phd_admissions')throw Error('Invalid public research binding');
    return req=>research(req,{run,subject});
  }
  async function research(req,scope){
    if(task==='phd_admissions')throw Error('Use the leased PhD runner');
    const {op,value,hint,name}=req;
    if(Object.hasOwn(followups,op)||['document','image','profile'].includes(op))return boundAction(req,scope);
    if(op==='source'){
      const {provider,tool,params,onLive}=req;
      const supported=(provider==='web'&&['search','open'].includes(tool))||
                      (provider==='firecrawl'&&['firecrawl_search','firecrawl_scrape'].includes(tool));
      if(params?.document||!scope||!managedSearch||!(searchPair(provider,tool)||supported)){
        throw Error('Unsupported periodic source');
      }
      const result=await call(provider,tool,params,{[boundSource]:scope,onLive});
      const {payload,origin,...receipt}=result;
      if(!['cache','stale','success','partial'].includes(receipt.status))return receipt;
      const view=await research({op:'page',id:receipt.id,hint,name},scope);
      return {...receipt,...view};
    }
    if(op==='search'||op==='detail'){
      const detail=op==='detail';
      if(typeof value!=='string'||!value.trim()||(detail&&!/^[0-9a-f]{24}$/.test(value)))
        throw Error('Public term or note ID required');
      return session({op:'research',scope,tool:detail?'get_feed_detail':'search_feeds',
        args:detail?{feed_id:value,load_all_comments:!!req.level}:{keyword:value,filters:req.filters||{}},
        hint,name,options:{level:req.level,cacheProfile:req.cacheProfile,wait:req.wait}});
    }
    if(['find','open','tavily','extract'].includes(op)){
      return subprocess({op,value,hint,name,scope},'& $psmSearchPython -B -I -X utf8 personal-signal-monitor/tools/research.py',connectorPython);
    }
    if(!['context','brief','page','read','excerpt','verify'].includes(op))throw Error('Unknown research operation');
    const {id,ids,key,ref,page,quote}=req;
    return subprocess({op,id,ids,key,ref,hint,name,page,quote,scope},'python -B -X utf8 personal-signal-monitor/tools/research.py');
  }
  async function subprocess(input,program,setup=''){
    const json=JSON.stringify({...input,task,announcement_gap:announcementGap});
    const bytes=utf8(json);
    if(bytes.length>12000||/xsec[_-]?token|cookie|authorization|api[_-]?key|password|bearer /i.test(json))
      throw Error('Only public search data is accepted');
    const cmd=setup+"$OutputEncoding=[Text.UTF8Encoding]::new($false);[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"+b64(bytes)+"')) | "+program;
    let r=await io.exec_command({cmd,max_output_tokens:120000,yield_time_ms:30000});
    let output=r.output||'';
    while(Number.isInteger(r.session_id)){
      r=await io.write_stdin({session_id:r.session_id,chars:'',yield_time_ms:20000,max_output_tokens:120000});
      output+=r.output||'';
    }
    if(r.exit_code!==0)throw Error('PSM local operation failed. Reconcile before retrying.');
    return JSON.parse(output);
  }
  async function tokenStats(){
    if(!localReads)throw Error('Use the local stats CLI');
    return session({op:'token_stats'});
  }
  const plan=(candidates=[])=>rpc({op:'watch_plan',task,candidates:[...new Set(candidates)]});
  const watch=(note,priority,reason,depth)=>rpc({op:'watch_set',task,note,priority,reason,depth});
  const gaps=()=>rpc({op:'xhs_pending',task,announcement_gap:announcementGap});
  async function revisit(feedId,keyword,deep='focused',options={}){
    const first=await detail(feedId,deep,options);
    if(options.cacheOnly||first.paused||first.reason!=='needs_live_search'||!keyword)return first;
    const list=await search(keyword,{},'',options);
    if(!['success','partial'].includes(list.status)||!list.payload?.items?.some(i=>i.id===feedId))
      return {...first,relocation:{id:list.id,status:list.status}};
    return {...await detail(feedId,deep,options),relocated_by:list.id}
  }
  async function profile(feedId){
    const user=handles.get(feedId)?.userId;
    if(!authors.has(user))return {status:'blocked',reason:'needs_live_search'};
    return call('xhs','user_profile',{user_id:user,tab:'note'});
  }
  const policy=()=>rpc({op:'policy',task});

  // This boundary is for a trusted interactive host. No query result, raw RPC
  // argument or boolean passed to call() grants authority to contact a person.
  async function prepareContact({action,feed_id,comment_id='',content}){
    const p=await policy();
    if(p.mode!=='manual'||!p.review_actions)return {status:'skipped',reason:'action_disabled'};
    if(!['comment','reply','dm'].includes(action)||typeof content!=='string'||!content.trim()||
       typeof comment_id!=='string'||(action==='reply')!==!!comment_id)
      throw Error('请核对互动类型、内容和目标评论');
    const h=handles.get(feed_id);
    if(!h||h.instance!==p.xhs_primary)return {status:'blocked',reason:'needs_primary_search'};
    if(action==='reply'&&!h.comments?.has(comment_id))return {status:'blocked',reason:'unverified_comment'};
    if(action==='dm'&&!authors.has(h.userId))return {status:'blocked',reason:'unverified_recipient'};
    const draft=Object.freeze({task,instance:h.instance,action,feed_id,comment_id,
      recipient:action==='dm'?h.userId:'',content});
    return {status:'review_required',draft,digest:sha256(JSON.stringify(draft))};
  }

  async function sendApproved(input){
    const preview=await prepareContact(input);
    if(preview.status!=='review_required')return preview;
    const {draft,digest}=preview;
    const {instance,action,feed_id,comment_id,content}=draft;
    const h=handles.get(feed_id);
    const fn=action==='dm'?contactHost?.sendPrivateMessage:
      io[xhsNames[instance]+(action==='reply'?'reply_comment_in_feed':'post_comment_to_feed')];
    if(typeof fn!=='function')return {status:'handoff_required',reason:'transport_unavailable'};
    if(typeof contactHost?.approvalFor!=='function')return {status:'review_required'};
    const decision=await contactHost.approvalFor(draft,digest);
    if(decision?.digest!==digest||decision.approved!==true||typeof decision.id!=='string'||
       !decision.id.trim()||!(decision.expiresAt>Date.now())||!Number.isSafeInteger(decision.expiresAt))
      return {status:'blocked',reason:'approval_required'};
    const approval=sha256(decision.id.trim());
    const ticket=await rpc({op:'contact_begin',task,instance,action,approval,request_hash:digest});
    if(ticket.status!=='running')return ticket;
    let state='unknown';
    try{
      if(handles.get(feed_id)===h && decision.expiresAt>Date.now()){
        const response=await fn(action==='dm'?{instance,recipient:draft.recipient,content}:
          {feed_id,content,xsec_token:h.token,...(comment_id?{comment_id}:{})});
        const msg=(response?.content||[]).map(x=>x.text||'').join(' ');
        const result=response?.structuredContent??parse(msg);
        const problem=failure(result?.message||msg);
        if(['verification','restricted','login','quota'].includes(problem))state=problem;
        else if(!response?.isError && !result?.error && result?.success===true)state='accepted';
      }
    }catch{ /* An interrupted write may have reached the recipient. Never retry. */ }
    try{return await rpc({op:'contact_end',task,approval,state})}
    catch{return {status:'unknown',reason:'receipt_unconfirmed'}}
  }
  return {call,research,researchFor,search,detail,revisit,tokenStats,profile,policy,prepareContact,sendApproved,xhsBatch,plan,watch,gaps,
    credit:(id,event)=>rpc({op:'credit',task,id,event}),status:()=>rpc({op:'status'})};
})
