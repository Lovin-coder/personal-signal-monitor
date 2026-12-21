// Pure rendering checks. No browser, private application page or external account.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const here = name => fs.readFileSync(path.join(__dirname,"..",name),"utf8");
const {profile} = JSON.parse(here("config/winter.example.json"));
profile.resources = {PSMWIN1:{href:"reports/example.html",label:"示例报告",
  resume:{topic:"示例 <课题>",filename:"智能体（PSM版）.pdf"}}};
profile.reviewBatch = {date:"2026-12-16",ids:["PSMWIN1","PSMWIN2","PSMWIN3"],
  drafts:{PSMWIN2:"示例雇主",PSMWIN3:"已变更雇主"},
  groups:[{label:"入口复核",summary:"原链接 <待核>",ids:["PSMWIN1"]}]};
let jumped;
let draftScrolled=false;
const storage=new Map();
const elements={"fitFilter":{value:""},"winter-draft-attachment":{
  scrollIntoView(){draftScrolled=true;}
}};
const shell = {
  key:'winter-ui-test',sentLog:{},reviewLog:{},
  localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)},window:{addEventListener(){}},
  document: {getElementById(id){
    assert.equal(id,"winter-profile");
    return {textContent:JSON.stringify(profile)};
  },createElement(){
    return {setAttribute(){},addEventListener(name,callback){this[name]=callback;}};
  },head:{append(){}}},
  $:id=>elements[id],
  Option:class {constructor(text,value){Object.assign(this,{text,value});}remove(){}},
  checkedPacket:r=>r.idx==="PSMWIN2"?{kind:"email-draft"}:null,
  jump:id=>{jumped=id;},
  get:id=>({state:id==="PSMWIN4"?"拟投":"待审核"}),
  pop(){},
  file:(dir,name)=>dir+"/"+name,
  openLink:(url,label)=>"["+label+"]("+url+")",
  esc:value=>String(value).replaceAll("<","&lt;"),
  cp:()=>""
};
vm.runInNewContext(here("src/psm/winter.js")+"\nglobalThis.markForReview=row=>toggleWinterReviewMark(row);",shell);
const row = {idx:"PSMWIN1",winter:true,name:"示例单位",role:"研发",loc:"示例市",title:"实践",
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
assert(view.includes("简历/智能体（PSM版）.pdf"));
assert(view.includes("示例 &lt;课题>"));
assert(view.includes("证明待核"));
assert(!view.includes("<分组>"));
assert(!shell.winterDetail({...row,idx:"PSMWIN2"}).includes("reports/example.html"));
assert(!shell.winterDetail({...row,idx:"PSMWIN2"}).includes("PSM版"));
const closed=shell.winterDetail({...row,channel:"email",closed:true,expired:true});
assert(closed.includes("已停止招聘"));
assert(!closed.includes("邮件参考稿"));
const draft={to:"hr@example.test",subject:"示例岗位申请",body:"您好，简历见附件。",
  filename:"示例简历.pdf",eml:"PSMWIN2_邮件草稿.eml",why:"已核对的简历"};
const prepared=shell.winterDetail({...row,idx:"PSMWIN2",channel:"email"},draft);
assert(prepared.includes("本机邮件草稿 · 待审核"));
assert(prepared.includes("简历/示例简历.pdf"));
assert(prepared.includes('href="邮件草稿/PSMWIN2_邮件草稿.eml" download'));
assert(!prepared.includes("邮件参考稿"));
const options=[];
let panel;
const draftRow={...row,idx:"PSMWIN2",channel:"email",codes:["PSMWIN2"],search:"psmwin2"};
const newRow={...row,idx:"PSMWIN4",codes:["PSMWIN4"],search:"psmwin4"};
shell.mountWinterReviewBatch([{...row,search:"psmwin1"},draftRow,
  {...row,idx:"PSMWIN3",channel:"email"},newRow],
  {add:o=>options.push(o),querySelector:()=>null},{before:p=>{panel=p;}});
assert.equal(panel.id,"winter-review-batch");
assert(panel.innerHTML.includes('data-review-id="PSMWIN2" data-show-draft="true"'));
assert(panel.innerHTML.includes("原链接 &lt;待核>"));
assert(!panel.innerHTML.includes("已变更雇主"));
assert.deepEqual(options.map(o=>[o.value,o.text]),[["review-batch","上一批待复核（3）"],
  ["review-drafts","待确认邮件草稿（1）"],["review-checks","入口与岗位复核（1）"]]);
assert(shell.winterMatch(draftRow,"review-drafts","psmwin2",""));
assert(!shell.winterMatch(draftRow,"review-checks","",""));
panel.click({target:{closest:()=>({dataset:{reviewId:"PSMWIN2",showDraft:"true"}})}});
assert.equal(jumped,"PSMWIN2");
assert(draftScrolled);
assert(!panel.innerHTML.includes('data-review-id="PSMWIN4"'));
shell.markForReview(newRow);
assert(panel.innerHTML.includes('data-review-id="PSMWIN4"'));
assert(panel.innerHTML.includes('本批手动标记 1 项'));
assert(shell.winterMatch(newRow,"review-manual","psmwin4","拟投"));
assert.deepEqual(JSON.parse(storage.get('winter-ui-test-review-marks-v1')),["PSMWIN4"]);
shell.markForReview(newRow);
assert(!panel.innerHTML.includes('data-review-id="PSMWIN4"'));
console.log("PASS: review text, remote camp, stable resource ID, escaping");
