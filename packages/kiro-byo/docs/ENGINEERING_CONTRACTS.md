# Kiro BYO · 研发与维护契约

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

- **显示名 = 调用 ID**：模型选择器显示名原样等于实际调用的模型 ID；同名 / 归一化冲突以独立资源键或稳定派生 ID 区分，上游 wire model ID、供应商分组、配色、能力和计费独立不变。
- **后台形态对所有来源放开**：`provider_products.py` 的 `COMMERCIAL_SCOPE_ENFORCED = False` 时，非交互计划端点不再被拦截（旧版只允许对话 / 协作来源）；设为 `True` 可恢复旧限制。认证、端点校验、配额准入与传输保护仍在各自层执行。
- **每轮 token 硬上限默认 800 万**：`runtime/turn_token_budget.py` 的 `DEFAULT_HARD_LIMIT = 8_000_000`，作为跑飞兜底，可用 `turn_token_hard_limit` 偏好覆盖。

旧 Gaia 的 RSI 私有执行器、研究 API、专用工具、动态策略覆盖、观测写入、研究界面与运行脚本已从本构建移除。历史记录中兼容字段保留为空或原有历史值，旧数据不会自动删除。请在升级前通过 Crew 日程界面停用曾配置的旧研究任务（若有）；安装 Core 0.12.0 后在模式页导入新 Gaia.zip。旧私有 Gaia ZIP 不兼容，新包只含 manifest.json 和 policy.json。此前研究数据及旧源码仅留在用户原有备份，不参与本次路由。完整真实 API、Windows、全部宿主原生后台及实际质量收益仍待验收。

> 术语说明：本文件下方的分节契约与各历史阶段段落为**原样保留的工程记录**，其中"七形态"、"Tiga/Dyna 0.5.0"、"Gaia × RSI"等是当时的原始措辞。当前体系以上文 0.12.0 条目为准：**十一形态**、插件版本**统一 1.0.0**、Gaia 为 **JSON-only 策略包（非 RSI）**。第 5 节"Gaia × RSI 私有研究治理"描述的研究执行器在 0.12.0 已退役，仅作历史边界保留；安全约束不变。


适用基线：0.11.1（Crew 0.15.0-rc.6）。此文合并原开发参考与历史阶段说明，供维护者查阅，不是新功能或验收报告。具体行为以源码、策略 JSON、当前测试和[发布审计](../../CHANGELOG.md)为准。原 24 条不可变规则见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 1. 系统与模块边界

- Cardinal System 是统一入口；Scheduler、Runtime 是内部职责而非独立服务。Python 保持生产内核，原生计算实验不在主源码。TS 源及提交的 MJS 产物必须同步验证。
- Crew 保有身份、工作空间、记忆、工具审批、原生 Worker/Conductor、跨会话编排及宿主配置所有权。BYO 不复制宿主服务、不绕过权限、不凭界面配置宣称会话已握手。
- BYOM、Format Module、Tool Module 默认集成于 Core，独立维护源码位于 `src/kiro_byo/cardinal_modules/`。Tiga、Dyna、Gaia 是三个平级可选策略插件（Gaia 已不含 RSI 私有执行）。各模块的实际目录、依赖及边界见 [Cardinal 分类](CARDINAL_CLASSIFICATION_110.md)、`scripts/verify_layers.py` 与 `cardinal_module_manifest.json`。保持兼容接口和冻结测试向量。
- 调度、准入、资源预算及回执使用原有状态与锁。可选只读 Worker 不能耗尽 Lead 与必要复核的保护预算；连接冷却、取消、Steering、隐私、硬锁与权限优先。仅在现有安全恢复边界允许交接；不可重放已产生副作用的动作，不因优化而增加重试。`ScheduleRequestV1`、`WorkerConnectionRequestV2`、`WorkerRetryRequestV3` 等冻结 schema 和历史记录字段不得任意改写。本机摘要不是签名、质量证明或计费证据。

## 2. 七形态与决策

详细策略、任务例子、动态预算和控制档位见[七形态选择全总结](../../docs/BYO七形态选择全总结.md)。0.11.1 中 AI 是已选形态内的可选决策引擎，不是独立形态或额外 Auto 入口。旧 `auto` ID 仅用于迁移/协议兼容；Tiga 四形态、Dyna 三形态、Core 具体模型。

