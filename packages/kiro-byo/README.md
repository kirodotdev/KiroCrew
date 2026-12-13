# Kiro BYO v0.12.0

**Goal:** Kiro BYO (Bring Your Own) -- a bring-your-own model execution engine that makes it easy to connect different models: different access modes (API, personal plans, team plans) and different providers, domestic and international.

KiroCrew is the chat shell; BYO is the engine inside it that talks to the models. It runs beside the official backends as a peer ACP Agent Harness.

## Why it matters

- Users are not locked to one backend or one provider: any model reachable by API or plan can serve a chat turn.
- One unified entry point covers providers domestic and international, so a team can mix them freely.

## Not a goal

- No auto-continuation / context compaction (design recorded; tracked separately).
- No provider-page redesign (deferred).
- No changes to existing code paths outside the new package.

## What changed (motivation -> approach -> change)

Motivation: connecting different models should not require forking the shell. Approach: a self-contained package that speaks ACP to the host, so it is a normal agent harness from the shell's point of view. Change: the engine's 877 files, containing the ACP dialogue layer, routing brain (Tiga/Dyna/Gaia), turn loop with tool/MCP support, provider layer (DeepSeek official, Bailian) with an encrypted credential store, a web settings UI (providers/models/tasks), five-language locales, tests, and docs.

This line carries the current v0.12.0 work: a UI module split (index.mjs 4332 -> 631 lines plus a shared layer and 8 page modules), background turns aligned with the AI form decision, a 32M per-turn spend backstop, credential subprocess timeouts, and invocation-ID model labels.

## Backwards compatibility

Compatible: pure addition; nothing in the existing tree is renamed or reworked. Removes nothing: no key, function or path is taken away.

## Tests

- The engine's own suite ships in tests/ (220+ files). Targeted runs: form decision + form scope 119 passed; form scope contract 81 passed; nav badge contract 3 passed; ui syntax check 10/10.
- Five-language locale audit passes (1986 keys per language, 0 missing); source-consistency check passes.

## Manual verification

The packaged build 0.12.0+e3436c7468102d01 runs on the owner's machine as the live harness; each area verified point by point in the installed copy.

## Screenshots

Settings UI screenshots are attached to the KiroCrew submission PR (kirodotdev/KiroCrew number 52004).

---

# Kiro BYO v0.12.0（中文）

**目标：** Kiro BYO（Bring Your Own）是一个自带模型接入引擎，方便接入不同的模型：不同的接入方式（API、个人 plan、团队 plan），不同的供应商（国内、国外）。

KiroCrew 是聊天的壳，BYO 是壳里接模型的芯。它与官方后端并列，作为平级的 ACP Agent Harness 运行。

## 为什么重要

- 用户不被单一后端或供应商绑住：API 或 plan 能到的模型都能接。
- 一个统一入口覆盖国内外供应商，团队可以自由混搭。

## 不做的事

- 不含自动续跑/上下文压缩（设计已留档，另行跟进）。
- 不含供应商页重设计（暂缓）。
- 不动新包之外的既有代码。

## 改了什么（动机 -> 方案 -> 改动）

动机：接不同模型不该要求改壳。方案：一个自包含的包，通过 ACP 和宿主对话，在壳看来就是普通的 Agent Harness。改动：引擎全部 877 个文件，含 ACP 对话层、路由脑（Tiga/Dyna/Gaia）、带工具/MCP 的回合循环、供应商层（DeepSeek 官方、百炼，凭据加密存储）、网页设置界面（供应商/模型/任务）、五语言文案、测试和文档。

这条线带着 v0.12.0 的全部工作：界面拆分（index.mjs 4332 -> 631 行 + 共用层 + 8 个页面模块）、后台回合对齐 AI 形态判定、每轮 32M 花费后备线、凭据子进程超时、模型卡显示调用 ID。

## 兼容性

Compatible：纯新增，现有代码不改名不重构。Removes nothing：不删任何键、函数或路径。

## 测试

- 引擎自带测试套件在 tests/（220+ 文件）。定向跑：形态判定 + 作用域 119 过；作用域契约 81 过；导航徽标 3 过；ui 语法检查 10/10。
- 五语言审计通过（每语言 1986 键，0 缺失）；源码一致性检查通过。

## 人工验证

打包版本 0.12.0+e3436c7468102d01 已安装在作者机器上作为在用引擎，逐项核验（界面拆分、形态判定、花费后备线、凭据超时、标签、文档）。

## 截图

BYO 设置界面的截图在 KiroCrew 提交 PR（kirodotdev/KiroCrew number 52004）里。
