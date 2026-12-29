// Offline provider fixtures. No accounts, persisted databases or live requests.
const {strict: assert} = require("node:assert");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {spawnSync} = require("node:child_process");
const root = join(__dirname, "..");
const factory = eval(readFileSync(join(root, "tools", "retrieve.js"), "utf8"));
const packet = obj => ({content:[{type:"text", text:JSON.stringify(obj)}]});

// Isolate projection from the authorization layer. Use the actual Python
// allowlist and validate that a second pass on the cached fields is stable.
async function rpc({cmd}) {
  const encoded = cmd.match(/FromBase64String\('([A-Za-z0-9+/=]+)'\)/)[1];
  const request = Buffer.from(encoded, "base64").toString();
  const data = JSON.parse(request);
  if (data.op === "begin") {
    return {exit_code:0, output:JSON.stringify({id:"example", status:"running"})};
  }
  assert.equal(data.op, "end");
  assert(!request.includes("private-fixture"));
  assert(Buffer.byteLength(request) <= 18000);
  const r = spawnSync("python", ["-B", "-X", "utf8", "-c", [
    "import json, sys",
    "sys.path.insert(0, 'src')",
    "from psm.retrieval_safe import safe_payload",
    "data = json.load(sys.stdin)",
    "data['payload'] = safe_payload(data['payload'])",
    "assert data['payload'] == safe_payload(data['payload'])",
    "print(json.dumps(data))",
  ].join("\n")], {cwd:root, input:request, encoding:"utf8"});
  assert.equal(r.status, 0, r.stderr);
  return {exit_code:0, output:r.stdout};
}

