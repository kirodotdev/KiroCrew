# Kiro BYO Core 0.12.0 · Cardinal System

Build 见 `BUILD_INFO.json` · 开发候选 · Crew 最低 RC6 · 0.16.0-rc.1 离线适配 · ACP v1 · `release_approved=false`。仍须通过本机语义预检。

Core 负责 ACP/Host Bridge、组合与真实资源生命周期；Cardinal 五大逻辑分类、十四模块见 [分类](docs/CARDINAL_CLASSIFICATION_110.md) 和 [架构](docs/ARCHITECTURE.md)。BYOM / Format / Tool 是 Core 内可独立维护模块；Tiga / Dyna / Gaia 是三个平级可选策略插件。Crew 持有审批、身份、长期记忆和任务编排。

## 三模式、十一形态

Tiga（`sky/multi/power/glitter`，4）+ Dyna（`miracle/flash/strong`，3）+ Gaia（`V1/V2/SV/SSV`，4）= 十一形态。三个插件均为可选 JSON-only 策略包，版本统一 1.0.0；Gaia 1.0.0 不再是研究 / 自我进化 / 治理插件。Core 五类十四模块保持。V1→V2→SV→SSV 扩大协作策略和验证深度，不增加权限、也不保证每项任务的性能单调提升。

| Gaia 形态 | 工程特色 | 质量/速度/经济 | Agent/并行上限 |
|---|---|---|---|
| V1 | 现实与务实：可用能力、最小可靠闭环 | 0.44/0.26/0.30 | 2/1 |
| V2 | 互补与协调：能力匹配、信息交接 | 0.50/0.20/0.30 | 4/2 |
| SV | 统筹与实现：依赖、状态、验收 | 0.63/0.15/0.22 | 5/3 |
| SSV | 融合与共创：多方证据、合成、交付验证 | 0.76/0.09/0.15 | 6/4 |

十一形态具备独立的选模补充评分、AI 决策边界、推理与协作策略；原生能力优先且按需使用 Tool/Format/Crew。所有工具仍按 Crew 白名单、审批、沙箱和绑定检查执行。宿主已有编排时，不启动影子 Worker/Reviewer。轻任务不强制协作。用户指定专业工具、模型硬锁保持不变。

**商业套餐限制默认放开**：`provider_products.py` 的 `COMMERCIAL_SCOPE_ENFORCED = False` 时，非交互计划端点不再被拦截；设为 `True` 可恢复旧的非交互计划端点限制。认证、端点校验、配额准入与传输保护仍在各自层执行。

**每轮 token 硬上限默认 800 万**：`runtime/turn_token_budget.py` 的 `DEFAULT_HARD_LIMIT = 8_000_000`，作为跑飞兜底，可用 `turn_token_hard_limit` 偏好覆盖。

**显示名 = 调用 ID**：模型选择器显示名原样等于实际调用模型 ID；同名 / 归一化冲突以独立资源键或稳定派生 ID 区分，上游 wire model ID、供应商分组、配色、能力和计费独立不变。

旧 Gaia 的 RSI 私有执行器、研究 API、专用工具、动态策略覆盖、观测写入、研究界面与运行脚本已从本构建移除。历史记录中兼容字段保留为空或原有历史值，旧数据不会自动删除。安装 Core 0.12.0 后在模式页导入新 Gaia.zip；旧私有 Gaia ZIP 不兼容，新包只含 manifest.json 和 policy.json。

## 安装

导入 `Kiro_BYO_0.12.0-release.zip`，保留现有数据。BYOM、Format、Tool 已内置，不需要额外安装 ZIP。完成宿主源码预检、经所有者确认重新应用集成并重启，在 Crew 官方设置中选择 kiro-byo，开启新会话。失败时按 [安装与回滚](docs/INSTALLATION.md) 恢复。不运行独立 EXE，不清空配置。旧的独立 `kiro-byo ui` 命令已弃用，请改用 Crew 内的 `/kiro-byo` 管理页面；该命令仍可运行，仅提示弃用。

## 开发

公开仓库使用 `python repo.py check` / `python repo.py build`。Core 构建可执行 `python scripts/build_release.py --output-dir ./dist --skip-wheel`。三模式共同接受公共源代码门槛。维护规则及历史边界见 [工程契约](docs/ENGINEERING_CONTRACTS.md)，原 24 条不可变规则见 [ARCHITECTURE.md](docs/ARCHITECTURE.md)。

当前构建的验证证据以 `BUILD_INFO.json`、`integration/kiro_crew/current/compatibility.json` 及交付回执为准（Python/Node 专项、接缝数、JS 预检随构建漂移，不写死在文档）。安装产物按最终构建执行 Linux 离线冒烟；Windows 宿主、真实商业 API 与实网检索尚未全面验收。

## Resource 与运行边界

统一入口从现有 Product / Profile 目录推导官方候选：先只读发现，完整读取分页，同一产品优先默认可用区域；仅经用户点击测试或添加授权做短验证（可能消耗套餐额度）。仅明确 401 后切换下一个套餐候选；未知结果停止，不静默回退按量计费。

近期纯文本回合保留、压缩收益检查、原生续接指令、子任务上下文及执行回执已完善；不代表真实长程任务效果已验收。当前产品路径、协议与账户证据见 [Resource 审计](docs/RESOURCE_PROVIDER_ACCOUNT_0112.md)。

## 面向通用智能

兼容现阶段 AI，面向未来 AGI；不以当前 AI 的缺陷定义长期架构。Resource 管理通用智能及其原生能力，Format 和 Tool 是高保真信息交换与行动能力的延伸，不是强制补偿管线。当前 ACP 执行限制与资源归属分离。详见 [架构契约](docs/ARCHITECTURE.md)。
