# Cardinal System · 0.11.0 Architecture Candidate（2026-12-08）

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

本版关键行为（与源码一致）：**显示名 = 调用 ID**（显示名原样等于实际调用模型 ID，同名/归一化冲突以独立资源键或稳定派生 ID 区分，上游 wire model ID、供应商分组、配色、能力和计费独立不变）；**后台形态对所有来源放开**（`provider_products.py` 的 `COMMERCIAL_SCOPE_ENFORCED = False`，非交互计划端点不再被拦截，旧版只允许对话/协作来源；设为 `True` 恢复旧限制）；**每轮 token 硬上限默认 800 万**（`runtime/turn_token_budget.py` 的 `DEFAULT_HARD_LIMIT = 8_000_000`，可用 `turn_token_hard_limit` 覆盖）。

旧 Gaia 的 RSI 私有执行器、研究 API、专用工具、动态策略覆盖、观测写入、研究界面与运行脚本已从本构建移除。历史记录中兼容字段保留为空或原有历史值，旧数据不会自动删除。请在升级前通过 Crew 日程界面停用曾配置的旧研究任务（若有）；安装 Core 0.12.0 后在模式页导入新 Gaia.zip。旧私有 Gaia ZIP 不兼容，新包只含 manifest.json 和 policy.json。此前研究数据及旧源码仅留在用户原有备份，不参与本次路由。完整真实 API、Windows、全部宿主原生后台及实际质量收益仍待验收。

> 术语说明：下方分类表及历史阶段段落为原样保留的工程记录，其中"七形态"、"Tiga/Dyna 0.5.0"、"Gaia × RSI"为当时措辞；当前以上文 0.12.0 为准（十一形态、版本统一 1.0.0、Gaia 为 JSON-only 策略包非 RSI）。


Cardinal System 是整个 Kiro BYO，不是形态决策器，也不是单个 Python 类。Core 是共享基础设施和宿主接缝。五大分类是逻辑职责归属，不是新增五个服务、进程或框架，也不是替代已有八个物理包层。实际物理路径继续兼容，新的 `cardinal/module_registry.py` 记录唯一所有者，`scripts/verify_layers.py` 校验源码归属，构建脚本写入 `BUILD_INFO.json`。`cardinal/system.py::CardinalSystem` 是既有协调门面，旧名称和导入路径不变。

| 分类 | 模块 | 职责和当前边界 |
|---|---|---|
| Resource | Provider | 共享传输、认证适配、连接和供应商产品目录；不拥有余额服务 |
| Resource | Model | 模型发现、部署能力、资格和证据；不提供执行授权 |
| Resource | Account | 余额、账单、套餐、近期用量；现行 `accounts/` 独立维护，按实际连接路径分发查询 |
| Runtime | Agent Harness | 单回合执行、预算、受控循环、运行时恢复策略 |
| Runtime | Session | 会话投影、持久事件、Run 回执及恢复、上下文预算 |
| Runtime | Task | 本地 AgentTask/ExecutionPlan/Team，宿主所有权优先 |
| Decision | Decision Engine | 选择、形态、推理控制、动态交接；不拥有审批 |
| Decision | Tiga / Dyna / Gaia | 三个平级的 JSON-only 策略插件（版本 1.0.0）；Gaia 已不含 RSI 研究执行，策略不授予执行权 |
| Capability | Format / Tool | 格式读取转换、工具注册和调用；Crew 审批、工作区边界优先 |
| Management | BYOM / Diagnostics | BYOM 既有可选连接配置组件及其生命周期不变；诊断、观测、记录 |
| Core（不计入十四项） | 共享基础 | ACP、Crew 集成、配置、凭据、模块注册、进程边界、协调门面 |

`BYOM` 的分类不改变实际安装依赖：当前主模型接入仍依赖 BYOM；供应商传输随 Core 共享。注册表是静态工程所有权，不是插件安装清单；可选模块的真实性仍由既有 `cardinal_module_manifest.json` 和 `cardinal_modules/catalog.py` 检验。Tiga/Dyna/Gaia ZIP 继续独立，Core 内的策略桥接代码不等于插件本体。