本地先过滤合格候选，再以封闭选项向决策模型提问。只接受实际提供的完整编号（或唯一合法组合的候选简写）、合法兼容 JSON；未知/歧义/重复字段、截断或意外工具调用拒绝。失败回退本地，不增加自动重试。决策使用自己的模型能力与合法思考配置，隔离主会话续接 ID；执行仍遵守用户硬锁、能力、协议、任务、形态、权限。耗时与用量归实际供应商，决策不作为执行质量学习证据。时间预算覆盖准入与请求，不保证所有阻塞传输有严格 OS 截止时间。

以 `cardinal/form_decision.py`、`cardinal/mode_router.py`、Tiga/Dyna `policy.json` 为准；不将旧的固定 128-token 方案或独立 AI Decision 选项描述当成现行实现。

## 3. 供应商、能力与专业工具

- BYOM 区分供应商、独立连接实例、区域、产品/计费身份、传输协议；不凭 Key 前缀推断权益或对未知产品猜测端点。不同凭据、地址、实例或协议不得复用发现缓存。已明确指定的自定义地址不擅自重定向。产品配置不等同商业账户验证。
- 能力抽屉区分目录、用户声明、协议能力和实测证据；能力未知不等于不支持，声明不等于认证。不因模型命名、历史成功或速度数据宣称原生能力、授权、质量或 Strong 晋级。编辑/导入不覆盖原始来源证据；保持现有诊断接口及审批边界。
- Format 目录只说明可识别类型，不等于解码或编辑支持。`read(mode=format)` 有界识别头部；`document` 复用 Crew 已有解析；`package` 有界读取安全 ZIP 成员，不落盘/执行；`media` 仅在具体协议、预算和授权支持时传输；`snapshot/stream` 按实际文本编码读取。详细支持以 `format_module/coverage.py`、`crew_document_read.py`、`package_read.py` 及工具 schema 为准。禁止自动执行宏、脚本、权重或下载依赖；明确转换信息损失。
- Tool Module 的专业模型独立资格和工具配置不得冒充主模型原生能力；未绑定可执行协议不能宣称已支持。付费和副作用服从 Crew 审批；现行工具协议、预算与映射以 `tool_layer/` 源码为准。

## 4. 记忆、记录及账户

- Crew 管理 Global/Bot 记忆范围、provider pin、存储与整合。BYO 只识别现有上下文帧、按授权暴露已投影的 MCP 记忆工具；隐私模式及宿主实际 schema 决定可用动作。不得以另一套索引、数据库、embedding worker 或 fallback 存储代替 Crew；不得将私有记忆帧发送至不允许的投影。
- 诊断日志有界保留，默认 Turn 500、RuntimeTrace 2000，并受实际行/字节限制；超大记录只保留截断元数据，不据此认定成功。活动、恢复中、失败/取消或副作用状态不确定的 Run 按原安全清理规则保护；凭据、用户配置、Gaia 审计不是普通循环日志。
- Turn、Provider Round、路由与 Durable Run 是不同层级。以实际回执为准；历史未归属和未上报字段不得补造，推理与缓存 Token 不重复相加。官方账单与本地保留统计分开；详见 [ACCOUNT_MODULE_110.md](ACCOUNT_MODULE_110.md)。决策上层归对话/决策，底层独立。
- 冷启动优化不绕过安装预检或运行实证；状态未知不可显示为已验证。页面可见才触发受控刷新，不增加启动扫描或后台 daemon。真实 Windows 耗时仍待验收。

## 5. Gaia × RSI 私有研究治理

V1/V2/SV/SSV 专属于 Gaia × RSI。保留现有 schema、冻结策略摘要、证据和历史；未经明确授权不改写策略或私有研究实现。观察、敏感性模拟、草案和独立评估不是模型质量或生产授权。没有可信宿主身份与批准绑定时，拒绝生产批准；未安装/未启用的私有插件不执行。原观察契约：只读保留 Turn 证据；候选最多两形态、Q/S/E 单项变化不超过 0.08、和为 1、绑定策略执行 SHA；G0 至少 8 个完整分数快照，G1 严格验证，完整重放与独立质量检验未证实，不得声称 G2/G3/P3 已完成。以本地私有 Gaia 的现行契约及测试为准，不把私有实现放入公开仓库。

## 6. 长期研发原则（保留原用户约束）

Cardinal System 是整个 BYO 的统一运行体系与哲学，ACP 是当前 Crew 接口，不是未来技术上限。BYO 独立维护，不以官方收编为目标。

### 核心研发原则（用户确定）

- 不与 Crew 重复。
- 不与其他 Harness 或已有项目重复。
- 不将当前 AI 模型的缺陷作为长期发展方向。
- 不将自定义模型接入作为核心竞争优势。
- 不局限于传统 Harness、LLM 或现有智能体架构。
- 不为了创新而创新，必须具有真实、独立的价值。
- 即使未来 AGI 诞生，系统仍然具有存在的必要性（设计目标，不是已证明的事实）。
- 保持核心精简，非核心能力模块化。

