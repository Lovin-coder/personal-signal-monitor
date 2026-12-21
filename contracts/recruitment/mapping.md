# 求职交接 1.0 映射与验收

只读当前环节。字段见 [JSON Schema](handoff.schema.json)，身份、存放与重放规则见 [README](README.md)。以下均为 Skill 内交接语义。**原有页面、脚本与工具仍使用原协议。** 从源中取值，禁止把交接对象直接作为调用参数、路径指令或发信许可。

## 审核页

| 输入 | 交接含义 |
|---|---|
| 普通岗 `job-data` | `source_scope=jobs`，`source_id=idx`（JOB＋首证据号），`key` 为业务键，`alert` 仅为提醒。org/batch/loc/role 对应单位、批次、地点、岗位。公告岗位号取 details.job_code |
| 寒假页 `winter-psm` | `source_scope=winter`，使用稳定 idx（PSMWIN＋首提醒号），最新 code 和历史 codes 作为别名。复核 key 中的单位、批次及地点，不能把 name 整串当单位。旧批次数字 01 与 JOB-01 在原页面和批次内关联，不能当 JOB1 |
| 公开 JD | 普通岗 url、寒假岗 source 或可定位出处 → source_ref。普通 extra.entry、寒假 entry 仅在已核渠道时作为 entry_ref。email → mail，verify → unknown。入口待核不伪装成可直投。保留原页的直达、说明、待核分级 |
| 岗位详情 | details.duties → responsibilities；degree、major、graduation、requirements 结合原文分开硬条件与偏好。**details.materials 是单位要收的东西**，放 submission_requirements，包含格式、附件名和大小。寒假岗按原文和 extra 补齐。未知不编造。原有薪酬、证据、来源等级等留原页 |
| 版本和日期 | fp 仅为 evidence_fp。普通页旧审核摘要只含 fp 和 extra，寒假 rev 也可能只是编号。不能用来跳过 details 变更。due、closed、revision=recruitment_closed 和最新公告共同判定，平台日期与正文冲突先核。只精确到日保留日期，滚动招满可为 open 且 deadline=null，未知为 unknown |
| 旧网页增量文本 | 按来源、编号、状态前后值逐行解释，缺行不变。“已清空备注”才清空备注。“材料　准备投递材料” → prepare，“材料　已取消准备” → cancel，“材料　材料已备齐” → marked_ready。保留原始缩进，只识别独立材料行，备注引述、公告内容和列表标签都不触发 |
| 可选镜像 | job-review/1 与 winter-review/1 中 reviews[].id/state/txt/materials。batch 为页面键，updated 为镜像时间。镜像省略默认行和空标记，不由缺项推断取消或重启；不能把镜像存在、上一次复制或上一批复核当成本次请求 |

本人说“处理最新审核意见”时，按[三页增量与处理回执](../../workflows/review-changes.md)领取本次版本。已同步且本轮新增的明确材料标记属于 user_handoff。单独删除字段、缺行或只改备注均不能触发准备。

**有效请求**　本人本轮明确点名要求准备（user_direct），或本人交接的明确准备标记（user_handoff）。寒假页缺少材料按钮时仍可直接点名。只见拟投、改备注、需修改、需核实、待复核均不新建请求。标备齐只是用户状态，不证明文件通过验收。直接请求可以没有页面，按本人提供的 JD 及来源记录 manual。没有浏览器状态就说明可核范围，以本人最新明确陈述和可验证证据为准，不能声称已同步。

**阻止旧请求**　最新取消、已备齐、暂缓、不投、不考虑、已结束、已投、跟进中、本人已投、微信已投、已发送、可信发送记录、停止收件或已截止均优先。已有未决发送结果先核对。出现同批矛盾、实质变动、岗位错位或无法证明旧请求仍适用时只整理缺口，不覆盖。缺证先按既有流程补 JD。尚不能确认开放时不发出正式 prepare_materials，可记录 review_update 并说明待核。明确指定的独立简历编辑、模拟练习与备考仍可按原范围完成。

## 选材与投递