## Harness / Loop 的本轮真实改造

- 将 `TurnRunnerMixin._run_provider_tool_loop` 移到 `runtime/agent_loop.py::AgentLoopMixin`，保持同一个 ACP 对象、回合状态、回调、请求计数与权限门；无新线程/进程/循环实例。入口签名及继承调用兼容。
- 保留原 10 条显式继续分支和正常工具批次的隐式继续。原逻辑步号（重试/无副作用 fallback/失败 Worker handback 同一步；正常工具、Steering、已完成 Worker handback 新一步）不变。异常 provider directive 进入原内部错误收尾，不能进入成功路径。
- 保留 `turn_state.py` 单一相位状态机、`cardinal_budget.py` 唯一权威请求预算、`provider_round_invocation.py` 的调用和上下文边界、`tool_batch_execution.py`、`provider_loop_terminal.py`，以及原 Durable Run 封存、取消、Steering、权限、子任务共享预算。并非重新开发一套 Harness。剩余 TurnRunner orchestration helper 还未进一步拆分。
- 未实施新的自动评审循环、新模型额外调用、跨会话调度器、动态任意插件、通用热插拔。模型成本、缓存、执行质量收益须测量，不能由目录重构推出。

```text
Crew (identity / permission / scheduling / work graph)
  -> Core ACP v1 transport & session admission
  -> Runtime Agent Harness: AgentLoopMixin
     -> Decision: route / existing policy / runtime feedback
     -> Resource: model eligibility / provider codec (Account stays read-only management)
     -> Capability: tools via existing Crew gate
     -> Runtime Session: persist / recover / finalize
     -> Management: existing governed telemetry
  -> Core ACP stopReason (after existing terminal checkpoint)
```

## 上游对照（公开资料，2026-12-08 查阅）