不重复是对新增独立价值的要求，不妨碍为兼容性实现必要协议或复用已有技术。Crew 的身份、授权、工作空间、网关、跨会话编排等所有权不变；不复制宿主服务、不绕过审批。保持原有 Tiga、Dyna、Gaia × RSI 独立研究，未经明确授权不重写其内部策略。BYOM 默认完整安装，继续解决实际模型选择问题；模块化面向独立维护、替换和演进，不以拆除 BYOM 或上游收编为目的。14 类能力是可选工具层，非通用模型不进入主模型运行池。

### 持续研究范围（每次相关研发时重新检查）

| 来源 | 内容 |
|---|---|
| OpenAI | 最新模型与智能系统研究 |
| Anthropic | 智能体及新型运行架构 |
| Google DeepMind | 新型计算范式、智能架构 |
| GitHub | 最新开源项目与实验性技术 |
| 学术论文 | 尚未工程化的新理论与机制 |
| 其他计算机科学领域 | 可能突破传统 Harness 范式的基础原理 |

跨学科范围包括操作系统、控制论、复杂系统、人工生命、分布式系统和新型计算架构。研究方向保持开放；不假定将来必须采用某一范式。本文件不启动后台搜索或自动下载，不授权自动代码变更。

### 新方向准入（工程执行规则）

新增核心机制前在调查记录中回答以下问题；没有证据则仅保留为研究假设，不能写入生产 Core：

1. 谁在什么真实场景有需求？如何复现问题？
2. 与当前 Crew 源码、公开能力及已有项目逐项对照，缺口在哪里？能直接复用就不再实现。
3. 假设模型已经具备高质量原生多模态、推理与自主执行，需求是否仍然成立？明确这个反事实并不等同预测 AGI。
4. 是否与宿主控制权冲突？是否必然依赖 LLM 文本或固定 Agent loop？如依赖，应说明适用边界。
5. 给出同等条件下可测的用户收益、最小实现和失败/退出条件。先独立实验、再决定是否进 Core；若原生能力覆盖，允许移除。

兼容性修复、减少耦合、修复安全边界不需要伪装成独创技术，但仍需回归和实机验收。研究不能代替真实运行证据；未经 Windows、宿主审批、Provider 和计费验证，不得将候选构建标为正式发布。RSI 原签名、晋级与运行边界继续有效。

## 7. 历史阶段与当前验收

旧版 RC2/RC3/RC5、0.6–0.11.0 的候选资料不再各自建立 Markdown。它们证明的是历史阶段的设计、修复或有限测试，不是当前稳定版证明。重要边界已合并到本文件、现行安装/架构文档与根 CHANGELOG；详细原文保留在整理前的完整压缩包中，非本版公开源码必需。

- 宿主：安装收据、当前运行指纹、ACP initialize/session/new 及宿主关联会话是独立证据；同一版本号不能代替指纹；预检通过不能代替实际运行。当前适配以 RC6 为基线，其他 Crew 版本必须重新预检。旧 RC2/3/5 测试结果不能充当 RC6 验收。
- 性能、拖拽/ZIP、安全适配、Conductor 所有权、上下文、Steering、资源归属与模块化的实现继续由现行代码和原测试保护。离线 Gaia A/B 研究仅模拟输入，不证明真实质量。
- 安装文档中的历史 `RC5_RUNTIME_FINGERPRINT_AND_ACCEPTANCE.md`、`STABLE_HOST_SEMANTIC_AND_HOT_UI_060.md`、分类文档中的 `CARDINAL_FORM_DECISION.md` 已合并至本文件；旧分类文档关于独立 AI Decision 的段落已被本版选型逻辑取代（安装资源原样保留以维持 Build ID）。
- 已知全量失败、Windows/商业 API/完整安全验收、LICENSE 与公开权利限制详见 [发布审计](../../CHANGELOG.md)。`release_approved=false`。文档整理不等于功能修复。


## 0.11.2 · Phase 25 开发收敛

