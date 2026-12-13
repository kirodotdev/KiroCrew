# Kiro BYO 0.12.0 · Cardinal Layered ACP / 工程不可变规则

## 0.12.0 · 三模式、十一形态（开发候选）

Gaia 1.0.0 是与 Tiga / Dyna 平级的可选 JSON-only 策略包；不再是研究、自我进化或治理插件（RSI 私有执行已移除）。三个插件版本统一为 1.0.0。十一形态 = Tiga 四形态（`sky/multi/power/glitter`）+ Dyna 三形态（`miracle/flash/strong`）+ Gaia 四形态（`V1/V2/SV/SSV`）。Core 五类十四模块保持，Tiga/Dyna 策略内容不变（仅版本号统一）。Gaia 的目标是整体系统能力互补、协调、交接和验收；V1→V2→SV→SSV 扩大协作策略和验证深度，不增加权限、也不保证每项任务的性能单调提升。

下表为 Gaia 四形态：

| Gaia 形态 | 工程特色 | 质量/速度/经济 | Agent/并行上限 |
|---|---|---|---|
| V1 | 现实与务实：可用能力、最小可靠闭环 | 0.44/0.26/0.30 | 2/1 |
| V2 | 互补与协调：能力匹配、信息交接 | 0.50/0.20/0.30 | 4/2 |
| SV | 统筹与实现：依赖、状态、验收 | 0.63/0.15/0.22 | 5/3 |
| SSV | 融合与共创：多方证据、合成、交付验证 | 0.76/0.09/0.15 | 6/4 |

十一形态具备独立的选模补充评分、AI 决策边界、推理与协作策略；原生能力优先且按需使用 Tool/Format/Crew。所有工具仍按 Crew 白名单、审批、沙箱和绑定检查执行。宿主已有编排时，不启动影子 Worker/Reviewer。轻任务不强制协作。用户指定专业工具、模型硬锁保持不变。

本版关键行为（与源码一致）：

- **显示名 = 调用 ID**：模型选择器显示名原样等于实际调用的模型 ID；同名 / 同原始模型 ID / 宿主大小写·点号·短横线归一化冲突时，用独立资源键区分，极端冲突使用稳定派生 ID，上游 wire model ID、供应商分组、配色、能力和计费独立不变。
- **后台形态对所有来源放开**：`provider_products.py` 的 `COMMERCIAL_SCOPE_ENFORCED = False` 时，非交互计划端点不再被拦截（旧版只允许对话 / 协作来源）；设为 `True` 可恢复旧限制。认证、端点校验、配额准入与传输保护仍在各自层执行。
- **每轮 token 硬上限默认 800 万**：`runtime/turn_token_budget.py` 的 `DEFAULT_HARD_LIMIT = 8_000_000`，作为跑飞兜底，可用 `turn_token_hard_limit` 偏好覆盖。

旧 Gaia 的 RSI 私有执行器、研究 API、专用工具、动态策略覆盖、观测写入、研究界面与运行脚本已从本构建移除。历史记录中兼容字段保留为空或原有历史值，旧数据不会自动删除。请在升级前通过 Crew 日程界面停用曾配置的旧研究任务（若有）；安装 Core 0.12.0 后在模式页导入新 Gaia.zip。旧私有 Gaia ZIP 不兼容，新包只含 manifest.json 和 policy.json。此前研究数据及旧源码仅留在用户原有备份，不参与本次路由。完整真实 API、Windows、全部宿主原生后台及实际质量收益仍待验收。

> 术语说明：本文件下方的 24 条不可变规则及各历史阶段段落为**原样保留的工程记录**，其中"七形态"、"Tiga/Dyna 0.5.0"、"Gaia × RSI"等是当时的原始措辞。当前体系以上文 0.12.0 条目为准：**十一形态**、插件版本**统一 1.0.0**、Gaia 为 **JSON-only 策略包（非 RSI）**。安全约束不变。


本文保留历史工程约束；现行逻辑结构与开发状态见本文上方 0.12.0 条目、[Cardinal 分类](CARDINAL_CLASSIFICATION_110.md) 和 [研发契约](ENGINEERING_CONTRACTS.md)。

最低宿主：Crew 0.15.0-rc.6，未来版本经当前 34 个源码契约检查；无精确版本白名单。Crew 拥有会话、身份、权限、记忆、调度及跨会话编排。BYO 作为 ACP Harness 运行，不新增 Gateway 或独立 Cardinal 服务。

```text
Crew Gateway / MembershipHarness
   | ACP (JSON-RPC, stdin/stdout)
   v
acp/acp_adapter.py -> acp/acp_server.py
   |                    |
   |                    +-> session/ (state, durable run)
   v
runtime/turn_runner.py <-> cardinal/system.py
   |                            | -> models/ + policy packs
   |                            | -> decision, context, budget
   +-> providers/ -> API        |
   +-> tooling/ -> Crew gate <--+
   +-> diagnostics/ -> governed evidence / governance/
```

140 个原平铺模块迁入 acp、host、cardinal、runtime、session、models、diagnostics、governance；公共配置、策略和可选工具接口仍保留现有共享路径。`cardinal_modules/`、`providers/`、`tooling/` 继续是独立维护的现有包。当前为真实包迁移，不是严格无环依赖重写；仍有共享边界和 TurnRunnerMixin 的后续分解空间。宿主资源目录统一为 `integration/kiro_crew/current`。保留既有数据、插件契约、权限、升级回滚与宿主标记识别。旧历史说明不构成旧版本支持承诺。

## Account Module（0.11.1 候选）

