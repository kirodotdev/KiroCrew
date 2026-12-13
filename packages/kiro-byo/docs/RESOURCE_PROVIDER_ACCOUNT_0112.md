# Resource · Provider / Model / Account 统一接入（0.11.2）

2026-12-11：统一自动接入修复。保留 Cardinal System 与独立研究边界。下方逐项审计表为 12-10 的历史记录，并非当前完整协议清单。

## 契约

- Provider 使用现有 Platform → Product → Profile；用户只选供应商并输入凭据。同一供应商的地区、按量、套餐都在内部目录。两个历史 preset 别名仅用于迁移，不增加入口。高级设置可显式覆盖 Base URL。
- 统一入口从现有 Product / Profile 目录推导官方候选：先只读发现，完整读取分页，同一产品优先默认可用区域；仅经用户点击测试或添加授权，在已核对官方契约的百炼、小米、腾讯套餐上做短验证（可能消耗套餐额度）。仅明确 401 后切换下一个套餐候选；未知结果停止，不静默回退按量计费。测试成功可短时复用验证证据。 内置候选最多四路并发，单次五秒；共享产品身份不等于套餐权益。不同计费产品同时匹配且无法判明时停止，专属 Workspace、自定义端点或独立云认证仍须明确配置。仅测试模型标记 inference-response 证据，其余快照未验证。
- Model 按接入路径约束协议，而不是仅凭模型名称；百炼 Coding Plan 不启用 Responses。已有模型能力、原生适配、部署标识仍须以当前连接为准。
- Account 按实际官方连接路径和产品定位查询策略，管理授权必须匹配产品及实例；`connection_entitlement` 是路径属性，`billing_evidence` 独立标记账户事实是否来自响应；不将前缀、空余额、HTTP 错误视为有效订阅。兼容查询保留来源标识，团队/云账单仍走原有授权机制。账户 UI 分开展示路径与计费证据；未知值不补零。团队前缀只作为候选提示，不作为已证实计费类型。
- 供应商目录并不授予执行权限。供应商只许可交互编码或指定客户端的产品，不能据此用于通用无人值守 Crew Worker；本轮尚未完成跨 Harness 的用途约束强制执行，使用者必须遵守供应商条款。

## 公开入口逐项审计（19 项）

以 2026-12-10 官方资料与当前源码分别核对。以下“已有”仅指代码路径存在，不是实网通过。“待”不是已实现。