- 第一阶段架构冻结；十四逻辑模块仍在五大分类内。Core 只管理实际资源生命周期，无状态 Model Identity、诊断及并行任务驱动不注册；管理/Format 操作直接使用已有准入。Crew 会话不创建影子 Team/Board；独立 ACP 兼容入口保留。
- Session、Task 和 Agent Harness 保留持久化、Steering、取消、恢复及并发资源边界。Worker 的 MCP 投影携带会话标识、工作目录、Gateway stub、挂载状态、精确拒绝身份及派生快照；新建/恢复均检查一致性。Bot App 与 Worker 权限独立，新增授权须新会话。Crew 按次裁决，BYO 不扩张权限。
- 已批准 MCP 工具在传输启动/重连时复验身份与 schema；严格 JSON 参数校验；显式工具冷启动复用共享 8 秒预算。Tool 专项池与主模型独立，Format 复用 Crew 解析器；两者可独立维护。
- Web Fetch 保留 URL 编码并验证重定向；Web Search 使用配置的多数据源、CJK 相关性、独立站点覆盖及日期提示，重复 URL 保留来源日期；不宣称来源真实性或真实检索质量已验证。
- Crew 原生 Memory 是唯一长期记忆管理中心。不复制 KAS 私有记忆；非空后端专用 builtin_tools、Shell/Write 细粒度和 App Worker 能力声明未放开。
- 旧阶段文档中的接口原型与局部测试记录由源码测试和 BUILD_INFO 的历史记录追溯；当前状态以 [0.11.2 审计](../../CHANGELOG.md) 为准。

### Resource admission

自动候选仅来自内置官方目录，非生成 GET 探测不得重定向、不得在模糊结果时保存。对内置专用套餐 Key 仅用户许可的测试/添加可进行最多 32 输出 Token 的推理验证；只在 401 时转下一套餐候选，403/429/不确定错误立即停止，不回退按量。接入路径与计费证据独立，模型协议受路径约束。受限套餐不能因目录成功而被视为拥有通用 Agent 使用权。详见 [Resource 审计](RESOURCE_PROVIDER_ACCOUNT_0112.md)。

## 2026-12-10 Resource 复审

2026-12-10 复审：禁止已退役端点经自定义路由绕回；账户管理独立授权按实际产品隔离，不能以 Key 前缀证明计费事实。

## AGI-Oriented Architecture · 2026-12-10

兼容现阶段 AI，面向持续发展的通用智能（AGI）。不以当前模型的认知、模态、上下文、规划或工具使用缺陷定义长期发展目标；阶段性的工程约束必须有明确的适用边界，不能变成永久能力上限。系统越能利用通用智能的原生能力，越不应强制引入额外的补偿性模型调用。

- Resource / Provider：统一供应商及当前官方产品入口，接入协议随智能演进；不以某个 API 形态定义智能。Model：按资源性质而非单项能力区分通用智能与专项工具；完整保留通用模型原生任务、输入输出模态及证据。Account：按实际授权和资源权益处理计费、额度，不假定未来永远按 Token 计费。
- Capability / Format：与模型是否能自行解析无关；提供受控、保真、标准化的读取、结构化信息交换、原始字节和交付路径。Tool：独立的专业服务、模型、软件和环境行动接口，提供可选能力延伸，不是通用智能必经的补偿管线；独立配置与宿主批准仍有效。
- Runtime / Decision：尊重通用智能原生规划与能力，七形态策略是可选的资源利用方式，不是 AGI 的认知上限；不因当前能力缺陷强制拆分、复核、调用专项模型。Management：记录证据和当前实现限制，不将未知等同于不支持。
- 能力声明、资源归属、当前传输执行资格、真实调用证据、宿主权限彼此独立。原生模态能力不等于已安装 codec 可以传输该模态；仍须经过部署、生命周期、账户权益、Crew 权限和预算约束。不可为追求开放而虚构协议支持或绕过授权。

本轮实现：明确的通用 Agent 声明与原生专项任务并存，即使目录未提供完整输出模态也保留；明确专项任务通过 Chat/Responses 等公共接口并不会变成通用 Agent。仅声明非文本输出的通用资源保留于 Resource 目录，但当前文本 ACP 执行与默认模型选择仍被阻止；管理界面显示当前 ACP 不可用。历史工具导出不再将这种通用资源误作专项模型。对旧配置中已持久化的否定分类不擅自改写，需重新发现或修订证据。专用工具配置、原始格式读写、已有权限及 Gaia 不改变。本轮未实现未来 AGI 原生协议或全部厂商实网适配；当前 Format codec 限制仍需真实协议验证后扩展。


## Phase 2C 当前契约（取代上文历史冻结状态）

`session/paid_intents.py` 的 PaidTurn 对象身份与 root Session 锁是本地付费意图唯一所有者；ChildPaidTurn 绑定 Task generation，锁序 root → task；关闭回合先撤销作用域再复位取消位。外部传输在锁外执行，已发请求不可撤回；64 是原有请求形状数量上限而非货币预算，未知结果不退还，本地防重复不能保证远端 exactly-once。持久化未知副作用仍通过现有 recovery admission 阻止自动恢复。任务组部分提交失败取消且等待已接纳任务退出。

