# Personal Signal Monitor

[调研接入与迁移计划](docs/调研接入与迁移计划.md)汇总任务适配、验收和独立 Agent 的后续边界。参见[两层调度与任务生命周期](docs/调研接入与迁移计划.md#两层调度与任务生命周期)。公开版本包含批内规划器、示例绑定和合成测试，真实工作流另行保管。

六项周期业务已在本机接入试运行，各项通过后长期使用新版。参见[接入状态与回退](docs/周期任务接入与隔离联验.md)、[四川五轮离线示例](examples/sc_trial/README.md)、[L5 合成联验](docs/周期任务接入与隔离联验.md#l51-状态接口与-l5-盲测)及[六项只读导出](docs/六项公开状态只读导出.md)。克隆仓库不会注册定时任务，也不会启用后台巡检、模型调用或自动恢复。

PSM 是一套在本机运行的个人信息监测工具。它把多项任务的公开检索放在同一套调度规则下，保留来源、变化和提醒记录，供人判断下一步行动。

假设两项任务同时读到一条实习帖，随后作者将“提供住宿”改成“住宿自理”。PSM 允许它们共用一次读取，各自识别这次更正。旧的待发提醒随证据更新失效，审核页继续沿用第一次的岗位编号。**看到一条评论、需要提醒、已经送达、本人已投**是四件不同的事。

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

## 运行架构

```mermaid
flowchart LR
    H["宿主分别触发任务"] --> J["JS 工具桥"]
    J <--> R["检索调度与共享缓存"]
    J <-->|获准调用| P["网页与只读 MCP"]
    J --> V["核实与筛选"]
    V --> S["公开证据与提醒台账"]
    S --> W["本机审核页"]
    S --> D["外部执行方核对交付"]
    D -->|回执| S
```

- **请求调度**由 Python 和 SQLite 完成。七类任务共用入口，三类公告任务跳过社区检索。海航兑换常规查知乎，仅在公告有明确缺口时按需查小红书。小红书按实例串行，不同账号可并行只读。额度和等待时间可在[本机设置](docs/本地运行与配置.md#查看小红书两个实例)中调整。验证与访问限制触发有期限的冷却，只有明确退出登录需要本人重新登录。缓存、进度和暂停条件在进程退出后仍可保留。
- **业务判断**由调用方与本地规则共同完成。可定位的转述可以先标待核实，后续一手证据可提升可信度。来源失败保留缺口，公开进展不改变个人应聘状态。
- **外部集成**包括宿主工具、Windows 收件队列、既有审核页及通知渠道。定时启动、联网研究、实际发送与回执核对依赖宿主和单独授权。仓库本身不会注册自动化、发信或投递。

## 技术与验证

| 路径 | 内容 |
|---|---|
| [src/psm](src/psm/) | Python CLI、SQLite 台账、脱敏、收件适配、审核、知识整理和浏览器脚本 |
| [tools](tools/) | JavaScript 宿主桥、审计适配器和四类 Python 统计工具 |
| [config](config/) · [workflows](workflows/) | 示例配置、检索分工、工作流约定 |
| [examples](examples/) · [tests](tests/) | 离线回放、事务并发、故障、数据边界与集成测试 |

在 PowerShell 中运行回归。JavaScript 测试另需 Node.js。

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
node tests/test_research_bridge.js
python -B -X utf8 examples/sc_trial/test_trial.py
node examples/sc_trial/test_sc.cjs
```

代码版本为 `0.1.0`。运行数据、个人配置、聊天绑定、原始材料和授权信息均不随公开代码分发。请从示例文件配置自己的环境，保留 `runtime/` 在版本控制之外。