| 供应商 | Provider / Model | Account | 官方资料入口 |
|---|---|---|---|
| DeepSeek | 官方 Chat 已接入；Responses 最新接口需专项适配验证 | 官方余额已接入；非账户推断 | [官方资料](https://api-docs.deepseek.com/) |
| Moonshot / Kimi | 普通 API CN/国际、Kimi Code Chat 已有；K3 Responses 待新增 | 普通余额；Code 用量兼容查询未实网验证，独立会员权益不可推断 | [官方资料](https://platform.moonshot.cn/docs/) |
| Xiaomi MiMo | 普通 API、Token Plan 多区域；移除退役 V2.5 文本模型规则；Responses/Messages 新协议未完整适配 | 普通余额、个人额度与报告已有；团队前缀只作提示，团队实测待支持 | [官方资料](https://mimo.mi.com/) |
| Alibaba / Qwen | 普通 CN/国际/US/HK、Token Plan 与 Coding Plan CN/国际；两产品均仍有效；套餐验证已实现，团队专属 URL 和 Anthropic 兼容待完整适配 | 个人/团队管理授权分离；Coding 额度未确认；不得自动以按量替代订阅 | [官方资料](https://www.alibabacloud.com/help/en/model-studio/base-url) |
| Zhipu / GLM | 普通 API 与 Coding Plan CN/国际已有；最新原生能力需验证 | 兼容额度与团队组织授权；未实网验证 | [官方资料](https://zcode.z.ai/en/docs/configuration) |
| Volcengine / Ark | 普通 API、Coding Plan、Agent Plan；Responses 已有；共享 Key 不证明计费意图 | 独立签名管理授权；阻止普通 API 跨产品查询套餐管理；真实席位/用量待验 | [官方资料](https://www.volcengine.com/docs/82379) |
| Tencent / Hunyuan | 普通 API、TokenHub 套餐专用 Key；Responses 的产品限制须验证 | 签名管理；普通 API 不串查套餐管理；国际额度待验 | [官方资料](https://cloud.tencent.com/document/product/1729) |
| Baidu / Qianfan | 普通 Responses；当前 Token Plan 个人 Chat 修复官方路径分类；旧 Coding Plan 从目录删除并阻止调用；企业专属端点待官方契约及实现 | 独立管理授权；旧产品不查询；Token Plan 个人/企业实际额度接口待接入 | [官方资料](https://cloud.baidu.com/doc/qianfan/index.html) |
| MiniMax | 当前 M Plan 产品名称；保留有效存量订阅的稳定内部 ID；现有推理协议待 M3 实测 | 官方 /v1/token_plan/remains 额度契约仍有效；不据 Key 猜具体套餐 | [官方资料](https://platform.minimax.io/docs) |
| StepFun | 普通 API CN/国际；最新 Step Plan 订阅第三方授权未确认 | 中国区兼容余额；订阅额度及国际账户待确认 | [官方资料](https://platform.stepfun.com/) |
| OpenAI | Responses / Chat；禁止借用 ChatGPT/Codex 私有 OAuth | 组织用量/成本已接入；订阅权益不由 API Key 推断 | [官方资料](https://platform.openai.com/docs/api-reference/usage) |
| Anthropic | Messages 当前官方协议，保留；订阅 OAuth 不冒用 | 已有新版 /v1/organizations/analytics/{usage,cost}；不恢复 legacy API | [官方资料](https://platform.claude.com/docs/) |
| AWS Bedrock | Converse + bearer API Key 已有；Responses、Messages、SigV4 推理未完整支持 | 独立云账单授权；不把管理签名当推理能力 | [官方资料](https://docs.aws.amazon.com/bedrock/latest/userguide/what-is-bedrock.html) |
| Google / Gemini | Gemini API 已有；Interactions 待适配；Ultra 12 月 9 日第三方试点不含 BYO | API 赠送额度与 OAuth 订阅额度不同；Cloud 授权独立 | [官方资料](https://ai.google.dev/gemini-api/docs/interactions) |
| xAI / Grok | Chat/Responses；不自动切换定价地区 | 已有团队管理授权；普通 Key 不证明 SuperGrok 订阅 | [官方资料](https://docs.x.ai/) |
| Mistral | Chat 已有；新 Responses 待完整适配 | 已有管理 spend-limit 查询；推理 Key 不证明余额 | [官方资料](https://docs.mistral.ai/) |
| Cohere | v2 Chat 等现有原生接口；模型能力需实测 | 试用/生产额度不可由 Key 形态推断 | [官方资料](https://docs.cohere.com/) |
| Groq | Chat 已有；Responses 能力范围待专项验证 | 限速不等于余额；管理账单待确认 | [官方资料](https://console.groq.com/docs/overview) |
| Custom | 用户明确指定地址；不自动跨厂商转发凭据 | 仅既有白名单兼容接口，其他未知 | 用户指定 |

## 本轮实际代码与迁移政策

- 千帆旧 `/v2/coding` 不再出现在产品目录，旧连接在添加、运行和账户查询时明确拒绝，不静默转换计费产品。当前 Token Plan 的 Chat 路径不再因传输协议不同而被排除在官方端点之外。尚未验证企业端点和真实套餐凭据。
- 小米精确退役文本模型规则清理；独立语音、音频等专业模型不作为 Resource 主模型，专项接入归 Tool Module；通用模型原生音频能力不受此限制。团队 Key 前缀不能作为真实团队计费证据。
- MiniMax 改为当前 M Plan 显示名称；稳定内部 ID 不等于旧产品新购入口。仍有效的存量续费权益不擅自取消。
- 百炼新增香港普通 API 官方路径。北京国内端点及新加坡国际端点都仍有官方文档支持；不删除仍合法的 Coding Plan。团队专属 Base URL 可能需要控制台提供，不能由 Key 猜测。最新 FAQ 限制 Coding Plan 用于交互式 AI 编程，不得用于通用自动后台任务。既有探测代码不代表已完成用途约束。
- 官方资料明确仍支持的 Chat、Messages、Converse 等不因出现新协议就删除；已经停止新购/续费并迁移的产品不作为新接入路径。

## 最新资料补充

- 百炼 [Base URL](https://www.alibabacloud.com/help/en/model-studio/base-url)、[12 月 9 日 API Key 文档](https://www.alibabacloud.com/help/en/model-studio/get-api-key)、[Coding Plan FAQ](https://www.alibabacloud.com/help/en/model-studio/coding-plan-faq)、[个人版](https://www.alibabacloud.com/help/en/model-studio/token-plan-personal-overview)、[团队版](https://www.alibabacloud.com/help/en/model-studio/token-plan-team-overview)。
- Google Interactions 与 Ultra 试点属于不同接入契约；BYO 不能复制其他客户端的 OAuth 身份。

## 验证与阻塞

本轮专项 Python 196 passed / 21 subtests，Account UI 53 passed，五语言、静态分层与依赖检查通过。未执行完整全量回归、Windows/Crew Gateway 实机及全部商业凭据实网验收。新协议/商业产品覆盖和 Harness 用途约束仍有未实现项。`release_approved=false`；不能称为全部最新协议适配完成。

## AGI-Oriented Architecture · 2026-12-10

兼容现阶段 AI，面向持续发展的通用智能（AGI）。不以当前模型的认知、模态、上下文、规划或工具使用缺陷定义长期发展目标；阶段性的工程约束必须有明确的适用边界，不能变成永久能力上限。系统越能利用通用智能的原生能力，越不应强制引入额外的补偿性模型调用。

- Resource / Provider：统一供应商及当前官方产品入口，接入协议随智能演进；不以某个 API 形态定义智能。Model：按资源性质而非单项能力区分通用智能与专项工具；完整保留通用模型原生任务、输入输出模态及证据。Account：按实际授权和资源权益处理计费、额度，不假定未来永远按 Token 计费。
- Capability / Format：与模型是否能自行解析无关；提供受控、保真、标准化的读取、结构化信息交换、原始字节和交付路径。Tool：独立的专业服务、模型、软件和环境行动接口，提供可选能力延伸，不是通用智能必经的补偿管线；独立配置与宿主批准仍有效。
- Runtime / Decision：尊重通用智能原生规划与能力，十一形态策略是可选的资源利用方式，不是 AGI 的认知上限；不因当前能力缺陷强制拆分、复核、调用专项模型。Management：记录证据和当前实现限制，不将未知等同于不支持。
- 能力声明、资源归属、当前传输执行资格、真实调用证据、宿主权限彼此独立。原生模态能力不等于已安装 codec 可以传输该模态；仍须经过部署、生命周期、账户权益、Crew 权限和预算约束。不可为追求开放而虚构协议支持或绕过授权。

本轮实现：明确的通用 Agent 声明与原生专项任务并存，即使目录未提供完整输出模态也保留；明确专项任务通过 Chat/Responses 等公共接口并不会变成通用 Agent。仅声明非文本输出的通用资源保留于 Resource 目录，但当前文本 ACP 执行与默认模型选择仍被阻止；管理界面显示当前 ACP 不可用。历史工具导出不再将这种通用资源误作专项模型。对旧配置中已持久化的否定分类不擅自改写，需重新发现或修订证据。专用工具配置、原始格式读写、已有权限及 Gaia 不改变。本轮未实现未来 AGI 原生协议或全部厂商实网适配；当前 Format codec 限制仍需真实协议验证后扩展。


## Phase 2C 补充

`config.find_provider_row` 持有只读配置查找；`models/model_catalog_inspection.py` 持有目录探测和描述，管理写入依赖它而不是反向依赖。`providers/registry.py` 在原生执行前拒绝不匹配 provider_id / catalog model_id 的 ModelSpec，不将部署目标与目录身份混同。此不变量不是新账户授权或商业产品证明，不猜权益、不隐式转换按量；真实用途强制、协议覆盖和完整多模态交换待后续。

## 0.11.3 交付边界

沿用上文 Resource、账户、执行与模块契约。前端展示快照固定槽复用，按变更失效并仅在可见时同步；远程账户查询不新增后台周期请求。未新增供应商、账户后端协议或授权，RC8 接入保护保留。Crew RC9 仍需实际预检。当前验证见顶层 README 和 CHANGELOG。


账户列表仅显示可直接使用当前 API Key 查询的供应商，阿里云等不支持者不进入账户列表（不影响模型调用和配置）；查询失败及零余额仍显示。模型目录/能力抽屉按需读取公开 models.dev 产品目录，匹配官方端点和精确模型 ID；SDK 型官方按量接口可按明确供应商家族匹配。公开参考只填未知展示字段，不能改变运行时能力、手动声明、推理设置或计费；少量带日期的公开资料快照用于离线回退。未匹配或网络失败保留未知。无新增周期请求或依赖。


## 0.11.5 · 执行契约热修复

- Runtime：Crew 已确认的 dashboard、thread、cli 前台 lead 使用既有 interactive_agent 分类；后台、未确认、Worker、侧边会话仍不得借用套餐权限。
- Decision：套餐形态裁判执行前跳过并保留本地选择；套餐 lead 的未获授权可选 Worker / Reviewer 不派发，不换按量连接。明确允许的非套餐资源维持原规则。
- Crew 辅助：标题、状态卡、文件夹建议等已识别可选任务在商业准入不满足时返回无建议；其他任务明确拒绝。
- Resource / Model：模型发现时，精确官方端点和模型 ID 匹配的公开在线/缓存目录可补充未知基础能力并记录来源；已有声明、冲突、手动配置和部署别名不被覆盖。离线参考快照仅供展示，刷新失败保留未知。

不新增模块、依赖或后台周期请求。未验证真实套餐、Windows RC9 宿主和在线目录完整性，仍为开发候选。