`src/kiro_byo/accounts/` 是 Core 内的独立功能包，不新增第九架构层、外部插件或进程。`service.py` 提供账户公共服务和受限 HTTP；`resolver.py` 负责推理凭据适用的只读查询；`queries.py` 维护端点与额度投影；`reports.py` 仅负责 MiMo 同 Key 官方报告；`usage.py` 投影近期诊断数据。旧 `models/account_status.py`、`models/account_usage.py`、`providers/account_status.py`、`providers/account_queries.py` 仅为兼容导入别名。管理 UI 使用 `ui/account_view.mjs`。账户服务仅在管理请求中按需加载，不参加 Crew 启动、推理或七形态路由。直接查询、字段范围及候选限制见 [ACCOUNT_MODULE_110.md](ACCOUNT_MODULE_110.md)。

## 宿主权限：四种审批模式 + 独立 Conductor

- **常规 `normal`**：Crew 决定哪些操作可免审批，其余调用在宿主请求确认。
- **读取 `trust_reads`**：Crew 的只读豁免范围由真实宿主裁决，BYO 不自行将 shell/文件操作判为可信只读。
- **信任 `trust`**：Crew 按当前会话授权、企业策略与沙盒边界处理，不导入为 BYO 长期授权。
- **YOLO `yolo`**：仍受 Crew 安全禁止项、权限上限及授权有效期约束；BYO 不绕过宿主 Gate。
- **Conductor mode**：独立的 Crew 原生编排所有权状态，**不是第五种批准等级**。Crew-owned 会话不可创建 BYO 影子 Worker、Team Board 或并行审批系统。

BYO 的 ACP Session 默认 `host_tool_approval_required=True`，每次允许执行的 Native/MCP 调用都交由 Crew 的 ACP Permission Gate 处理。旧 Saved Agent 的 `allowedTools` 只能限制可见性，不能代替真实宿主批准；本地严格拒绝（沙盒、敏感路径、策略）仍优先执行。切换 Crew 模式时不在 BYO 持久化或推断模式授权，实时裁决归 Crew。

## 工程不可变规则（AGENTS.md 原24条，逐条原样迁移）

以下是原 `AGENTS.md` 的完整规则正文；其作为当前源码开发强约束，任何文档整理不得使其失效。

