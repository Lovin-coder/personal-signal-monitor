// Pure rendering checks. No browser, private application page or external account.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const here = name => fs.readFileSync(path.join(__dirname,"..",name),"utf8");
const {profile} = JSON.parse(here("config/winter.example.json"));
profile.resources = {PSMWIN1:{href:"reports/example.html",label:"示例报告"}};
const shell = {
  document: {getElementById(id){
    assert.equal(id,"winter-profile");
    return {textContent:JSON.stringify(profile)};
  }},
  get:()=>({state:"待审核"}),
  openLink:(url,label)=>"["+label+"]("+url+")",
  esc:value=>String(value).replaceAll("<","&lt;"),
  cp:()=>""
};
vm.runInNewContext(here("src/psm/winter.js"),shell);
const row = {idx:"PSMWIN1",name:"示例单位",role:"研发",loc:"示例市",title:"实践",
  seen:"2030-01-01T10:00:00+08:00", label:"入口待核", deadline:"未见截止时间",
  channel:"verify",source:"",entry:"",codes:["PSMWIN1"],code:"PSMWIN1",
  extra:{mode:"remote",program:"camp",team:"<分组>",proof:"证明待核"}};
row.format = shell.winterFormat(row);
assert.equal(row.format.label,"全程线上 · 冬令营／实训营");
assert.equal(shell.winterFormat({...row,extra:{},summary:"可远程"}).mode,"possible");
const words = shell.winterWords(row);
assert.equal(words.subject,"研发实习"+profile.subjectSuffix);
assert(words.body.startsWith(profile.greeting));
assert(words.body.endsWith(profile.emailClosing));
const view = shell.winterDetail(row);
assert(view.includes("reports/example.html"));
assert(view.includes("证明待核"));
assert(!view.includes("<分组>"));
assert(!shell.winterDetail({...row,idx:"PSMWIN2"}).includes("reports/example.html"));
const closed=shell.winterDetail({...row,channel:"email",closed:true,expired:true});
assert(closed.includes("已停止招聘"));
assert(!closed.includes("邮件参考稿"));
console.log("PASS: review text, remote camp, stable resource ID, escaping");
