# Kiro BYO 已知问题与限制

更新日期：2026-12-14。本文如实记录 Kiro BYO 当前两个主要已知问题。每条结论都对照过真实源码或留档核实；核实不了的地方明确标注"未核实"，不猜测。

---

## 问题一：长任务跑到一半会断，要用户手动继续

### 现状（已对照源码核实）

1. **每轮请求预算到顶就停。** BYO 对每个用户回合（一次 `session/prompt`）设两道预算：
   - `MAX_PROVIDER_ROUNDS = 64`（每轮最多 64 次模型请求）；
   - `MAX_TOOL_CALLS = 256`（每轮最多 256 次工具调用）。

   位置：`Core/src/kiro_byo/runtime/turn_loop_types.py:21-22`。

2. **到顶后回合终止。** 任一预算用尽即抛 `TurnRequestLimitExceeded`（`category = "request_budget"`，`turn_loop_types.py:17-18`），由 `runtime/provider_loop_terminal.py:394-395` 映射为 ACP 终止信号 **`stopReason: "max_turn_requests"`** 交还宿主。token 硬限到顶走同一条终止路径（`runtime/turn_runner.py:1314-1318`）。

3. **宿主侧不自动重试。** KiroCrew 收到 `max_turn_requests` 后把该轮判为失败且不自动重试，提示用户手动"继续"。用户体感：任务跑到一半停下，要再点一次或再发一条消息。

4. **BYO 目前没有"同一 prompt 内自动压缩 + 自动续段"。** 现有的上下文压缩（`_kiro/session/compact`）只能由宿主或用户手动触发，无阈值、无自动；撞到上限也没有自动开新段续跑的机制。

### 每轮 token 硬上限：32,000,000（32M）

位置：`Core/src/kiro_byo/runtime/turn_token_budget.py:16-17`。

| 阈值 | 当前值 | 到达后的行为 |
|---|---|---|
| 软限 `DEFAULT_SOFT_LIMIT` | 256,000 | 向模型注入一次收敛提示（`turn_token_budget.py:97-104`），不打断 |
| 硬限 `DEFAULT_HARD_LIMIT` | **32,000,000** | 直接终止该回合（`turn_runner.py:1314-1318`） |

定位：**防失控后备线，不是工作预算。** 它防止一个回合无限制烧 token，正常任务不应触碰。可在 `config.json` 的 `preferences` 里用 `turn_token_soft_limit` / `turn_token_hard_limit` 调整；显式设 `null`、`0` 或负数则关闭对应阈值（`turn_token_budget.py:24-38`）。

### 影响

- 长任务（大范围重构、多文件改动、长链路研究）经常在 64 轮请求内跑不完，到顶即断在半路，用户要手动发"继续"，每续一次算新一轮。
- 撞 32M 硬线时回合直接终止——这是最后防线，属于预期行为。

### 已有缓解

- **步数上限源头可见、可调。** Crew 提示里的"每轮步数上限"源头就是 BYO 自己的 `MAX_PROVIDER_ROUNDS` / `MAX_TOOL_CALLS` 常量，不是宿主强加的黑箱；需要时可调高。
- **32M 后备线。** token 硬刹此前为 8M，已提到 32M，减少误伤。
- **软限收敛提示。** 256k 起提前提示模型收敛，降低撞硬线概率。

### 计划方向（已留档，未实施）

可行性结论与完整设计已留档（`D:\APP\KiroCrewData\scratch\auto_continue_design.md`，2026-12-14，按用户指示暂缓实现）：

1. **同 prompt 内自动续段**：撞 `MAX_PROVIDER_ROUNDS` / `MAX_TOOL_CALLS` 时在同一 `session/prompt` 内开新段继续跑，而不是终止发 `max_turn_requests`；32M token 硬线保持硬停不续（成本护栏）。
2. **自动压缩阈值**（默认 80%）+ 压缩后自动继续，不再中断。
3. **429 指数退避原地重试**，只对未流出文本的轮次重试。
4. **接近上限提示**，提前告知上下文占用。