1. Core 负责 ACP、Provider、Session、安全路由、插件生命周期与 UI 状态。
2. Tiga/Dyna 各自拥有策略数据；Core 不内置七形态策略、不因策略意图绕过权限审批。
3. Gaia 是全局、可卸载的私有证据研究模块；只读语义查询不构成强模型质量证明或生产授权。
4. 宿主 KiroCrew 拥有审批/身份/Tool 和 Bot/Worker 管理。经用户明确批准的 0.5.0 风格宿主集成仅能在完整源码契约预检、受控备份及事务回滚保护下执行；禁止以补丁绕过宿主权限。
5. 不删除用户配置、会话、旧审计和 RSI 历史账本；升级/卸载安全优先。
6. 所有 Windows 实机未验证能力必须标注未验证；发布必须保留 `release_approved=false`。
7. ACP 终态只有 Durable Run 受控封存成功后才能响应成功或已取消；无法封存时必须报错并阻止盲目重试。Turn `success` 不是用户任务独立验收通过。
8. 恢复/取消/Steering 的 Session 变更必须在确认持久化后才能声明已恢复、消费控制消息或启动下一轮模型/工具调用；Session 保存失败时用现有 Run 标记 `manual_verification_required` 并阻止自动重试。此规则来自 RC5 恢复回执故障注入。
9. 专项模型观测只能写固定的任务/结果枚举，使用与能力抽屉共享的 `TASK_TOOL_PAIRS`；一次 hybrid 检索可以记录两个任务但不得重新执行已获 Crew 授权的工具。`scores_reported` 和文本/素材输出都不是质量验收。媒体写入/视频账本提交失败，只可清理本次新建的输出文件，不可自动重发付费任务或删除用户历史素材。
10. 专项模型执行资格必须与模型级有效 Transport 一致；原生 Chat codec 不自动授予 OpenAI 风格检索 wire。专项输出的数量与有界数值必须独立校验，遥测 task/state 只能匹配共享契约；非法/缺失结果不得冒充执行成功或触发付费重试。来自 RC5 Fix7 失败复现。
11. 子 Agent Runner 只能产出终态；已结束任务须显式 resume 才能再次执行，不能接受跨 Registry 或复制伪造的 AgentTask。必需 Lead/Worker/Reviewer 未完成时，Agent Team 不得因 ACP `success` 被标记完成；Graph join 仅是执行完整性，不是任务质量证明。固定枚举经 TurnTelemetry/GaiaLedger 传递；已知失败/损坏的汇合结果不能作为 Gaia 人工通过或真实配对成功证据。来自 RC5 Fix8 故障注入。
12. 已获 Crew 授权的图片/语音/视频文件保存不能仅凭请求内存字节的 SHA-256 宣称文件完好；共享 workspace sink 必须重新读取已落盘的受限文件并核对字节摘要，失败时只清理本次 O_EXCL 创建的文件。视频账本的旧文件路径只能指向当前工作区 `byo-media/video-<uuid>.mp4`，有 SHA 则复验，无 SHA 则显式标记 `legacy_size_only`；不得重新发起计费请求。检索观测只在原始文档、返回索引及期望数量一致时标记 `scores_reported`，不复制敏感文本到 Telemetry。Fix9 故障注入确认。
13. 专项媒体输出的观测成功必须有现有授权 sink 返回的 `sha256_verified` 完整性回执；只有路径、字节数或 legacy 视频大小的结果仍是 `unconfirmed`。这只是已执行产物的本地字节完整性，不是任务质量。Agent Team 看板的显式依赖只能引用已有节点，前置未完成时不得标记后置 `done` 或宣布必需执行图汇合成功；状态更新要先验证再原子修改，并限制条目、文字和消息大小。来自 RC5 Fix10 故障注入。
14. Crew Conductor/Bot/Worker 拥有跨会话任务、原生 Board、Pause/Resume、配额与审批；BYO 不得在有正向宿主所有权证据时再创建内部 Worker/Reviewer 或第二份 Team Board。此限制必须在执行计划和实际 Spawn/Resume 入口同时强制执行，不靠 prompt 叮嘱；用户自定义 Conductor Agent 需在宿主契约验收时证明角色传递。来自 RC5 Fix11 与 rc.7 Conductor 发行说明对照。
15. Crew 编排所有权不仅限制自动/手动 Spawn 与 Resume，也限制通过 `agent/send`、`team/send`、`team/board` add/update 和 `team/recycle` 修改 BYO 影子团队。Crew-owned 会话应使用宿主原生控制；允许只读历史诊断及安全取消已有 BYO 内部任务。普通 BYO Team 的团队消息若无法投递到成员收件箱，必须回撤本次消息，避免虚假的已发送记录。非法 Crew 工具目录响应不得导致 ACP 崩溃。来自 Fix12 故障注入。
16. 视频任务的 SHA-256 仅证明所读文件字节一致，不自动证明它属于当前付费任务。新下载必须在 `byo-media` 内以受限 `video-<local_job_id>-<uuid>.mp4` 名称 O_EXCL 保存，并在重读旧账本时比对本地任务 ID；旧随机文件名可只读，但必须标为 `legacy_unbound`，不得将其算成有任务绑定的专项成功观测。禁止为修复账本自动重发付费请求。来自 Fix13 双任务交叉归属故障注入。
17. 在一个 ACP Session 内，Crew Conductor/Bot/Worker/原生 Spawn 的正向编排所有权一经观察，后续临时 MCP 工具目录空缺不得重新开启 BYO 影子 Team；执行计划降级与 Board 创建必须使用同一所有权快照。此标记仅是进程内单向否决，不授予审批、工具调用或跨重启的身份认证。来自 Fix13 所有权抖动故障注入。
18. `video_task` 的固定观测状态不能只凭远端 `status` 或素材摘要认领完成；必须绑定原生工具本轮参数中的 `job_id` 与结果的 `local_id`，人工 `reconcile` 同时比对 `remote_id`。不在 native schema 中的 `poll/list` 不能当作已执行动作。原 Team 初始化应与后续 Board 变更遵守同一预算、成员约束；一个 `plan_id` 不得重复注册影子 Team。两项均来自 RC5 Fix14 故障注入；不能因此自动重发收费请求或越过 Crew 调度。
19. Gaia SV 配对统计属于探索研究；仅本地 Run、策略摘要和人工 verdict 不足以证明任务同一、独立评审或工具生效。不得将其直接用于 SSV 强路由角色晋级；须有由宿主可信绑定的 Run→任务/评审证据。源自 Fix15 故障注入。
20. 内部 Agent Team 的容量只可回收已终结的 Team，不可悄悄淘汰活动执行计划及其 Board；容量全部由活动团队占用时必须拒绝新计划，不得以丢失运行状态来控制内存。专项检索的 `scores_reported` 必须有原始文档和完整索引/内容对应；新视频的已保存观测必须返回有效 SHA-256，不再只信 `sha256_verified` 文本标签。来自 Fix16 三组修复前失败的故障注入。
21. 已获 Crew 审批的同一轮专项模型请求不能靠合成 tool-call ID 反复提交相同、可能计费的请求。原生执行前用共享的有界内存意图指纹拒绝同轮重复，Crew 子 Agent 共用预算；视频状态/取消/下载不是新视频提交。模型不能借更换 UI description 绕过此门槛。专项 HTTP 共同响应必须拒绝歧义 JSON；整轮结果收据只用固定元数据枚举，`outputs_reported` 不得更名或当作任务质量通过、账单证明或 Gaia 晋级资格。来自本轮共享执行与反例测试。
22. KiroCrew 宿主补丁不能用 RC/正式版精确版本白名单代替 17 处语义源文件/权限预检；只读验收也必须遵守同一规则。未知源码变体必须在写入前拒绝。BYO UI 加速不得让 Gateway 启动预热 Provider/凭据/ACP；短时状态快照不能授予权限且所有写操作必须使其失效。来自 0.6.0 正式版候选与重复开页延迟审计。
23. 七形态的 ACP 对话设置不创建全局 Thinking/Effort；每次具体模型调用先遵守该模型保存的用户开关与固定档位，再只对 Auto 部分执行形态策略。Effort 是否依赖 Thinking 由当前 JSON 能力契约声明并受实际 Transport 编码限制；无可执行映射不得伪造开关或强制关闭模型。Durable Run 已确认封存后的遥测/事件/图状态可选投影故障不得反向将 ACP 完成改为通用 ValueError，但不能压制封存前关键存储失败；真实 Windows -32603 根因须由宿主日志确认。来自 0.6.0 模型作用域与 ACP 后处理故障注入。
24. 模型能力抽屉只承载现行 JSON 资料字段、编辑、差异与审核；执行资格、协议细节、专项委派、运行证据、来源审计及 Probe 历史不能在打开抽屉时触发诊断请求。普通 TurnTelemetry/RuntimeTrace 保持数量上限并受单文件与单条字节上限保护；超大/无效诊断使用显式截断标记，不伪造执行完成。Durable Run、用户配置、Gaia 评价/审批及审计禁止使用普通环形日志淘汰规则。来自 0.6.0 分级保留与抽屉精简回归。

## 当前验证与发布边界

本地 pytest、Node、插件隔离与语言检查由 `Core/scripts/verify_all.py` 汇总；原始输出和未验证项见交付回执。Windows KiroCrew 实机、真实 Provider API、人工审批/YOLO/Conductor 行为未完成实机 E2E 时始终保留 `release_approved=false`。历史 RC 文档是追溯记录，不能当作当前安装指令；安装与回滚以 [INSTALLATION.md](INSTALLATION.md) 为准。