async function exercise() {
  const id = "1098765432109876543";
  const io = {
    exec_command:rpc,
    mcp__zhihu__global_search:async()=>packet({code:0, data:{items:Array.from({length:20}, (_, i)=>({
      content_id:id, title:"合成招聘笔记 " + i, url:"https://example.org/item/"+i,
      summary:"摘要" + "应用开发".repeat(800), edit_time:1704067200,
      author_avatar:"private-fixture",comment_info_list:[{content:"private-fixture"}]
    }))}}),
    mcp__zhihu__zhihu_search:async()=>({structuredContent:{Data:{Items:[
      {Title:"甲",ContentText:"内容",Url:"https://example.org/post",ContentID:id,
        CreateTime:"1704067200123",EditTime:1704153600},
      {title:"乙",content_text:"独立样本",create_time:0,edit_time:"2024-01-01T19:00:00Z"},
      {title:"丙",summary:"  ",contentText:"第二候选",publishTime:"2024-03-01",
        createTime:"2024-02-29T21:45:00+08:00", editTime:"2024-03-02T09:00:00+08:00"},
      {title:"丁",url:"https://example.org/d",create_time:"2024-02-31",edit_time:"private-fixture",date:"bad"},
      {title:"戊",summary:{nested:"private-fixture"},snippet:"备用摘要",date:"2024-08-23"},
      {title:"己",summary:"邮箱 sample@example.org 公开",create_time:"2024-01-01T03:00",edit_time:0,
        id:Number.MAX_SAFE_INTEGER+10},
      {title:"rejected",summary:"do not forward",url:"https://example.org/?signature=private-fixture"}
    ]}}}),
    mcp__bailian_websearch__bailian_web_search:async()=>packet({status:200,request_id:"private-fixture",
      tools:[],pages:[{snippet:"可用短摘",title:"示例结果",url:"https://example.org/position",
        hostname:"example.org",hostlogo:"private-fixture"}]}),
    mcp__baidu_search__baidu_web_search:async args=>{
      assert.equal(args.psm_call_id,'example');
      return packet({items:[{title:'百度公告',url:'https://example.org/baidu',summary:'公开摘要',published_at:'2026-12-18'}]});
    },
    mcp__tavily__tavily_extract:async args=>{
      assert.equal(args.psm_call_id,'example');
      return packet({items:[{title:'网页正文',url:'https://example.org/doc',summary:'内容'.repeat(3000)}],partial:true,creditsUsed:1});
    }
  };
  const m = factory("bank_and_cmb_internship", io);
  const all = await m.call("zhihu", "global_search", {query:"示例",count:20});
  assert.equal(all.status,"success");
  assert.equal(all.payload.items.length,20);
  for (const item of all.payload.items) {
    assert.equal(item.id,id);
    assert.equal(item.date_kind,"edited");
    assert.equal(item.date,"2024-01-01T08:00:00+08:00");
    assert.equal(item.edited_at,item.date);
    assert.equal(item.published_at,undefined);
    assert.equal(item.created_at,undefined);
    assert(item.summary.startsWith("摘要") && item.summary.length > 50);
    assert.equal(item.summary_truncated,true);
  }
  const site = await m.call("zhihu","zhihu_search",{query:"实习"});
  assert.equal(site.status,"partial");
  assert.equal(site.payload.items.length,6);
  const [a,b,c,d,e,f] = site.payload.items;
  assert.equal(a.id,id);
  assert.equal(a.summary,"内容");
  assert.equal(a.date_kind,"created");
  assert.equal(a.created_at,"2024-01-01T08:00:00.123+08:00");
  assert.equal(a.date,a.created_at);
  assert.equal(a.edited_at,"2024-01-02T08:00:00+08:00");
  assert.equal(b.summary,"独立样本");
  assert.equal(b.date,"2024-01-02T03:00:00+08:00");
  assert.equal(c.date_kind,"published");
  assert.equal(c.date,"2024-03-01");
  assert.equal(c.summary,"第二候选");
  assert.equal(d.date,"");
  assert.equal(d.date_kind,undefined);
  assert.equal(e.date_kind,"unspecified");
  assert.equal(e.summary,"备用摘要");
  assert.equal(f.id,"");
  assert.equal(f.date,"");
  assert.equal(f.url,"");
  assert(!f.summary.includes("@"));
  const ali = await m.call("bailian","bailian_web_search",{query:"公开测试"});
  assert.equal(ali.status,"success");
  assert.deepEqual(ali.payload.items,[{
    id:"",title:"示例结果",url:"https://example.org/position",summary:"可用短摘",date:""
  }]);
  io.mcp__baidu_search__baidu_web_fetch=async args=>{
    assert.equal(args.psm_call_id,'example');
    return packet({items:[{url:args.url,title:'公告',summary:'正文'.repeat(500)}]});
  };
  const fetched=await m.call('baidu','baidu_web_fetch',{url:'https://example.org/doc'});
  assert.equal(fetched.payload.items[0].summary_truncated,true);
  assert.equal(fetched.payload.items[0].title,'公告');
  const baidu=await m.call('baidu','baidu_web_search',{query:'公开招聘'});
  assert.equal(baidu.payload.items[0].date_kind,'published');
  assert.equal(baidu.payload.items[0].title,'百度公告');
  const extracted=await m.call('tavily','tavily_extract',{urls:['https://example.org/doc']});
  assert.equal(extracted.status,'partial');
  assert.equal(extracted.units,1);
  assert.equal(extracted.payload.items[0].summary_truncated,true);
  io.mcp__baidu_search__baidu_web_search=async()=>packet({error_kind:'quota',error_code:'QUOTA_USER_DAILY_FREE'});
  const baiduQuota=await m.call('baidu','baidu_web_search',{query:'另一个公开查询'});
  assert.equal(baiduQuota.status,'quota');
  assert.equal(baiduQuota.error_code,'QUOTA_USER_DAILY_FREE');
  io.mcp__bailian_websearch__bailian_web_search=async()=>{
    throw Object.assign(new Error("private-fixture"),{status:429});
  };
  const thrown=await m.call("bailian","bailian_web_search",{query:"示例"});
  assert.equal(thrown.status,"restricted");
  assert.equal(thrown.error_code,"429");
  io.mcp__bailian_websearch__bailian_web_search=async()=>packet({
    code:"AllocationQuota.FreeTierOnly",message:"private-fixture"
  });
  const quotaError=await m.call("bailian","bailian_web_search",{query:"示例"});
  assert.equal(quotaError.status,"quota");
  assert.equal(quotaError.error_code,"AllocationQuota.FreeTierOnly");
  io.mcp__zhihu__zhihu_search=async()=>packet({code:20001,message:"private-fixture"});
  const auth=await m.call("zhihu","zhihu_search",{query:"示例"});
  assert.equal(auth.status,"error");
  assert.equal(auth.error_code,"20001");
  io.mcp__zhihu__zhihu_search=async()=>packet({code:"private-fixture",message:"private-fixture"});
  const rejected=await m.call("zhihu","zhihu_search",{query:"示例"});
  assert.equal(rejected.status,"error");
  assert.equal(rejected.error_code,undefined);
  console.log("PASS: Zhihu and Bailian projection, timestamps, long CJK excerpts, privacy");
}
exercise().catch(e=>{console.error(e); process.exitCode=1;});
