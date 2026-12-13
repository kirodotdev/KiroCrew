# Kiro BYO — 工程规则

**规则：** Crew 始终拥有身份、工具权限与编排所有权；BYO 必须遵守现有 24 条不可变规则、先失败后通过的回归和统一验收，未经 Windows 实机证据不得发布（`release_approved=false`）。完整细则见 [架构与工程规则](docs/ARCHITECTURE.md)、[安装和验收](docs/INSTALLATION.md)、[研发与维护契约](docs/ENGINEERING_CONTRACTS.md)。

**形态与策略：** 三个平级的可选 JSON-only 策略插件，版本统一 1.0.0，合计十一形态——Tiga（`sky/multi/power/glitter`）、Dyna（`miracle/flash/strong`）、Gaia（`V1/V2/SV/SSV`）。Gaia 1.0.0 不再是研究 / 自我进化 / 治理插件，RSI 私有执行已移除；Core 不内置形态策略，也不因策略意图绕过权限审批。Cardinal 组件命名及接口兼容规则见 [统一架构](docs/ARCHITECTURE.md)。

**长期研发约束：** 遵循 [核心研发原则](docs/ENGINEERING_CONTRACTS.md)。新增核心方向先证明真实需求、已有项目差异、AGI 反事实及 Crew 所有权边界；研究和生产实现分离。