## 0.6.5 维护性整理（无宿主接口变更）

- `ui/index.mjs` 保留 React 页面、状态与注入入口；静态样式在 `ui/styles.mjs` 中统一维护。样式仍随 Core 一起发布，不依赖 CDN 或额外网络请求；不改变暗色模式与 Crew 字体继承规则。
- `backend/routes.py` 继续拥有所有 AppRoute、`guarded` 权限与缓存失效行为。Gaia/RSI 处理逻辑移至仅在 RSI 请求时加载的 `backend/rsi_endpoints.py`，不因打开系统总览而执行研究逻辑。
- Tiga/Dyna/Gaia ZIP 的大小上限由公共 `backend/plugin_upload.py` 实现流式校验。不同插件各自的验证、持久化与权限机制保持不变。
- Core 0.6.5 不锁定 KiroCrew 的固定版本；在未完成 Windows E2E 前不得将当前构建声明为正式通过。三个插件文件名与内容不因 Core 维护版本变化而更改。
- 维护的目标是降低单模块修改范围与冷启动潜在依赖负担；**并未声称只靠代码拆分就改善了 Windows WebView 的绝对加载耗时**。需要后续真实点击到绘制的测量才能证明交互性能收益。

## 0.7.3 Crew 0.11 Dashboard 资源边界（仅维护性拆分）

- 原位于 `crew11_model_labels.py::_script` 的旧 Crew 0.11 Dashboard 脚本正文现存储在 `src/kiro_byo/assets/crew11_model_labels.js`，继续通过 Core App 原有资源打包、安装和受控备份路径交付；不增加网络依赖或另一套 Dashboard 补丁。
- Python 负责从当前待安装的 App 路径读取脚本资源并替换标签、提供商分组和延迟指标占位符；`timing_asset` 显式传入时必须从同目录读取，禁止回退到可能过期的 Gateway site-packages。缺文件时明确拒绝继续集成。
- 0.7.3 原版和本修订的 `_script` / `block` 渲染结果通过固定输入 SHA-256 对照。拆分后 Python 文件行数下降不等于总程序逻辑删除；Windows、Crew 0.13.1 和真实浏览器仍需独立验证，发布标志保持 `release_approved=false`。


## 0.7.3 Crew 旧 Dashboard Guard 的脚本资源边界（结构性整理）

- `crew_dashboard_patch.py::_label_script` 原内嵌旧 Guard JavaScript 现存于 `src/kiro_byo/assets/crew_dashboard_model_labels.js`，作为同一个 Core App 的本地资源交付。生成的 `<script>` 结构、Type 线标识、Escaping、`guard_block`/`_inject_guard` 的幂等行为保留。
- 这条 Guard 目前不是 `integration_manager._dashboard_discovery` 选择的主动注入实现：现行安装仍走 `crew11_model_labels.discover_dashboard_patches`。保留旧公开调用和异常拒绝边界，不把“缺少仓内调用者”当成允许删除的证据。
- 迁出 JavaScript 不等于净删除功能代码。资源缺失明确拒绝；当前版本与原包生成结果通过冻结 SHA-256 逐字节对照，真实 Crew 0.13.1/Windows 浏览器仍须验收。

## 0.6.9 工具执行

- `edit` 支持统一补丁或精确文本替换，也支持一次准备 2–12 个现有 UTF-8 文件。多文件仅限已有会话范围，每个目标单独请求 Crew 裁决，并在全部获批后校验内容再写入。单文件替换为原子操作。批量写入中途失败时，尝试恢复仍与本次写入匹配的文件。整批不提供跨文件系统事务或进程崩溃后自动恢复。
- 当前请求明确需要的专项工具在首轮提供，其余通过现有工具搜索的 `kiro-byo-native` 目录发现。目录仅在本轮激活，使用现有 Saved Agent 和会话限制，工具执行继续由 Crew 裁决。
- Crew MCP 的绑定发布与就绪标记一起生效，持久化缓存为独立的后续步骤。工具参数在执行前拒绝重复 JSON 键和非有限数值。
- 当前验收在 Linux 执行，包括 CRLF、Unicode 文本和 POSIX 可执行位夹具。Windows/macOS 的宿主操作和文件系统表现需另做实机验收。

## Crew 0.13.1 上下文修复候选

- 在 Crew 支持代发 agent 引导资源的版本上，BYO 使用宿主原有的引导规则投递路径。已安装的 BYO 路由接缝仅增加该能力成员，继续走原有预检和事务更新。
- 首轮保留 Crew 送入的档案、记忆、引导规则及技能正文。显式加载的技能正文不会参与模型路由。历史上下文超预算时，可在原会话内保留短小、完整的档案和稳定记忆块。隐私过滤识别 Crew 的记忆块结束标记，保留后面的非记忆内容。
- BYO 只转交实时挂载且当前 agent 可用的 Crew MCP 说明，内容必须与安装的 Crew 所发布的对应说明匹配。工具发现、调用权限与审批分别沿用原有规则。
- Runtime Trace 的 `context.crew_received` 与 `context.crew_delivery` 记录位置和布尔标记，用于区分宿主输入和发送给模型的上下文投影。隐身和临时会话遵守既有 trace 限制。Crew 的 `Kiro Memory` 预览属于 KAS，由官方引擎自行读取。

## Phase 18：Crew Memory 所有权与 KAS 预览边界

