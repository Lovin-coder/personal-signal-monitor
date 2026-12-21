// Run the audit adapter exclusively against synthetic configuration and metadata.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const audit = eval(fs.readFileSync(path.join(__dirname, "../tools/audit_local.js"), "utf8"));
const task = "winter_internship";
const binding = {
  cwd: "example-workspace",
  since: "2030-01-01T00:00:00+08:00",
  until: "2030-01-02T00:00:00+08:00",
  threads: {[task]: "11111111-1111-1111-1111-111111111111"}
};
const startedAt = Date.parse(binding.since)/1000;
const tool = {type:"mcpToolCall", id:"demo", server:"zhihu", tool:"zhihu_search",
              status:"completed", arguments:"do-not-collect"};
function fake(config, cwd = binding.cwd) {
  const state = {reads:0, writes:0};
  return {
    state,
    async exec_command({cmd}) {
      if (cmd.startsWith("Get-Content ")) {
        assert(cmd.endsWith("personal-signal-monitor/config/local.audit.json"));
        return {exit_code:config ? 0 : 1, output:JSON.stringify(config)};
      }
      state.writes++;
      assert(cmd.endsWith("trial_audit.py capture "+task+" -"));
      assert(!cmd.includes("do-not-collect"));
      assert(!cmd.includes("interactive"));
      assert(!cmd.includes(binding.threads[task]));
      return {exit_code:0, output:JSON.stringify({added:1,updated:0,unchanged:0})};
    },
    async mcp__codex_app__read_thread(args) {
      state.reads++;
      assert.equal(args.threadId,binding.threads[task]);
      assert.equal(args.includeOutputs,false);
      const turn = {startedAt,completedAt:startedAt+1,items:[tool]};
      const data = args.itemCursor
        ? {threadId:args.threadId,turnId:"two",items:[{type:"userMessage"}]}
        : {thread:{id:args.threadId,cwd},page:{},turns:[
          {...turn,id:"one"},
          {...turn,id:"two",items:[{...tool,id:"interactive"}],nextItemCursor:"another"}
        ]};
      return {content:[{text:JSON.stringify(data)}]};
    }
  };
}
async function main(){
  for(const cfg of [null,{}, {...binding,cwd:""}, {...binding,threads:{}},
                    {...binding,until:binding.since}, {...binding,since:"2030-01-01"}]){
    const io = fake(cfg);
    await assert.rejects(audit(task,true,io),/configuration|binding/);
    assert.deepEqual(io.state,{reads:0,writes:0});
  }
  const wrong = fake(binding,"another-project");
  await assert.rejects(audit(task,true,wrong),/Wrong project/);
  assert.equal(wrong.state.writes,0);
  const io = fake(binding);
  await assert.rejects(audit("other",true,io),/Unknown/);
  assert.deepEqual(await audit(task,true,io),{task,turns:1,added:1,updated:0,unchanged:0});
  assert.deepEqual(io.state,{reads:2,writes:1});
  const ro = fake(binding);
  assert.deepEqual(await audit(task,true,ro,true),[[startedAt,startedAt+1,0]]);
  assert.deepEqual(ro.state,{reads:2,writes:0});
  for(const name of ["xiaohongshu","mcp__xiaohongshu_b"]){
    tool.server=name;
    assert.deepEqual(await audit(task,true,fake(binding),true),[[startedAt,startedAt+1,1]]);
  }
  console.log("PASS: local bindings, project boundary, pagination, metadata only");
}
main().catch(e=>{console.error(e); process.exitCode=1});