- 表单、纯文案、确认免附件的已核结果在 output_refs 列出本人可定位的本机稿件位置或本轮答复条目，不带正文与联系方式。与其他附件组合时取 files，另列 output_refs。未生成附件不等于获准免附件。简历 source_path 统一为简历库相对路径（如 dist/demo.pdf），使用正斜杠，原工具接收前再解析为可信绝对路径。
- 按请求的 application_id、job_id、jd_version、review_revision 和 requested_outputs 准备相应内容。mail_text 只是撰写参考文本。instructions_ref 仅引用本轮具体要求的位置，不复制私人正文。按当前简历库规则复核。每项 jd_matches 写岗位要求、经历标识或核实的原稿位置、真实缺口。未满足项不得伪造证据。
- **结果**。ready_for_review 表示所需内容已经核验，等本人审核；needs_info 表示缺 JD、资料或文件；needs_recheck 表示版本或核验存在问题。后两者必须列 gaps。只要求代拟文字用 text_only，不代表免附件。表单不用附件时取 form_only，确认豁免时用 confirmed_no_files。缺附件不能冒充豁免。返回结果不自动勾选已投、已发送或用户的材料标记。
- **附件**。artifacts 逐件记录类型、库内正式路径 source_path、特殊投递路径 attachment_path（无则 null）、外发名、字节数与 SHA-256。简历路径相对于既有简历库，限定在 dist/；其他资料只用已获准的招聘附件目录内引用。按原工具解析到允许根，核对实际内容、文件类型、同文件关系和摘要，不能通过跳转、符号链接或外部输入扩大范围。禁止在 PSM 另存简历。摘要只能验证，不能恢复被覆盖的文件。
- **原生工具**。prepare.py check 用 variant 核验；plan 仍用原数组 to、variant、subject、body 和按需 filename、vision_role。对照 checks 的 variant/source/filename/sha256/size_bytes 与 messages 的 attachments。verify 仍对原清单与获准回读草稿逐项核对。draft_ref、draft_version 只指向真实的本机稿件，未建稿用 null。
- **原包不降级**。普通 JOB 的岗位邮件材料清单保留 key、fp、verified、source、收件人、抄送、正文、多附件和 digests，仍由原程序校验。冬季投递沿用原单 PDF、无抄送、稿号与原回执约束。交接消息中不抄录邮件文本、地址、令牌或临时授权字段。 不能为套用单简历 plan/verify 删掉抄送或其他附件。
- **投递事实**。本人确认的平台或手动投递 → self_reported/user；实际渠道成功回执 → confirmed/receipt，保留受控引用；结果不明 → uncertain/pending，submitted_at=null，暂停重试。明确取消或失败不新增成功记录。sentAt 若为已知北京时间，补 +08:00。传输接受不等于 HR 已阅。只有实投文件与材料版本对应关系有证据时才填 material_id 及可核的 resume_sha256；原始证据不全可独立为 null。不能因曾准备过附件就推断本人提交了它。 无上游请求的本人自投，先核岗位与申请引用，必要时用 review_update 留下关联依据，不伪造材料请求。

## 场次

- 以本人提供的通知或原已授权的收件流程为前提。按 submission_id、application_id、岗位号及单位、城市、批次、志愿核对。匹配成立用 matched；有多个候选用 ambiguous；无记录用 unmatched。后两者不绑定申请或投递，保留能确定的岗位号，其余为 null。未决项放在本机场次记录，仍按时提醒。
- 先读同一场次的更新与取消。通知日期只作证据，一信多场拆开，一场多信合并，内容重复不加版。改期和补充指引保留 session_id 并增加 revision，拒绝或取消后不得由旧通知重启。新轮次、独立考核各自建号。同一场覆盖多个志愿时只建一场，无法唯一关联则用 ambiguous，候选留本地。未知时间为 null，原时区和相对日期依据留场次记录，通知、会议与地点详情用本机引用。
- 按通知明确替代关系、适用范围、发布时间判定新旧，不按邮件到达或 recorded_at 排序。仅补地点时保留有效时间，旧通知重放不加版；不明更新单列待匹配，不能覆盖已有明确场次，补证后合并。
- 实投材料有证据才可用于针对性复盘。若当前 PDF 与已存实投摘要不同，核对已有授权的历史证据，找不到就标“实投版待核”，另列“备考参考版”。jd_matches 帮助提问，不能代替本人贡献证明。仅发给本人的备考交付单独查重。
- inbox.py 的 20 位小写十六进制键是收件处理队列键。scan、take、sending、sent、local、uncertain 等沿用原机制，不接收共享消息。Gmail 备考通知的 sent 和求职投递回执分开。

## 用虚构样例验收

[examples.json](examples.json) 中所有编号、链接、材料摘要与时间只用于结构演练，不能当作已核实的材料。按顺序读。

| 条目 | 预期 |
|---|---|
| 1 | 仅拟投，未请求材料 |
| 2、3 | 同一请求号、申请与两项版本一致，返回已核材料引用。重复第 2 项时核对后复用第 3 项 |
| 4 | 平台本人已投，未确认实际附件，不能默认使用第 3 项 |
| 5、6 | 同场从 6 日改到 7 日，保留首版。旧邀请重放不能改回 6 日 |
| 7 | 只收到通知，多候选状态仍可先准备共用资料 |
| 8、9、10 | 同尾号异来源，直接要求只填表，不造附件。取消后重放 8 或收到迟到的 9 均不得覆盖 |

额外反例：把第 2 项的材料标记改为取消，或 JD 改为 closed，结构应拒绝。移动第 3 项的身份或版本时即使各条结构通过，交接双方也须拒绝关联。替换同名 PDF 后应独立核验摘要。