- 以提供的 Crew 0.15.0-rc.6 源码为准：`config/sections_agent.py` 的 `agent.orchestrator_memory` 默认关闭，属于官方 KAS 的跨客户端记忆召回；`acp/kas_memory.py` 对非 KAS 返回空策略，对授权个人会话仅请求 `read_only` 且 `reflection=False`。`session_allocation_parts/memory_policy.py` 在宿主侧校验个人身份、成员、共享、渠道及应用边界。关闭后在适用的冷启动路径旋转仍持有读取权限的旧 KAS SID。
- BYO 不实现第二套长期记忆库，不读取 KAS 私有数据，不伪造 `memoryConfig` 确认，不修改 Crew 的记忆预览开关。继续消费 Crew 已授权的上下文与实时 MCP 工具（`memory_recall`、`learn_*`、`pinned_memory` 等），原有会话隐私、身份、Bot 隔离及宿主审批保持不变。用户可继续在 Crew 内管理自身记忆；KAS 私有记忆跨后端可用性不是已实现的能力。
- 若未来 Crew 发布经授权的 Kiro Memory 读取接口，再评估仅接入宿主提供的只读来源，不创建 BYO 独立存储。只读不代表两种来源的内容一定一致，也不证明聊天结果不会间接进入 Crew 正常学习流程。真实 KAS 引擎与网关行为留待最终验收。
- MCP 审批到传输准入之间携带已确认的服务、工具名和输入 schema；目录变化后拒绝，不为已审批工具重新发现绑定。目录锁不跨远程调用持有；宿主端授权仍是执行的最终依据，不宣称跨进程原子撤销。

## 0.6.5 会话策略与运行边界

Crew overlay 用 `prepare_session` 保存每个 handle 的状态，并通过 `session_meta` 在 `session/new` 或 `session/load` 中提交独立的 `_meta["kiro-byo/session-options"]`。BYO 在初始化 MCP 和确认启动前应用会话策略。较旧的宿主或 Core 使用 `_kiro/session/host_options` 兼容握手，会话在隐私 checkpoint 写入成功前保持待确认。状态和工具请求中的权限档位是 Crew 快照，`session/request_permission` 始终负责本次工具裁决。一次 Native 调用内复用同一裁决，临时扩展的目录权限随调用结束收回。

Conductor 模式由 Crew 的聊天设置、身份投影和切换锁决定。BYO 使用 Crew 报告的 Conductor、Worker、已配置的 Conductor Agent 或正向 work link 证据，交给既有 `crew_orchestration_boundary` 否决本地派发、Reviewer 和可写 Team Board。宿主拥有这些会话的跨会话编排。普通会话保留现有本地策略能力。Type 选项和模型目录的投影只读取配置，交由本轮输入触发实际路由。

已记录的隐私限制与只读位随会话恢复。只有已保存的 `persistent` 隐私状态，才可在 Crew 恢复时继续使用宿主提供的 `persistent` 提示。显式撤回记忆、未知策略和非 `persistent` 会话关闭学习路径，仍保存聊天检查点、Durable Run 和必要的 Native 审计。可选 trace、TurnTelemetry、Gaia Ledger、模型能力观察和共享路由证据受此隔离。`incognito` 仅在 Crew 显式允许时读取现有记忆，`temporary` 关闭记忆。

## Cardinal System（卡迪纳尔系统）

Cardinal System 是整个 Kiro BYO 的模块化系统；Core 内的 `cardinal/system.py` 是既有协调门面，不等于整个系统。五大逻辑分类 Resource / Runtime / Decision / Capability / Management、十四个模块及 Core 的源码归属见 [Cardinal Classification](CARDINAL_CLASSIFICATION_110.md)。Crew 的后端选择继续支持官方 Kiro Agent 与 BYO。Tiga、Dyna 和 Gaia × RSI 均为 Cardinal System 的组成模块，同时通过独立可卸载插件包分发、安装和启用；不是 Cardinal 之外的独立系统。

| 阶段 | 职责 |
| --- | --- |
| 会话投影 | 按 Crew 确认的隐私策略给选型、主模型、子代理、复核和压缩提供上下文。临时会话中，选型按过滤不可读取记忆后的本轮输入和历史计算长度。原始事件与会话记录由既有生命周期管理。 |
| 模型选型 | 使用已配置的能力抽屉、执行协议、七形态策略和本地证据。保留图像能力准入与会话模型连续性。规划中的一批子代理共用候选评分，在有足够的合格模型时优先分配不同模型。选型零供应商请求。 |
| 执行许可与预算 | 计划预览与实际准入共用 Crew 所有权规则。在实际准入时重新检查宿主证据。主模型、规划子代理及复核共用 `TurnState.provider_rounds`，重试计入；规划子代理为主模型留出一次请求机会。 |
| 专项委派 | Chat/Agent 通过 Crew 授权的工具使用媒体、检索等专项模型。先绑定每个候选的实际协议，再从同一批合格候选中取用该绑定。已批准的实际请求经过既有专项去重预算。 |
| 自我演进 | Gaia xRSI 的 V1、V2、SV、SSV 继续使用冻结路由证据与现有治理。只有满足签名、基线绑定和有效期的 SSV 权重才能用于允许使用运行证据的会话。 |

Cardinal 复用当前的 ACP 回合、模型适配器、Crew 权限入口和 Durable Run。`Cardinal` 与原请求计数访问名称继续支持旧调用。对接新的供应商优先使用现有协议和模型级能力声明。七形态策略由 Tiga 与 Dyna 提供。 0.7.4 从分发包移除了已退出调用链的旧能力适配层与自动元数据刷新模块。远程目录刷新继续由供应商设置的显式操作触发。

## 0.7.1 中断恢复去重

- `turn_runner.py` 保留 Provider 中断时取消优先于 Steering 的两次时序观察；从一开始已经取消的请求不消费 Steering，检查 Steering 期间才取消的请求也必须走取消恢复。两种情况现在复用同一处 `_recover_current_turn()`、checkpoint 失败判断和 `_rollback_turn_injected_steers()`，不新增恢复控制器，也不修改 Durable Run、ACP 终态或工具侧作用证据。
- `mode_router.py` 的主模型与协作模型评分并非可证明的重复决策，0.7.1 不修改七形态选型、供应商协议和 Crew 宿主接缝。`provider_rounds` 沿用第一批单一事实来源。
- `release_approved=false`：新版仅有 Linux 离线验收；Windows、编译 Dashboard、Crew 0.13.1 源码接缝以及真实 Provider 均未验证。

