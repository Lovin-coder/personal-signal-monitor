# 双端调研与重复提醒核对

**默认产物是本地候选清单。** 此模板不启动定时任务，不接入邮箱或云端。已分别授权的本机和云端任务可以独立发现线索。二者没有共享事务锁，即使本机成功领取提醒，也无法据此排除另一端正在交付。

## 一轮的输入

1. 从[五类范围](parallel-targets.md)选择本轮任务。先核对本地对象、待处理项与未决回执。通过[统一检索](../retrieval.md)查找公开证据，保留可验证链接、发布时间及覆盖缺口。为每个独立发现同一事实的实时调用登记同一个事件键。
2. 分别判断各端的发现。云端报告仅供核对，禁止复制成“本机独立发现”。检查报告时间、具体内容、有无截断和运行失败。只有执行状态时，发现与送达都记为未知。
3. 一轮一个 UTF-8 JSON。顶层含 `task`、`status`、`items`。完整扫描用 `ok`。部分来源不可用时用 `partial` 并补 `error`，保留可用条目。全失败用 `failed`、`error` 及空数组。完整扫描无结果也应登记。
4. 每项用 `kind`、`key`、`title`、`summary`、`source` 和 `url` 标明事实。核验过的一手页面用 `official`，其他用 `report`。没有公开链接的报告须有可定位的 `locator`，包括平台、原题、日期。按实际情况提供 `published_at`、`deadline`、`comment_id`、`change`。时间使用带时区的 ISO 格式。公开来源中移除联系方式、登录参数与私密邀请。

## 离线回放

在[示例约定](README.md)的父目录执行。以下虚构输入只写独立示例库，不发起网络调用。PowerShell 的标准输入需使用 UTF-8。

```powershell
$runner = 'personal-signal-monitor/run_psm.py'
$opts = @('signals','--db','runtime/examples/parallel.sqlite3','--at','2030-01-01T10:00:00+08:00')
$item = @{
  kind='job'; key='示例研究院/春招第1批/示例市/DEV-01'; title='示例研究院研发岗'
  source='official'; url='https://example.org/jobs/DEV-01'
  summary='新增报名入口'; deadline='2030-01-15T18:00:00+08:00'
}
$oldEncoding = $OutputEncoding
try {
  $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
  foreach ($task in 'state_owned_recruitment','high_match_job_scan') {
    $json = @{task=$task; status='ok'; items=@($item)} | ConvertTo-Json -Depth 5 -Compress
    $json | python -B -X utf8 $runner @opts ingest -
    if ($LASTEXITCODE -ne 0) { throw '示例入账失败' }
  }
} finally {
  $OutputEncoding = $oldEncoding
}
python -B -X utf8 $runner @opts list
python -B -X utf8 $runner @opts pending
python -B -X utf8 $runner @opts runs
python -B -X utf8 $runner @opts deliveries
```

空库首跑应有两次运行、一个对象、一条待处理提醒。对象的 `tasks` 同时列出两项任务。重复运行只增加运行记录。将截止日改为同月 20 日后再跑，原待处理项变成 `superseded`，新项标记截止变化。

## 已获授权的交付流程如何对账

需要本人决定是否申请的岗位，按[入口核验规则](../public-research.md#投递与报名入口核验)追查原文，再在真实本机扫描入账后用 `run_psm.py job_review --scan <本轮扫描文件>` 同步岗位审核页并加 `--check` 核对。岗位证据用 `url`，直达页或可执行的办理说明用 `review.entry` 和相应的 `review.entry_kind`。找不到就通过 `review.verify` 说明缺口。本地页面保留历史岗位编号和个人审核状态，通知时依然按现有证据及回执处理。离线回放的示例库和正式审核页分开。

采集时分开核对并记录单位、地点、岗位、可核岗位号、截止和招募状态。优先提供影响是否申报的条件，后续可展开职责、学历专业、届别和证书时限、考核及来源。跨任务用同一对象键，旧字段缺失时保留原摘要及出处，资格和受理以实证为准。详见[岗位采集与阅读顺序](../../skills/research-review-page/references/page-spec.md#岗位采集与阅读顺序)。

PSM 本机扫描可在单条岗位上增加 `{"details":{"job_code":"DEV-01","degree":"硕士及以上","availability":"本批已开放","evidence":"示例公告的岗位表及报名章节"}}`。正式截止继续用顶层 `deadline`。入口、匹配和关键待核继续用 `review`。同版证据补详情可直接同步页面，沿用其他字段及历史编号。字段清单见[桌面岗位审核页接口](../../docs/本地运行与配置.md#桌面岗位审核页)。

更新审核页时按[邮件投递与批次复核规格](../../skills/research-review-page/references/page-spec.md#邮件投递与批次复核)保留稳定编号和个人决定。人工审核批次仅把待处理事项放入页首复核入口。适用邮件投递的条目使用本机逐封确认与发送记录，业务扫描流程以页面更新为止。

| 可核实的情况 | 本地处理 |
|---|---|
| 同一变化已有明确云端记录、已发提醒或有效基线，且确实无须再报 | 仅对当前有效、未领取的 `pending` 记录 `suppress`。同时提供 `--basis cloud`、`local` 或 `baseline` 之一及 `--reference` 脱敏短编号。保留证据，禁止伪造送达 |
| 未知是否已通知、查重不可用或另一端正在处理 | 保持待处理并注明缺口。等待证据后再核对，不能凭空白查询断言未发 |
| 已单独授权交付，且新鲜度、归属和重复核对均通过 | 外部执行者逐项 `claim`，只处理成功领取项。交付前再次核对有效版本。跨任务重合时择一合并，简报保留逐项编号与出处 |
| 已核实真实送达 | 对已领取或结果不明项用 `ack` 与 `--receipt` 登记真实回执。同一份合并简报可关联多个提醒 |
| 已领取后遇到错误、审批或结果不明 | 标记 `uncertain`，不自动重发。重启后通过 `deliveries` 查未决项，拿到原回执再补记 |

核对依据应覆盖同一批次、岗位、变化、来源及时间。若已获准核对本人简报，只核指定范围内的发件方、收件方、日期、主题和匹配条目，不读取无关信件或附件。单一主题、平台通知和历史提及都不足以证明交付。CLI 只更新台账，不能验证第三方回执。两端记录的统计口径见[七天评估](mcp-evaluation.md)。