协议天花板（为什么不能全自动）：ACP 协议没有 server 主动发起 prompt 的通道，真正的"跨轮自动续跑"必须由 KiroCrew 宿主发下一条 prompt，BYO 无法自己发起；同 prompt 内续段也受宿主 4 小时回合超时约束。到顶仍会以 `max_turn_requests` 交还宿主。

行业对照（`D:\APP\KiroCrewData\scratch\agent_limit_practices.md`，2026-12 调研）：OpenAI Codex 用阈值提醒（`rollout_budget` 到提醒线提醒而非掐断）；Anthropic Claude Code 用 `autoContinueAtUsageLimit` 自动等待并续跑被打断的任务，接近上限时自动压缩并继续；Kiro 官方默认 80% 阈值自动压缩、压缩后无中断继续。业界普遍不设每轮累计 token 硬墙。Cursor 与 Gemini CLI 的官方文档未查到（Cursor 文档已并入 Grok Build 文档站），如实标注，不猜测。

---

## 问题二：Crew 对话框的引导和排队没做好

### 现状（已对照源码核实）

1. **steer / 追加消息排在正在跑的回合后面。** 回合进行中用户发的消息进入队列（`Core/src/kiro_byo/acp/acp_client_requests.py:131` `_queue_steer` → `session/steering.py` 的 `queue_steer`），要等当前 provider 轮次间隙才注入模型转录。注入回执 `steering_injected` 只代表消息已插入转录，不代表模型已执行完该纠正（`acp_client_requests.py:144-147` 注释原文）。回合忙时其他追加消息只能排队或等回合结束（`acp/acp_collaboration_dispatch.py:108`："session is busy; queue a message or wait for the parent turn"）。用户体感：发了话要干等，或者被要求手动继续。

2. **引导文案不足，按钮跳不到该去的地方。** Overview 页"③ 启用 Agent Harness"步骤的按钮只跳 BYO 自己的集成页（`Core/ui/overview_page.mjs:179` `onNavigate('integration')`，落到 BYO 设置页的 Crew 小节，`Core/ui/index.mjs:555`），**跳不到 KiroCrew 宿主的"代理运行框架（Agent Harness）"设置页**。文案只有一句提示："Select kiro-byo in Crew's Agent Harness settings."（`locales/en.json` 键 `setup.harness_select`），用户要自己找到宿主设置在哪。

3. **SDK 没有宿主导航能力。** BYO 的 Crew 面板 UI 从 CrewSdk 只用到 `useTheme`（`Core/ui/index.mjs:21`）；整个集成代码里没有任何宿主设置页导航调用。即按钮无法直达宿主设置页是 SDK 能力限制，不是漏写。（SDK 完整能力清单以 KiroCrew 宿主发布为准，BYO 侧无法核实其全部接口，此点如实标注。）

### 影响

- 新用户按三步引导配置（Provider、Integration、Agent Harness）时，第三步按钮跳不到宿主设置页，容易卡住。
- 对话中途发消息、做纠正都要排队等回合结束，与问题一叠加后，整体体验就是"断续"。

### 计划方向（未实施）

- 引导文案补全：写明宿主设置的完整路径（KiroCrew Settings → Agent Harness → kiro-byo），或提供可复制的操作指引；一键直达需要宿主导航能力或宿主侧改动。
- 排队可视化：在对话框明确显示"消息已排队，将在当前回合结束后处理"，并提供"打断并立即处理"的选择。

---

## 相关留档

- `D:\APP\KiroCrewData\scratch\auto_continue_design.md`：自动续跑可行性结论与"同 prompt 内自动续段"设计（已暂停未实现）。
- `D:\APP\KiroCrewData\scratch\agent_limit_practices.md`：OpenAI / Anthropic / Google / Cursor / xAI / Kiro 六家每轮限制与自动续跑实践对照。