## 0.7.3 Cardinal System 命名与请求预算入口整理

- 正式运行类名为 `CardinalSystem`（原代码名 `Cardinal`）；保留 `kiro_byo.cardinal.system.Cardinal` 作为同一类的兼容别名，原模块路径、`TurnRunnerMixin._cardinal()` 与 `_kiro_cardinal` 属性均不更改，避免破坏旧测试及宿主适配。
- 主模型、规划子代理和复核的三处 Chat/Agent 请求预留改为通过现有 `CardinalSystem.reserve_provider_round` 入口；它与旧的模块级 `reserve_provider_round` 是同一个函数，仍在 `session.state_lock` 内扣减 `TurnState.provider_rounds`，重试、主模型保留位、取消优先和输出字段保持原样。
- Cardinal System 的长期定位是 BYO 内部自动管理与平衡维护，不等于当前已完成所有自主管理闭环；本批不引入监控后台、网关、额外状态存储或自动供应商探测。Crew 仍拥有权限、上下文和跨会话任务图。
- 名称变更不构成 Windows、真实 Provider 或 Crew 0.13.1 宿主源码接缝认证；`release_approved=false`。

## 0.7.3 可证明的去臃肿：Reasoning Options 重复定义

- `ReasoningOptionsMixin._background_auto_effort_default` 在原 0.7.2 同一个类中连续定义两次，两个 AST 完全相同；Python 仅保留后一个定义。删除前一份覆盖掉的定义，不增加包装、状态或控制流。
- 保留后一个实现和既有 Thinking/Effort 模型级能力约束，首轮背景模型 `auto` 默认、显式模型默认与固定推理默认均不改变；新增静态唯一性回归以及边界行为验证。
- 遗留 Cardinal 符号与 `CardinalSystem`、Crew/ACP 契约、Gaia 及 Tiga/Dyna 策略均不变，发布仍须实机验收；`release_approved=false`。

## 0.7.3 ACP 退出时有界队列修复（0.7.2 同源静态审计）

- `acp_server.py` 的 `run()` 退出时捕获 `queue.Full`，但文件原先没有 `import queue`；Writer 输出队列已满时会在 join 前抛 `NameError`。补回本文件的显式标准库导入，不改变队列上限、退出超时、ACP 线序或重试语义。
- 新增 `test_164_acp_shutdown_queue_full.py`，分别覆盖退出时队列已满与有容量两条路径；使用真实有界 `queue.Queue` 和模拟 writer 检查原有的 join 交互。
- 一并修正了 `acp_server.py` 的两处 `agent→client` 乱码注释（仅注释，不改变执行）。

### Provider SSE JSON 外层校验（0.7.3 同版本精简）

五种已实现的流式 Chat 协议共用 `providers/http_sse.py::parse_sse_json_object` 校验 JSON 对象和错误文本；供应商事件分派、工具循环、Thinking、原生续传、取消与权限仍归原适配器和 Core 执行链。此处不据协议家族推断模型能力，也不更改七形态资格或模型级 Transport。

## 0.7.7 Cardinal 内部边界与供应商契约同步

- `cardinal_budget.py` 独占原有的回合请求准入和专项请求去重函数，使用同一 `TurnState`、会话锁和进程内意图集合；`CardinalSystem` 与旧入口仍引用同一函数。没有新增预算状态、收费账本或重试机制。
- `cardinal_context.py` 负责原生续接数据的归属与出站历史投影。采用最终生效 Transport、模型 ID、调用目标和部署绑定标识；供应商各自拥有原生数据内容，Crew 的权限、记忆与任务图仍由宿主决定。旧记录不写回；没有部署标识的旧记录仅保留原有的同模型同协议匹配语义，不能证明端点未曾变化。
- `providers/wire_contracts.py` 与 Mistral、Cohere 编码器共享思考关闭值解析；本地可编码与真实 API 接受是不同证据。通用 Chat 的 DeepSeek 原生历史与 Mistral 缓存提示基于实际 HTTPS 请求目标判断，而非供应商预设名称。显式原生协议选择仍尊重用户配置。
- `scripts/verify_crew_source_subset.py` 为开发侧只读源码契约检查，支持原始 Crew 源码 ZIP 或路径保持的子集；检查已提供语义接缝、Harness 方法形参及新建/恢复调用参数，不 import 宿主，不写入宿主，不推广版本兼容声明。
- 本轮仍保留 0.7.7，未新增宿主改写接缝，未验证完整 Windows E2E 或真实供应商请求；`release_approved=false`。

## 0.7.8 Cardinal Identity 与能力准入

模型显示 ID 与实际部署身份分离；全目录解析后再检查任务准入，冲突时不得从已过滤候选中重新解释固定模型。普通无冲突的显示 ID 保持原样，保留旧版裸 ID 的聊天解析规则。Auto 和 Type 命名空间保留给 ACP。Cardinal 能力准入返回实际生效的 Transport，避免路由与结构化专项重复解析。无新增宿主改写、无用户数据迁移；Windows/Provider E2E 仍待验证。

## 0.7.9 Cardinal State Isolation

连接冷却共享连接指纹并按 App home 隔离；过期、异常和外来字段不进入冷却记录。旧无绑定原生续接仅适用于未修订连接，已修订连接保留可见历史而不复用旧原生状态。

## 0.8.0 Knowledge Routing

知识库使用 Crew 自有存储、分块、向量索引和调度。BYO 只接管受验证的提取会话模型路由。角色模型配置优先于通用会话提示；模型目录仅提供具体可用模型和 Auto。禁止 MCP 挂载并验证零工具投影。0.14+ 安装预检必须覆盖知识库路由 owner。短 ID 是展示/输入别名，ACP 持久化 wire ID 暂保持兼容。