MCP stdio 仅继承 `stdio_environment` 必要环境白名单与 ACP 显式每服务 env 字符串对；新增继承需求须在宿主配置中明确授权并投影。无关 Key、PYTHONPATH、NODE_OPTIONS、代理凭据不自动继承。Windows 键名大小写归一；真实 Windows 未验收。非沙箱，外部工具仍可能访问用户文件和系统资源；子进程输出不保证已脱敏。

资源执行前 ModelSpec.provider_id/model_id 必须匹配 ProviderSpec 和选定目录 ID；不能用其他连接的资源元数据执行。配置读取和目录探测的所有者独立于管理写入。Account 权益不是连接或能力声明。现有跨产品用途强制仍有缺口。

公开 SSV overlay 迁入治理所有者，保持签名、审批、有效期、摘要及权重应用语义；保留 Tiga、Dyna、Gaia 私有策略。

## Phase 3 — execution evidence and product scope

- Provider dispatch uncertainty is separate from visible output. An ambiguous transmitted request is not eligible for automatic retry, failover, replan or whole-turn replay. A rejection/unsent classification is limited to the implemented transport evidence; it is not billing proof.
- Main/relay provider rounds persist admission before invocation and settle only with response/rejection evidence. An unresolved round survives checkpoint rotation; receipt of a response also blocks whole-turn replay if the turn did not complete. This is not provider idempotency or exactly-once delivery. Auxiliary calls, tool-side-effect reconciliation and monetary authorization remain incomplete.
- Official interactive-only plan endpoints (Alibaba, Tencent, Kimi Code) require classified interactive execution; no generation-based product probing. Declared workload and key prefix are not entitlement proof. The specialist transport rejects unclassified calls to these endpoints.
- Preserve Phase 2 security, PaidTurn/Task generations and private research boundaries. No change to form strategy.

## Phase 3B — native resource connection and catalogue completeness

- MiMo native Responses is an optional protocol on the existing vendor entry, not a new supplier. It is stateless, uses binary reasoning, preserves native output history and rejects unsupported explicit tool-choice restrictions before dispatch. Chat remains the existing default.
- DeepSeek Responses is stateless; stale unsupported continuation/cache fields are not emitted. Native reasoning and search-history items remain intact; this is not a new server-side search feature.
- Cohere opaque `next_page_token` pagination follows the original origin. Numbered pagination fails on early termination; cursor and page walks are bounded. Automatic product selection only identifies a uniquely matching profile; the complete read must succeed before the catalogue is saved.
- Known MiMo plan/usage endpoints enforce credential-family separation and classified interactive execution. Personal credit projections reject contradictory values. A prefix, catalogue, or declared purpose does not prove entitlement; team credits and actual monetary budget remain unverified.
- Preserve Phase 2/3A safety, seven form strategies and Gaia private isolation. No vendor live acceptance, no new Crew seams, no complete auxiliary/tool durable reconciliation.

## Phase 3 concentrated engineering candidate

- Main runtime stops an admitted tool batch on an uncertain dispatched MCP/native specialist result; its durable unresolved batch prevents automatic whole-turn replay. This is not a claim that every tool failure is a confirmed effect, or that all external operations have durable receipts.
- Parent-run isolated child Provider requests use the existing run ledger with scoped auxiliary admissions, generation and lease checks. No cross-process exactly-once; detached/other auxiliary and child external tools remain incomplete.
- MCP structured result envelope and discovered outputSchema are checked using the existing local schema subset. Bounded validated audio can be staged alongside image results for explicitly audio-capable matching Gemini 3+ native function response paths, never generic text/base64 injection.
- GenerateContent native JSON Schema requests retain saved generation knobs, reject conflicts locally, and validate returned structured data. Known Aliyun standard workspace endpoints cannot receive plan-family credentials. Search source identity normalizes IDNA; provider-native paid search is not an ordinary read effect.
- Existing research strategies unchanged. No live commercial, full Crew, or live search acceptance; no actual billing or complete authorization propagation.

## 0.11.3 交付边界

沿用上文 Resource、账户、执行与模块契约。前端展示快照固定槽复用，按变更失效并仅在可见时同步；远程账户查询不新增后台周期请求。未新增供应商、账户后端协议或授权，RC8 接入保护保留。Crew RC9 仍需实际预检。当前验证见顶层 README 和 CHANGELOG。