- ACP [v1 prompt-turn](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/protocol/v1/prompt-turn.mdx) 与 [v2 migration](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/protocol/v2/migration.mdx)，[上游版本](https://github.com/agentclientprotocol/agent-client-protocol/releases/)。当前稳定 v1、v2 Preview。上传 Crew 的 `acp/harness/kiro_byo.py::protocol_version` 返回 1，BYO `protocol.py` 也是 1。v2 区分 prompt 接收和 idle 终态，需要双端契约验收，不能仅修改版本数字。本轮不升级 wire、不假冒 v2。
- OpenAI [Harness Engineering](https://openai.com/index/harness-engineering/)、[Agent Improvement Loop](https://developers.openai.com/cookbook/examples/agents_sdk/agent_improvement_loop)：采用可测试边界、回执和评估闭环的原则；不为每轮强制额外模型评审，也不复制 Codex 的产品控制面。
- Anthropic [Scaling Managed Agents](https://www.anthropic.com/research/managed-agents)、[Harness design](https://www.anthropic.com/research/harness-design-long-running-apps)：区分持久会话、执行驱动及隔离环境；保留 Crew 授权与 BYO 既有本地持久状态，评审只在已获准策略下执行。
- Google ADK [event loop](https://github.com/google/adk-docs/blob/main/docs/runtime/event-loop.md)、[cancellation](https://adk.dev/runtime/cancel/)：区分状态提交和事件投影，停止条件优先；不引入 ADK 运行依赖。
- DeepSeek DSH [architecture](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md)、[agent](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/core/agent/README.md)：参考循环驱动与代理服务分离、稳定插件边界。BYO 不直接采用 Cordis 或开放任意插件热加载。
- xAI [API pricing](https://docs.x.ai/developers/pricing)、[Grok model tool contract](https://docs.x.ai/developers/models/grok-4.7)：区分服务端工具和本地工具执行，不把 provider-side tool event 当作宿主授权，计费归属需按实际回执验证。本轮不改变 Grok wire 或 Account adapter。

上述是设计参考而非已移植各家完整实现。Crew 归属检查以实际提供的 2026-12-07 归档为准，归档已带 BYO 补丁。Windows、真实 API、未打补丁原版 Crew 的端到端验收仍独立进行。

## Runtime 边界第二轮（2026-12-08）

保留上一轮 Agent Loop、ACP v1 与五分类。将 TurnRunner 中的 21 个方法（673 行方法源码）迁至以下单一实现：

| 源码 | Cardinal 归属 | 职责 |
|---|---|---|
| `session/run_lease.py` | Runtime / Session | Durable Run 心跳及过期租约隔离 |
| `session/turn_recovery.py` | Runtime / Session | 会话回滚、保留可能的外部副作用、Steering 注入及回执 |
| `host/crew_capability_projection.py` | Core | Crew 工具权限投影、浏览器及 Memory 握手、能力目录同步 |
| `runtime/tool_projection.py` | Capability / Tool | 模型可见工具、专项能力目录及有界搜索 |

TurnRunner 通过继承组合这些实现，不增加运行实例或持久化服务。工具投影内部类级调用改用 classmethod 分派；外部既有 `TurnRunnerMixin._active_tools_for_turn(session)` 及实例调用仍可用。保留实际工具审批、重试、预算、ACP v1、账户和策略插件行为；不将模型可见性视为执行授权。不把 Crew 原生任务图或设置复制到 BYO。

专项回归 263 passed / 1 skipped / 7 subtests passed（包括上传宿主源码事务），Node 190 passed，五语言和架构检查通过。新增四项模块归属、拒绝工具、租约丢失和旧心跳隔离测试。旧治理测试在上一版也失败，原因是 mock 缺少 GuardDecision.repeated_count/cycle_length；替换为真实 GuardDecision，未改生产代码或原断言。跳过项需要可导入的 kiro_crew.memory_provider.render；仅上传源码未提供已安装运行环境。全量 Python、Windows、真实 API、原版 Crew 和浏览器视觉尚未验收，release_approved=false。

## Runtime 第三轮：Admission 与 Tool Effect（2026-12-08）

- `session/prompt_admission.py::PromptAdmissionMixin` 是 prompt admission 的唯一实现，拥有会话本地锁、跨进程 turn 文件锁及 ACP 终态缓冲的事务范围，仍调用既有 Harness 入口。Crew 负责排队、工作关联及会话权限；不新增队列、线程、循环或 ACP 协议。
- `runtime/tool_effect_policy.py::ToolEffectPolicyMixin`（Capability / Tool）拥有副作用分类、Relay 只读工具判定及批准后 dispatch 前的 cancel/steer gate。未授权外部工具的 readOnlyHint 不能成为幂等证明；取消优先于 steering；安全副作用集合统一由此模块提供。实际审批与执行仍由既有 Native/MCP dispatch 负责。
- 将上述五个方法移出 TurnRunner，主文件 2362 → 2159 行；基线与候选的所有 TurnRunner 方法 AST（含迁移方法）逐一相等，既有入口签名通过继承保持兼容。该轮是边界整理与回归保护，不是新的执行语义或性能承诺。
- 增加四项测试：归属/单一实现、外部只读提示不可信、审批后 cancel/steer、终态发送前两锁释放。账户与独立插件 payload 不改。继续维持 ACP v1 和 Crew 0.15.0-rc.6 契约。

验收：169 项专项 Python 全部通过（含上传 Crew 源码事务、Account 旧测试及 17 项辅助调用测试），Node 190 通过，五语言、架构和三策略插件离线集成 21 项通过。全量 Core/Gaia 初次尝试在 816 passed / 25 failed / 4 skipped / 18 subtests passed 时主动中断；9 个非辅助调用失败在上一版本逐项重现，另 16 个辅助调用失败源于旧 mock 指向 adapter_for 而生产调用已使用 _adapter_for_scope，修正 mock 后该文件 17 项通过，不改生产协议或断言。全量未重跑至完成，9 项历史失败仍未处理；Windows、原版 Crew、真实商业 API、浏览器视觉验收仍未完成。release_approved=false。

## Decision contract candidate

AI Decision is a virtual Crew/ACP selection for the existing seven forms, not an additional strategy or module. Reapply the integration after upgrade. Existing manual form/model pins are preserved; select AI Decision explicitly in an old conversation if needed. Route audit distinguishes local, AI, fallback and skipped. Existing execution and security gates remain. See source docs/CARDINAL_FORM_DECISION.md for limits.


## 0.11.1 模块组合候选（2026-12-10）

新 `cardinal/module_manager.py` 在保持静态所有权注册表的同时定义十四模块初始化契约、已注册服务生命周期及状态投影；生产 Agent Loop 接入 `runtime.agent_loop` 服务。`AgentLoopPorts` 为冻结的回调边界，旧 Mixin 仍兼容。ACP 的 ClientRequestBroker 独立拥有待响应状态，决策信号/准入/评分与工具回合/relay 职责已提取。现阶段仍保留既有 Session/Task 和可选模块生命周期；不支持任意代码热加载，Gaia 实现不变。新增 `/cardinal/modules` 为只读交付状态接口，不声明实时健康。静态导入依赖基线由 `verify_cardinal_dependencies.py` 约束。完整验收记录见源码 `docs/ENGINEERING_CONTRACTS.md`；本轮未完成发布门，release_approved=false。

Resource 的 Provider、Model、Account 保持原分工，统一通过 Platform/Product/Profile 连接契约协作，不增加模块。参见 [0.11.2 审计](RESOURCE_PROVIDER_ACCOUNT_0112.md)。

Resource 协议修复：Provider 拥有专用套餐有界验证与产品路由；Account 拥有同一推理 Key 的只读账户查询、产品匹配与计费证据。保持十四模块和现有依赖边界。

## AGI-Oriented Architecture · 2026-12-10

兼容现阶段 AI，面向持续发展的通用智能（AGI）。不以当前模型的认知、模态、上下文、规划或工具使用缺陷定义长期发展目标；阶段性的工程约束必须有明确的适用边界，不能变成永久能力上限。系统越能利用通用智能的原生能力，越不应强制引入额外的补偿性模型调用。

- Resource / Provider：统一供应商及当前官方产品入口，接入协议随智能演进；不以某个 API 形态定义智能。Model：按资源性质而非单项能力区分通用智能与专项工具；完整保留通用模型原生任务、输入输出模态及证据。Account：按实际授权和资源权益处理计费、额度，不假定未来永远按 Token 计费。
- Capability / Format：与模型是否能自行解析无关；提供受控、保真、标准化的读取、结构化信息交换、原始字节和交付路径。Tool：独立的专业服务、模型、软件和环境行动接口，提供可选能力延伸，不是通用智能必经的补偿管线；独立配置与宿主批准仍有效。
- Runtime / Decision：尊重通用智能原生规划与能力，七形态策略是可选的资源利用方式，不是 AGI 的认知上限；不因当前能力缺陷强制拆分、复核、调用专项模型。Management：记录证据和当前实现限制，不将未知等同于不支持。
- 能力声明、资源归属、当前传输执行资格、真实调用证据、宿主权限彼此独立。原生模态能力不等于已安装 codec 可以传输该模态；仍须经过部署、生命周期、账户权益、Crew 权限和预算约束。不可为追求开放而虚构协议支持或绕过授权。

本轮实现：明确的通用 Agent 声明与原生专项任务并存，即使目录未提供完整输出模态也保留；明确专项任务通过 Chat/Responses 等公共接口并不会变成通用 Agent。仅声明非文本输出的通用资源保留于 Resource 目录，但当前文本 ACP 执行与默认模型选择仍被阻止；管理界面显示当前 ACP 不可用。历史工具导出不再将这种通用资源误作专项模型。对旧配置中已持久化的否定分类不擅自改写，需重新发现或修订证据。专用工具配置、原始格式读写、已有权限及 Gaia 不改变。本轮未实现未来 AGI 原生协议或全部厂商实网适配；当前 Format codec 限制仍需真实协议验证后扩展。

## 0.11.3 交付边界

沿用上文 Resource、账户、执行与模块契约。前端展示快照固定槽复用，按变更失效并仅在可见时同步；远程账户查询不新增后台周期请求。未新增供应商、账户后端协议或授权，RC8 接入保护保留。Crew RC9 仍需实际预检。当前验证见顶层 README 和 CHANGELOG。