## 0.8.5 Crew 安全边界

- Crew 独占 Trust / YOLO / PreToolUse 和宿主治理裁决。BYO 本地硬拒绝先行；其余可执行 native / MCP 调用逐次通过 `session/request_permission`，携带现有真实工具标识与参数。旧本地免审批提示与 saved-agent allowedTools 不再授权执行。允许一次或始终允许的回执均不构成本地未来授权缓存。
- 不复制 Crew 安全页面、拒绝规则库、SEL 或身份策略。第三方应用信任不等于工具许可。对未证实的 saved-agent toolsSettings 和宿主门禁继续保持原有保守约束。
- 临时目录授权失败回滚，撤销按已保存身份进行；敏感路径判定独立于允许根选择。Web 特殊地址不因 is_global 而自动放行。此处不是操作系统级沙箱，也不解决所有路径竞态。Windows Job Object 仅用于进程生命周期；不得冒用官方 Kiro CLI 隔离身份。
- 官方契约参考： https://github.com/kirodotdev/KiroCrew/blob/main/docs/architecture/security-deep-dive.md 与 https://github.com/kirodotdev/KiroCrew/blob/main/docs/system-specs/modules/security.md 。RC5 仅核对选定接缝，真实宿主门禁覆盖、脱敏、SEL、治理、Windows 进程隔离及 Provider 仍需实机验收。`release_approved=false`。

### 0.8.6 历史清理候选边界

Prompt、显式 Crew work bind、手动上下文压缩共享会话运行锁与 durable history 准入边界。全量记录清理只允许在删除前短时重试 Turn 锁竞争；等待时释放 history fence，取得全部 idle 锁后保持栅栏完成原有清理。真实活动 Run 保护不变。`HISTORY_TURN_BUSY` 代表本次清理未开始删除，不等同其他 I/O 或部分删除错误。保留稳定锁文件。研究 R0 仅离线探测计划，不改变正式路由。

## 0.9.6 推理控制与请求记录

- 具体模型不参与七形态评分；Crew 清除手选力度表示恢复模型当前声明默认值，未声明则保持上游默认。显式锁定优先，系统辅助保留既有专用策略。
- Tiga/Dyna 的 Auto 沿用现有七形态策略、动态路由和部署级证据；不强制换模型、不改变 Power/Strong 的既定最高档偏好。Gaia × RSI 的研究与审批边界保持不变。
- 请求记录保存已完成的直接调用的适配器控制值、设置来源、模型连接身份、角色和阶段。最多 64 项，记录大小超限先省略明细而保留汇总及原有用量；旧记录、独立子会话、未完成调用不补造。此数据不证明上游内部执行档位。
- context.crew_delivery 记录预算裁剪前后的本地 Token 估算分类。分类用于定位上下文成本，不改变裁剪语义，不等于上游计费。

### Crew RC6 Worker MCP / Tool Bridge（Phase 19）

- Crew 镜像的 MCP array 使用宿主已提供的 `session_key`、`session_control_mounted`、`stub_server_names`、`stub_elements`。Worker kit 的选择由 Crew 的执行记录决定，不以 Bot 名字或旧会话缓存代替；Gateway 已接管的名称不再降级为未经宿主桥接的 raw 启动。合并后的 stub 必须通过同一次 Crew projection 的 allowlist 和 disabled_servers；per-tool denied_tools 原样交还 Crew。身份绑定的 Crew stub 使用 Crew 的 `is_session_bound_crew_stub` 检查及实例环境函数，不签发 BYO token。Worker 描述符调用 Crew worker_session_spec 时传入该次启动的 member_dispatch 挂载事实。
- 已确认的 Crew 会话中显式选中的 MCP 工具可在 live catalogue 后直接显示；Worker 显式选中的小型用户 MCP 目录在 12 项上限内按需展示，较大目录与 wildcard 继续通过工具搜索发现。仅对已挂载的明确选择服务器共用既有 8 秒 warm-up 等待预算；不扩大授权，不跳过 Crew 每次工具审批，不使用跨 Crew 会话 schema cache。动态能力的新 session/new 使用新宿主投影，不主动扩大旧会话权限。
- Web Search 保持 Brave、SearXNG、DDG、Bing RSS 及既有自定义 HTML 路径；多源检索不因前两路低词法匹配即停止，仍服从原预算；长 CJK 查询增加保守双字片段匹配，仅作为检索提示。HTML href 只解码一次；DDG redirect query 按 URL 结构解包，保留目标原始编码。未验证真实供应商覆盖率或官方 KAS 实机效果。
- 尚未宣称完整 Bot 生命周期或精细 Worker tool limits 对等。Crew 全量依赖（当前环境缺 croniter）及 Windows/Gateway 端到端验证继续留待实机阶段。无独立 BYO Memory。

### Resource 统一接入（0.11.3）

Provider → Platform/Product/Profile → Model 目录/协议 → Account 账户证据；各模块仍独立。普通接入只读识别；专用套餐 Key 在用户测试/添加许可下使用有界官方推理验证，高级地址覆盖兜底；计费事实不由 Key 前缀推断。详见 [统一接入审计](RESOURCE_PROVIDER_ACCOUNT_0112.md)。

## 2026-12-10 Resource 复审

2026-12-10 复审：Resource 内 Provider / Account 分别处理当前官方接入产品和真实账户证据；淘汰产品不静默迁移计费路径。新协议须经实际适配与验证，详见 [Resource 审计](RESOURCE_PROVIDER_ACCOUNT_0112.md)。

## AGI-Oriented Architecture · 2026-12-10

兼容现阶段 AI，面向持续发展的通用智能（AGI）。不以当前模型的认知、模态、上下文、规划或工具使用缺陷定义长期发展目标；阶段性的工程约束必须有明确的适用边界，不能变成永久能力上限。系统越能利用通用智能的原生能力，越不应强制引入额外的补偿性模型调用。

