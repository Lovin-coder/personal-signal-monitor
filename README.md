# Personal Signal Monitor

**基于 Codex 与 MCP 的多源信息监测工作流**　·　Python 3.10+ / SQLite / JavaScript

招聘简章改了截止日期，原来的实习帖补充了食宿条件，几项监测任务又查到了同一个岗位。PSM 把每次判断关联到当时的原文，识别值得提醒的变化，保留同一个审核编号，让人能看清**哪里变了、依据在哪、下一步要核实什么**。

[离线演示](#一分钟离线回放) · [七类检索来源](#七类检索来源) · [运行架构](#运行架构) · [轻量 AIOps](#轻量-aiops-如何发现漏跑) · [验证记录](#验证记录) · [技术文档](#从这里开始)

**本阶段交付**　六项周期调研共用请求调度、证据存储与上下文回查。七类来源中，36 个任务与来源组合按需开放，6 个按业务规则禁用。新能力已完成离线验收。六项任务各自累计正常运行证据，达到条件后继续长期使用新版。

## 一条实习线索的两次变化

下面的情形可以用仓库里的[回放程序](examples/replay.py)复现。两项任务关注同一条公开回复，实习条件发生了更正。

| 发生了什么 | PSM 如何处理 | 审核人看到什么 |
| --- | --- | --- |
| 两个任务同时读取“提供住宿” | 一个任务取得读取许可，另一个等待后命中缓存。各自保留观察进度 | 一条待处理提醒 |
| 同一条证据再次入账 | 按业务对象和变更版本去重 | 不重复打扰 |
| 原回复改为“仅提供餐补，住宿自理” | 旧提醒失效，新提醒引用更正后的证据 | 沿用原审核编号，能继续跟进 |
| 来源要求验证，只能读到旧缓存 | 标记材料已过期，不推进评论游标 | 不把旧内容当作最新确认 |

## 七类检索来源

公告任务包括四川人才引进、央国企及银行校招、高匹配岗位扫描。另三项是银行递补及实习进度、寒假实习、脱敏公开备考。每次只调用能补足当前证据缺口的工具。

| 来源 | 三项公告任务 | 另三项任务 | 能核实到哪一步 |
| --- | --- | --- | --- |
| 百度千帆 | 按需 | 按需 | 搜索候选、抓取单页正文，按回执定位原文 |
| Tavily | 按需 | 按需 | 基础搜索、单个网址提取，受共享额度约束 |
| Web | 按需 | 按需 | 搜索、打开、页内查找、沿已核链接点击、公开 PDF 单页截图及本地回查 |
| Firecrawl | 按需 | 按需 | 搜索、单页抓取、公开网址的文档解析，标明实际覆盖页数 |
| 百炼 | 按需 | 按需 | 分开保存标题、摘要、实际返回文本和可核日期，支持分页与逐字引用 |
| 知乎 | 禁用 | 按需 | 站内与全网搜索分别核对免费额度，保留日期语义和安全错误码 |
| 小红书 | 禁用 | 按需 | 笔记正文与修订、评论与嵌套回复、同次搜索关联的作者公开笔记 |

例如附件里才列出学历要求时，先读公告、沿已核链接定位附件，再打开相关页面。搜索摘要只能支持线索判断，截图只证明该页画面。文件缺页、来源受限或日期不明时保留待核项。完整流程见[取证接口与证据边界](docs/周期任务接入与隔离联验.md#七类来源的调用与证据边界)。

表中统计的是已接入的主要只读能力。每项仍需独立的宿主工具、额度和访问许可。没有为验证矩阵逐项重发真实请求，也没有开放本地文件上传、社区互动或自动投递。

## 运行架构

```mermaid
flowchart TB
    Host["宿主触发 · 单次 / 周期 / 批量"] --> Bridge["JS 工具桥 · 任务 / 轮次 / 对象"]
    Bridge <--> Gate["请求调度 · 权限 / 预算 / 租约 / 去重"]
    Bridge <-->|获准后读取| Source["公开网页、附件与只读 MCP"]
    Bridge -->|支持完整取证的路径| Store[("Evidence Store · 原文版本与回执")]
    Store --> View["Context Manager · 候选、摘录与原文回查"]
    View --> Decision["宿主判断 · 核实、补查或保留缺口"]
    Bridge -->|兼容路径| Decision
    Decision --> Ledger[("业务台账 · 变化与提醒")]
    Ledger --> Review["本机审核页 · 人工决定"]
    Ledger --> Delivery["按授权交付并核对回执"]
    Delivery --> Ledger
    Host -.-> Status["脱敏状态导出"]
    Gate -.-> Status
    Ledger -.-> Status
    Status -.-> Observer["独立只读巡检 · 状态与核查建议"]
```

| 工程问题 | 设计与代码 |
| --- | --- |
| 多个任务如何共用有限的检索资源？ | [请求调度器](src/psm/retrieval.py)用 SQLite 短事务登记许可和租约，事务外读取上游，再按请求结算。账号故障、共享限制和任务权限分别判断。 |
| 如何让模型少读，又能核对原文？ | [证据库](src/psm/evidence_store.py)在展示截短前保存允许保留的规范化正文及版本。[上下文管理器](src/psm/context_manager.py)先给候选，再按回执和范围回查。本地回读不会补发网络请求。 |
| 一批检索结果里只有部分可用，怎么办？ | [逐条筛选](docs/周期任务接入与隔离联验.md#r1-候选逐条拒收与服务故障隔离)保留合规候选及原位置，披露覆盖缺口。全部被过滤时不能推断没有线索。 |
| 任务中断后如何避免重复入账？ | [写入保护](src/psm/scan_guard.py)先核对任务、计划窗口和许可。五项定时扫描按任务与窗口提交唯一回执，业务记录和回执一起提交或回滚。重新进入时先核对已提交的编号，外部送达另行核实。 |

四川以五个合格周期为观察期，其他任务按各自的证据条件验收。同轮恢复不重复计数，缺失证据在后续正常业务中补核，只有关键异常才回退。[接入范围与试验条件](docs/周期任务接入与隔离联验.md)

## 轻量 AIOps 如何发现漏跑

同样是“今天没有提醒”，可能是完整扫描后没有新结果，也可能是计划未触发，或者通知状态尚不确定。只看收件箱无法区分这些情况。

| 观察到的事实 | 巡检判断 |
| --- | --- |
| 已触发，覆盖完整，入账成功，新增为零且无需通知 | 正常空轮，保持静默 |
| 已过宽限，宿主在线且完整记录证明没有触发 | 提示核查漏跑 |
| 只有零条检索记录，缺少宿主在线证据 | 证据不足，保留未知 |
| 原操作回执不明，或页面落后于台账 | 标出未决操作或展示缺口，不重发 |
| 旧请求已核实隔离，新请求又出现未决 | 保留历史隔离数，同时报告当前阻塞，不重放旧请求 |

**本仓库交付** [只读采集器](src/psm/ops_readonly.py)、[原接口](tools/ops_export.py)、[区分阻塞与隔离的 v2 接口](tools/ops_export_v2.py)、[合成状态契约](src/psm/ops_snapshot.py)与[联验回归](tests/test_ops_snapshot.py)。它们只导出最少的状态、计数与时间，不把聊天、邮件、审核意见或网页正文交给诊断模型。

**独立运行的观察器** 在本机按计划读取摘要，先用 Python 判断并去重，疑难情况才按需请求模型解释。观察器不执行恢复。实际系统计划、模型配置和巡检服务不在本仓库中。参见[诊断边界与六项导出协议](docs/六项公开状态只读导出.md)。

## 一分钟离线回放

在仓库根目录运行。需要 Python 3.10 或更高版本，无须安装第三方包、配置账号或接入网络。

```shell
python -B -X utf8 run_psm.py --version
python -B -X utf8 examples/replay.py
```

[回放程序](examples/replay.py) 使用真实调度与台账代码、虚构响应和临时 SQLite 库，结束时清理临时目录。预期看到四步结果。

```text
1. A running → success | B busy → cache | 两项任务分别读到评论
2. 重放同一证据 → 仅一条待处理提醒
3. 两边均发现修订 → 原提醒 superseded，新提醒 pending，审核编号仍为 PSMWIN1
4. 模拟验证暂停 → 另一任务仅读到 stale，不推进游标，不发通知
```

再运行两个离线检查，分别验证跨轮证据和只读巡检接口。

```shell
python -B -X utf8 examples/research_modes.py
python -B -X utf8 -m unittest discover -s tests -p "test_ops_snapshot.py"
```

## 验证记录

2026-12-29 在公开版干净副本完成离线回归。主测试集通过 **389 项 Python 测试**，四川离线示例另有 **24 项**。下方列出 **13 个 JavaScript 脚本**（含四川桥接），本机另通过 1 个依赖 Windows 专用环境的模拟凭据存储测试。真实任务的周期验收单独统计。

| 可复核的结果 | 能说明什么 |
| --- | --- |
| [单次写入](tests/test_periodic_guard.py) · [接续规则](docs/周期任务接入与隔离联验.md#四项周期任务的单次写入) | 四项周期任务提前入账、并发提交、错用文件和写后中断时如何处理 |
| [检索桥逐条筛选](tests/test_candidate_isolation.js) · [故障隔离](tests/test_receipt_isolation.py) · [只读导出](tests/test_ops_v2.py) | 区分正常空结果、部分拒收、全部拒收、当前阻塞与历史隔离 |
| [四川五周期样例](examples/sc_trial/README.md) | 部分覆盖不凑数，同一周期重启不重复入账，通过后继续新版，关键错误可回退 |
| [搜索与回查](tests/test_full_search.js) · [补充取证](tests/test_bound_actions.js) | 模拟百炼与知乎长结果、跨轮拒绝、禁用来源过滤、网页父子回执、页图完整性及作者归属 |
| [L5 合成联验](docs/周期任务接入与隔离联验.md#l51-状态接口与-l5-盲测) · 28 个样本、17 类状态 | 独立诊断与预先保留的期望逐条一致，重复输出和执行请求均为 0。可在本仓库复核首轮答卷 |
| [本机试运行](docs/调研接入与迁移计划.md#l37-四川五周期试运行) | 已验证真实公开来源取证与同响应回查。线上漏报率、长期稳定性和费用收益尚需自然周期数据 |

**运行边界**　PSM 提供工作流、检索调度与证据处理。在线推理和定时触发由宿主提供，邮件和投递受独立授权约束。公开进度不会自动变成个人录取状态。克隆本仓库不会注册计划、连接账号或发送消息。独立服务版 Personal Signal Agent 的服务端和 Web 工作台不在这里发布。

## 从这里开始

| 想了解什么 | 入口 |
|---|---|
| 如何自己读懂一条请求，定位错误并做实验 | [PSM 源码学习笔记](docs/PSM源码学习笔记.md) · N01–N09 图解、真实台账回放、工具追踪与 KV Cache 教学实验。下方命令可生成含「源码笔记」的离线研习页 |
| 如何从真实故障练习系统设计、比较产品形态 | [工程研习与产品设计](docs/工程研习与产品设计.md) · 在仓库根目录执行 `python -B -X utf8 tools/build_engineering_lab.py`，用 markdown-it-py 4 生成本机 `docs/PSM工程研习.html`。仅用标准库可独立运行 [13 步实验](examples/decision_lab.py) |
| 多个定时任务为什么共享检索，当前有哪些限制 | **[调度改造与演进](docs/调度改造与演进.md)** · 设计取舍、效果评估、恢复方案与验收顺序 |
| 一次检索何时放行、命中缓存或暂停 | **[统一检索调度](docs/统一检索调度.md)** · 时序图、事务、租约、评论游标、退避与归因 |
| 小红书的定时任务和临时调研如何分工 | [双实例调用](workflows/retrieval.md#小红书双实例) · [选路、接替与测试](docs/统一检索调度.md#小红书双实例路由) |
| 一条帖子何时足够提醒，什么情况下值得继续查评论 | [证据门槛与渐进式检索](docs/证据门槛与渐进式检索.md) · 决策依据与成本验收 |
| 如何发现原帖二编并在中断后补办 | [重点笔记复查](workflows/note-watch.md) · [版本与恢复机制](docs/笔记版本与分级复查.md) |
| 哪些任务使用社区来源，故障如何通知和恢复 | [任务分工](workflows/public-research.md) · [故障与恢复](workflows/outages.md) · [故障台账](src/psm/outages.py) |
| 怎样查到正式投递或报名入口，如何为新任务写要求 | [投递与报名入口核验](workflows/public-research.md#投递与报名入口核验) · 原文追查、渠道分级、待核线索与提示词模板 |
| 代码在哪、各个数据库怎样协作 | [系统架构与数据流](docs/系统架构.md) · 模块地图、业务身份、提醒状态图与排障 |
| 怎样在自己的工作区运行 | [本地运行与配置](docs/本地运行与配置.md) · 目录、示例配置、验证和运行限制 |
| 如何在桌面审核新增岗位和跟进投递 | [岗位审核页](docs/本地运行与配置.md#桌面岗位审核页) · 跨任务归并、报名入口、个人标记和增量交接 |
| 怎样把调研或资料收集整理为本地网页 | [research-review-page Skill](skills/research-review-page/SKILL.md) · 内容组织、来源核对、页面制作和增量验收 |
| 岗位审核、材料和备考如何交接 | [求职交接 1.0](contracts/recruitment/README.md) · 五种记录、原页面字段映射及虚构样例 |
| 怎样组织一轮任务 | [脱敏工作流](workflows/examples/README.md) · 双端核对、实习成本、知识候选与运行评估 |

## 技术与验证

| 路径 | 内容 |
|---|---|
| [src/psm](src/psm/) | Python CLI、SQLite 台账、脱敏、收件适配、审核、知识整理和浏览器脚本 |
| [tools](tools/) | JavaScript 宿主桥、审计适配器和四类 Python 统计工具 |
| [config](config/) · [workflows](workflows/) | 示例配置、检索分工、工作流约定 |
| [examples](examples/) · [tests](tests/) | 离线回放、事务并发、故障、数据边界与集成测试 |

上面的快速演示只需 Python 标准库。完整回归还需要 Node.js 和 Pillow，后者用于 PDF 页图的解码、尺寸检查和元数据清理。可在独立环境用 `python -m pip install ".[pdf]"` 安装可选依赖。以下为 PowerShell 命令。

```powershell
$env:PYTHONPATH = 'src'
python -B -X utf8 -m unittest discover -s tests
node tests/test_retrieve_bridge.js
node tests/test_xhs_session.js
node tests/test_search_fields.js
node tests/test_audit_bridge.js
node tests/test_winter_ui.js
node tests/test_review_transfer.js
node tests/test_note_bridge.js
node tests/test_periodic_bridge.js
node tests/test_candidate_isolation.js
node tests/test_research_bridge.js
node tests/test_full_search.js
node tests/test_bound_actions.js
python -B -X utf8 examples/ops_joint.py
python -B -X utf8 examples/sc_trial/test_trial.py
node examples/sc_trial/test_sc.cjs
```

代码版本为 `0.1.0`。运行数据、个人配置、聊天绑定、原始材料和授权信息均不随公开代码分发。请从示例文件配置自己的环境，保留 `runtime/` 在版本控制之外。
