# 寒假实习线索与食宿成本

实际调研按[重点笔记复查](../note-watch.md)轮换重点。招满和重新开放分别使用稳定的 `recruitment_closed` 和 `recruitment_reopened` 变化标记，原岗位键、审核选择和已投记录保持独立。

**默认输出为本地简报。** 模板不授权收信、发信、私聊、上传附件或提交申请。目标城市、可到岗日期、最短时长、方向、可承担成本等由本人在本机确定，公开查询只使用与岗位有关的词。

## 先判断是否值得核实

按[工具分工](../public-research.md)和[统一检索](../retrieval.md)轮换查询词，先查公开岗位页，再查带日期的招聘帖和关键评论。复查旧帖新回复时保留原帖出处、公开作者、发布日期、笔记与评论编号。无法取全记录缺口。除明确已截止且无补录、仅往年或无法定位的传闻外，有据可查的机会可以先列为待核实。

逐岗核对职责、城市、到岗日、持续时间、每周出勤、剩余名额、转正条件、筛选流程、薪资、住宿、餐补和入口。岗位页可打开只能说明页面可访问。面试难度、入职硬条件和个人适配分开判断。缺少食宿细节时先列线索，不用猜测值补齐预算。

除需到场岗位外，每轮分别核对这两类机会，并记录各自的覆盖缺口。

| 补充范围 | 需要核实的条件 |
|---|---|
| 线上与远程 | 是否全程线上、地域限制、线下报到或到场次数、每周工时、时区、设备与算力、实际用工方及计薪周期。线上面试不能证明可以远程工作 |
| 冬令营与课题实践 | 核对主办方官网、任务详情、组队与分工、指导部门、成果验收、签发单位及证明条件。签章未知时单列待核。无薪、收费及风险分别说明，排除付费买证、纯培训或仅宣讲的活动 |

若一个项目只允许选择一个方向，沿用同一项目键。新课题影响选择时记录一次实质更新。远程冬令营可以同时带两个分类，简报中只计算一次。

### 虚构预算示例

按同一时间段估算可留存金额。已确认日薪 × 预计出勤天数 ＋ 同期可靠补贴 − 住宿 − 餐饮 − 通勤 − 往返交通分摊。注明币种、出勤假设及补贴适用条件，免费住宿或已含餐费避免重复计算。

示例按一个月、人民币口径，日薪 180 元，预计出勤 20 天，餐补 200 元，餐饮 900 元，通勤 200 元，往返分摊 300 元。扣住宿前剩余 2,400 元。住宿未知时写“尚需核实是否提供宿舍及月租”，不要把 2,400 元当作最终结余。上述数字只说明算法。

## 入账格式

使用 `winter_internship` 和 `internship`。一个岗位沿用单位、批次、城市、岗位号组成的 `key`，换平台不换键。新增独立团队、地区或批次另列。同一对象的实质变化用稳定的 `change` 或更新后的 `deadline`。各来源强度与扫描状态沿用[双端规则](parallel.md)。

```json
{
  "task": "winter_internship",
  "status": "partial",
  "error": "示例论坛暂不可见",
  "items": [{
    "kind": "internship",
    "key": "示例实验室/寒假第1批/示例市/DEV-02",
    "title": "示例实验室研发实习",
    "source": "report",
    "url": "https://example.org/posts/dev-02",
    "published_at": "2030-01-02T09:00:00+08:00",
    "summary": "岗位说明包含出勤及餐补，剩余名额与住宿待核实",
    "review": {
      "channel": "platform",
      "mode": "onsite",
      "program": "internship",
      "entry": "https://example.org/internships/dev-02",
      "method": "核对平台岗位号与报名截止",
      "conditions": "每周五天，起止日期待核实",
      "pay": "日薪及餐补见原帖，住宿未披露"
    }
  }]
}
```

这是虚构样本，勿写入业务台账。离线回放可将样本存为仓库内 `runtime/examples/winter.json`，再从[父目录](README.md)执行以下命令。

```powershell
$runner = 'personal-signal-monitor/run_psm.py'
$opts = @('signals','--db','runtime/examples/winter.sqlite3','--at','2030-01-02T10:00:00+08:00')
python -B -X utf8 $runner @opts ingest runtime/examples/winter.json
python -B -X utf8 $runner @opts pending --task winter_internship
```

## 已有审核页的可选同步

审核页适配器依赖兼容的原始页面、业务台账和本机 `config/local.winter.json`。公开仓库不提供私人审核页。离线示例库与实际审核页隔离，勿将上面的示例文件传给实际页面。结构约定可参考[合成页面测试](../../tests/test_winter_review.py)。

- `url` 指证据出处，`review.entry` 指经核实的同岗公开投递链接。仅有平台职位页用 `platform`，有官网直达页优先 `official`。邮件或私信线索用 `email` 或 `dm`，仅展示文字参考。主页或转载缺少明确入口用 `verify`。
- `review` 只补充展示，不参与证据指纹。可提供 `method`、`author`、`post`、`conditions`、`pay`。如有对应的已核验材料，可填 `resume` 版别与 `fit` 理由，不复制附件、私人地址或邀请链接。保留每次完整补充信息。
- `review.mode` 接受 `remote`、`hybrid`、`possible`、`onsite`、`unknown`，分别表示明确全远程、混合、远程限制待核、到场、未知。`review.program` 可填 `internship`、`camp`、`project`。`team` 记录分组、答辩、交付物，`proof` 记录证明与签章。仅补分类时无需重复提醒。
- 获准同步且已完成真实业务入账时，`winter_review --scan` 使用同一份本机输入。随后以同一输入执行 `winter_review --check --scan`。检查返回 0 且 `changed=false` 代表一致，2 代表有差异，1 表示失败。首次编号保持审核意见关联，核对 `added`、`updated` 与历次编号。失败保留原页和输入，单独复核同步，勿用 `outreach build` 覆盖旧页。

简报按 `PSMWIN` 加提醒编号列出变化、时间地点、证据强度、原出处、可操作入口及一个最值得核实的问题。审核页同步、外部通知回执和本人已投是三种独立事实。页面故障不触发再次入账或重复通知。仅在另行明确授权后，外部交付才适用[回执核对规则](parallel.md)。