- Resource / Provider：统一供应商及当前官方产品入口，接入协议随智能演进；不以某个 API 形态定义智能。Model：按资源性质而非单项能力区分通用智能与专项工具；完整保留通用模型原生任务、输入输出模态及证据。Account：按实际授权和资源权益处理计费、额度，不假定未来永远按 Token 计费。
- Capability / Format：与模型是否能自行解析无关；提供受控、保真、标准化的读取、结构化信息交换、原始字节和交付路径。Tool：独立的专业服务、模型、软件和环境行动接口，提供可选能力延伸，不是通用智能必经的补偿管线；独立配置与宿主批准仍有效。
- Runtime / Decision：尊重通用智能原生规划与能力，七形态策略是可选的资源利用方式，不是 AGI 的认知上限；不因当前能力缺陷强制拆分、复核、调用专项模型。Management：记录证据和当前实现限制，不将未知等同于不支持。
- 能力声明、资源归属、当前传输执行资格、真实调用证据、宿主权限彼此独立。原生模态能力不等于已安装 codec 可以传输该模态；仍须经过部署、生命周期、账户权益、Crew 权限和预算约束。不可为追求开放而虚构协议支持或绕过授权。

本轮实现：明确的通用 Agent 声明与原生专项任务并存，即使目录未提供完整输出模态也保留；明确专项任务通过 Chat/Responses 等公共接口并不会变成通用 Agent。仅声明非文本输出的通用资源保留于 Resource 目录，但当前文本 ACP 执行与默认模型选择仍被阻止；管理界面显示当前 ACP 不可用。历史工具导出不再将这种通用资源误作专项模型。对旧配置中已持久化的否定分类不擅自改写，需重新发现或修订证据。专用工具配置、原始格式读写、已有权限及 Gaia 不改变。本轮未实现未来 AGI 原生协议或全部厂商实网适配；当前 Format codec 限制仍需真实协议验证后扩展。


## 第二阶段工程候选 · 2026-12-10

- `kiro_byo/resource_contracts.py` 是资源值类型的唯一声明位置；旧 `config` 导入保持对象身份兼容。协议实现可直接依赖值契约，不必导入配置加载器。配置、策略、运行时之间的剩余耦合尚未消除。
- `kiro_byo/secure_http.py` 是配置型 HTTP 传输共同入口，拒绝自动重定向，远程必须 HTTPS，仅回环允许 HTTP 且不走环境代理。Chat Completions 的绝对请求路径必须与配置端点同源。公开网页检索使用原有独立的 DNS/地址安全机制，不共享账户凭据。
- 七形态、Tiga/Dyna 策略、Gaia 私有源码及审批机制未改变；Crew 生成式接缝、TurnRunner 17 个 Mixin、原生非文本能力交换和商业权益执行约束仍需后续真实验证。此候选没有发布批准。

## 0.11.3 · 热界面与资源状态连续性

- Crew 首次打开 BYO 才初始化。模块存活期间使用固定槽内存快照（状态、预设、任务、账户、记录、路由等），切换页签/重新挂载先显示上一次已取得的状态；记住页签、设置分区、滚动及非密钥选择。不缓存整个 DOM，不持久化 API Key、未提交表单或页面树；真正重新启动 Crew/WebView 后仍需首次加载。
- 同一读取合并在途请求，变更前后使相关读缓存失效，防止旧响应覆盖新配置。当前可见页面合并读取轻量 revision（通常 5s；记录页原 1s），发生变化再刷新必要数据；任务及路由沿用可见页面的有界刷新节奏。远程账户/额度只在首次或过期进入账户页、手动刷新等既有读取场景查询；没有新增周期性商业请求。离开或隐藏时不发轮询请求；真正宿主销毁模块则内存失效。
- 原生 CSS 动效：冷加载骨架/旋转提示、真实请求按钮加载态、顶部活动指示条、依据已完成配置步骤的进度、既有账户用量环及乐观偏好/形态更新。采用减少动态效果设置；无伪造百分比、动效库、额外驻留后端服务、持续动画定时器。品牌本地图标异步解码，无新增图片加载请求。界面状态为展示快照，不能充当权限、实际余额或实机验证证据。
- 保留 RC8 自动供应商接入、套餐校验及账户后端行为。用户已报告百炼套餐推理验证通过（单次模型，不代表账户全权益、全部模型或计费验收）。供应商/账户联合回归 190 通过；未使用真实 Key 或新增付费探测。变更供应商、模块或记录时联动失效账户缓存。
- 新版 Crew 0.15.0-rc.9 标签已见；本轮官方下载源码因 DNS 失败，已提供的 RC6 集成版静态预检通过 36 接缝/6 JS。原 RC8 预检是基线历史证据；RC9 必须本机预检，未通过不强制补丁。没有修改 Crew 接缝、原生推理协议、七形态策略或 Gaia 私有实现。Windows 实机、全商业账户和真实长程任务仍待验收。热界面无感切换与内存/冷启动零回退尚须真实宿主测量，不宣称零开销。

## 0.11.5 · Account 简化版

Account 仅使用已配置的推理 API Key 进行固定官方域名的只读查询；移除独立管理授权、OAuth/CLI/AK-SK 路径及相关表单与接口。无法直接查询的产品显示“不支持账户查询”，本地近期用量仍可查看。旧管理凭据和配置不再读取，也不自动删除用户数据。账户页固定于可用窗口内，常规内容无滚动条，确实溢出时仅列表/详情内部滚动，外层不延伸。核心内容最大宽度 760px，三列两行统计、窄屏响应式、短内容居中。22 个共享展示案例（含空列表），不再保留已移除授权功能的展示案例。七形态、推理协议、缓存及骨架屏不变。
