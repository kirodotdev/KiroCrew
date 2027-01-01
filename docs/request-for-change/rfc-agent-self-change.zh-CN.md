---
title: Agent 自我改造：agent 在它所在的聊天里改它自己的 Kiro Crew
summary: "Accepted 2026-12-28 by maintainer bolichen97 in [the design sign-off on #61009](https://github.com/kirodotdev/KiroCrew/pull/61009#issuecomment-8137384658); nothing built. An agent changes its own Kiro Crew from the chat it is in, through a card the person presses in every mode, and restarts only when nothing else can load the change. Chinese version: [rfc-agent-self-change.zh-CN.md](rfc-agent-self-change.zh-CN.md). Plan: [plans/2026-12-28-agent-self-change.md](plans/2026-12-28-agent-self-change.md)."
status: accepted
author: bolichen97
created: 2026-12-28
last-audited: 2026-12-28
audited-at: cbd6216dcbb
doc-pr: 61009
implementation-prs: []
tracking-issues: [61005]
supersedes: []
superseded-by: []
---

# RFC：Agent 自我改造

英文版：[rfc-agent-self-change.md](rfc-agent-self-change.md)。两版内容一致，改一版必须同时改另一版。

## 概要

用户在一个聊天里说想给 Kiro Crew 加点或减点东西：一个应用、一个 MCP server、一个 skill、一个
hook、一个定时任务、一个 Bot、一项设置。这个聊天里的 agent 自己去找，然后在同一个聊天里出一张卡。
用户点一下，改动马上生效，agent 试一下，在同一个聊天里回话。用户不用打开设置页，不用跑命令，也不用
新开聊天。只有别无他法时才重启：这时同一张卡负责重启 Kiro Crew，所有东西回来时原样，手上的活接着干。

## 基本思路

1. **只有一个写入者。** 以后的会话要从中启动或要信任的文件（MCP 注册表、agent 配置、
   `config.json`、hook、定时任务、应用记录）只由 gateway 写。agent 自己从不写，它的沙箱把这些文件
   设为只读。正因如此，gateway 才能信任这些文件的内容，不用再问一遍。
2. **对 Kiro Crew 的每个改动都由人确认。** 改 Kiro Crew 本身永远是一张要人点的卡，任何审批模式下
   都一样。Trust 和 YOLO 只回答聊天里的工具调用，从不回答对 Kiro Crew 的改动。只有人提出的请求才能
   弹这种卡：自动化和无人值守的轮永远不改 Kiro Crew。
3. **改动落在提出的地方。** 点完之后改动就在发起的聊天里生效，不需要重启。实在躲不开重启时，同一下
   点击就重启 Kiro Crew；重启保住每个聊天、每项权限和每份在跑的工作，发起的聊天自己接着往下做。

## 用户看到的样子

例子：「帮我接上 GitHub，以后有人评论我的 PR 就告诉我。」

1. agent 搜应用 registry 和 MCP registry，用一句话说要加什么。
2. 聊天里出一张卡，写清楚改什么；如果是应用，还列出它要的每个 agent 工具和权限。用户点 **应用**。
3. 改动需要的登录（OAuth、令牌、密码）就是同一张卡上的一个输入框或按钮，点了弹出服务商的窗口，
   登录完成后卡自动变成完成状态。
4. 发起的聊天自己接着跑：agent 调一次新工具，确认能用，然后回话：「接好了，能读到你的 PR。」
5. 已应用的卡有 **撤销**。直接说「把刚才那个撤了」也行。
6. 在 Slack 或 Discord 里说，卡就是那个对话里一条带按钮的消息，不会把人支到网页上去。

## agent 能改什么

每个改动都是 change-card 目录（`change_card_catalog`）里一种有类型的改动。agent 只给出种类和参数；
预览、风险、应用步骤和撤销都由 gateway 推出来。

| 范围 | 种类 |
|---|---|
| MCP server | `mcp.server`、`mcp.install`、`mcp.toggle`、`mcp.add_custom`、`mcp.project_server`、`template.mcp_server` |
| agent 模板 | `template.update` |
| 设置 | `setting.change`（`_EDITABLE_CONFIG` 允许的键） |
| hook、定时任务、workflow | `hook.create`、`schedule.create`、`schedule.update`、`workflow.save`、`workflow.update` |
| Bot | `crewmate.*` |
| 连接、密钥 | `connection.connect`、`secret.save` |
| **应用（新）** | 从官方 registry 或 owner 加过的 registry 安装、更新、卸载、启用、停用。卡上列出应用的 agent 工具和授权；点一下就批准它们，和今天在应用页面上逐个批准是同一套 |
| **skill（新）** | 从 skill registry 安装一个 skill，删掉一个 |
| **插件（新）** | 把 Claude Code 或 Codex 插件导入成应用（即现有的 `kirocrew app import`） |
| **重启（新）** | 由 gateway 自己发起，agent 不能选（见[实在要重启时](#实在要重启时)） |

直接写 skill 文件保持现状：skill 在 `<data home>/skills/` 下，agent 可以写。

**任何种类都碰不到：** keystone 天花板（`security_policy.json`、`profiles/`、
`admission_policy.json`、`computer_use.json`）和 governance。它们的系统级封印不变。

## 聊天、conductor 和 Bot 用同一套机制

普通聊天、conductor 聊天和 Bot 的对话，提改动的方式完全一样：同一个种类目录、同一道准入检查、同一张
卡（在网页和频道里显示一致）、同一条"谁来点"的规则、同一个续跑轮、同一张重启卡。Bot 关于自己的请求
（它的模型、它的审批模式、它需要的能力）就是这个目录里的种类，没有单独的 Bot 通道；种类里写明改的是
哪个 Bot。conductor 的 worker 和 Bot 的 worker 属于自动化，通过管它们的那个聊天来提。

Bot 自己的工作（它的目标、里程碑和 check-in 节奏、它的笔记和记忆、它的名字和形象）不算对 Kiro Crew
的改动，保持它们现有的规则
（[2026-12-19](../decisions/2026-12-19-a-bot-applies-its-own-goal-changes-without-a-card-only-in-its-own-check-ins.md)、
`update_self`）。

## 谁能提，谁来点

**人提出的请求。** 只有人发的一轮才能弹卡，普通聊天、conductor 聊天、Bot 的对话都一样：在网页上由
owner 或 Shared Crew 队友发的，或在频道对话里由 owner 发的。频道账号和 Shared Crew 队友没有对应关系，
所以队友在网页上提。点完之后的续跑轮，以及重启后让发起聊天接着干的那一轮，延续的是同一个请求，所以它们也可以再弹
卡，卡照样等人点。

**自动化永远不行。** 其他所有轮都会被拒，工具结果告诉 agent 需要人来提：定时任务、loop、nudge 和
后台任务唤醒轮、workflow 步骤、子 agent、conductor 的 worker、webhook 和 MCP 事件轮、由应用或
Dashboard 卡片回复发起的轮，以及频道里不是 owner 的人发的消息。子 agent 或 worker 发现需要改什么，
结果回到人的聊天里，由那里的 agent 来提。Bot 的线程在不是用户发起的轮里（check-in、worker 汇报）
仍然能提今天就能提的卡：它自己工作的卡，以及只加 gateway 已经在跑的 server 的能力卡
（`member_self.OWN_GOAL_PROPOSALS` 和 `_gateway_servers_only`）；其他种类在那里也会被拒。这些卡照样等人点。

**不在本设计里。** agent 的普通工具不是改动卡，继续按
[2026-12-21](../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)
那张表走：用定时任务工具给自己排的任务、直接写 skill 文件、记忆，以及 Bot 的 `update_self`。

**谁来点。** 网页上是 owner 或 Shared Crew 队友，频道里是 owner。目录标为 `widen` 的改动（放松 agent 自己的护栏：沙箱、审批
模式、受信任的应用、registry、关掉一条拒绝规则）只有 owner 能点，是
`shared_crew/teammate_rules.py::OWNER_RULES` 里的一行。队友可以点重启卡，就像今天队友可以重启 Kiro Crew 一样。Trust、YOLO 和 Approve for me 从不替人点卡。
模型只会知道它的请求结果如何（已应用、在等人、被拒及原因），永远不会被告知聊天处于哪个模式
（[2026-12-27](../decisions/2026-12-27-yolo-and-trust-all-tools-change-approval-cards-only.md)）。

**在频道里。** Slack 和 Discord 把卡显示成带按钮的消息。OAuth 登录是一个打开服务商页面的按钮。
密钥的值永远不在频道里输入，那样会经过频道服务商：卡上给一个只有这一个输入框的页面。没有按钮的频道
给一个指向这张卡的链接。

**撤销。** 每张已应用的卡都提供撤销。今天没有撤销的种类（`offers_no_undo`：加 MCP server 的几种、
`connection.connect`、`schedule.update`、`workflow.*`、`trust.app`、新加的拒绝规则、`hook.create`）
补上撤销：做反向改动，如果那个东西在应用之后又被改过就拒绝。只有三种仍然没有：owner 操作，以及 Bot 的
记忆和 dashboard 页面，它们自己的页面可以恢复以前的版本。说「把刚才那个撤了」，agent 就弹出反向改动的卡。

## 不重启就生效

| 改了什么 | 在哪里生效 |
|---|---|
| skill | 马上：gateway 写入时清掉 skill 加载器的缓存 |
| 给发起聊天加的 MCP server | 在下面说的续跑轮里 |
| 给其他打开着的聊天加的 MCP server | 它们的下一轮 |
| 共享的 MCP server，或 Bot worker 上的 | 马上：运行中的 MCP gateway 守护进程就地接下新 server 的启动方式（`replace-targets`），其他 server 的调用照常进行。Bot 给守护进程已在服务的 server 再加一个启动方式时没法就地接下：这次保存会为整个网关重启共享 MCP server，预览会在按下之前说明 |
| 应用 | 马上：启用会启动它的后端；它的工具在续跑轮里进入发起的聊天 |
| hook、定时任务、workflow、Bot、模板 | 马上 |
| 设置 | 在实时监听器的重载里生效，除非它属于[需要重启的设置](#需要重启的设置) |

**续跑轮。** 点完之后，gateway 在发起的聊天里开一轮，带上结果。agent 用一下或检查一下新能力，把请求
做完。应用失败也是这样送到 agent：它撤销或修好自己起的头，用一句话告诉人原因。续跑轮不算人发的一轮，
所以只有人发的轮才能做的操作在里面会被拒，和 loop 唤醒一样；它和其他轮一样按聊天的模式走。如果点之前
发起的聊天已经关了，就不开这一轮，卡上记下结果。点"拒绝"不开这一轮：人就在那儿，下一轮会知道。Bot 的
对话对它自己的卡的每种回答，照旧用今天的唤醒方式。

## 实在要重启时

要重启才生效的设置、Kiro Crew 自身的升级、或 gateway 没法实时加载的改动，会让这张卡变成重启卡。

- **点一下就写入并重启。** 改动在人点的那一刻写入，然后重启 Kiro Crew。点之前什么都不写，所以崩溃或
  夜间更新都不会让它提前生效。
- **多个改动只重启一次。** gateway 同时最多只有一张待重启的卡。新来的要重启的改动并进这张卡；卡在每个
  发起的聊天里都显示，在任何一个里点都只重启一次。
- **点了马上重启。** 不等别的聊天，也不弹"还有工作在跑"的确认框，和夜间更新一样
  （[2026-12-13](../decisions/2026-12-13-the-overnight-restart-waits-for-nothing-and-resumes-every-chat.md)）。
  卡片本身列出重启会打断的聊天和定时任务，和那个确认框列的一样
  （[2026-11-24](../decisions/2026-11-24-the-restart-warning-names-the-work-it-would-cut.md)），
  用户点之前就能看到。
- **权限原样回来。** 每个聊天的模式、YOLO 的范围和计时、owner 的 Trust，本来就能撑过重启
  （[2026-12-15](../decisions/2026-12-15-every-permission-state-survives-a-restart-and-an-old-yolo-becomes-trust-on-all-chats.md)）。
  计划内的重启（这张卡、夜间更新）还会保住会话存在内存里的那些"是"：Trust 每会话一次的回答，以及模式对本会话 AWS
  账号和角色的确认。人对 AWS 账号和角色说的"是"照旧在重启时失效，和它的卡上写的一样（[2026-11-29](../decisions/2026-11-29-one-yes-for-an-aws-account-and-role-covers-every-chat-until-kiro-crew-restarts.md)）。保住的这些放在 gateway 签名的重启记录里，沙箱看不到这个记录。崩溃之后照旧丢掉。
- **在跑的工作回来。** 一轮跑到一半被切断的聊天会续跑（`restart_resume`），Bot 的对话和子 agent 也一样
  （`subagent_restart_resume`）。后台任务被重启杀掉的聊天会被叫醒，并被告知哪个任务断了
  （`interrupted_job_turns`），由 agent 决定要不要重跑。正在跑的定时任务这次会被打断，有提示，下个时间点
  照常跑。
- **发起的聊天接着干。** 弹卡时，agent 写下重启后要做什么（「先确认 X 生效，再继续 Y 和 Z」）。这段话
  放进同一份签名的重启记录。重启后 gateway 在每个发起的聊天里带着它的那段话开一轮，不管点的时候这个
  聊天有没有在跑。agent 检查改动，然后接着做。
- **人待在原地。** 页面显示 Kiro Crew 正在重启，并自己重连。之后卡片显示 **已重启** 和结果。在频道里，
  对话也是这样接着走。
- 这个重启对 Kiro Crew 的每种运行方式都有效：桌面应用托管的 gateway、服务管理器、终端，macOS、Linux
  和 Windows。做不到原地重启的地方，卡在点之前就说明。

## 需要重启的设置

1075 个设置里有 110 个标了 `restart=True`。逐个对照它的读取方，真正属于进程级的只有四个。其余的大多
改成实时生效，或者在点的那一刻只重启 Kiro Crew 的某一部分，而不是整个重启。仍有 37 个保留标记：三个只在
启动时读，34 个要弹重启卡，其中 30 个是暂时如此（见下面的列表）。

| 结论 | 个数 | 需要做什么 |
|---|---|---|
| 其实已经实时生效，标记过时了 | 3 | 去掉标记 |
| 改一点就能实时生效 | 33 | 在用的时候重新读，或加一个 applier，同时去掉标记：`config/live.py` 不允许在标了重启的路径下注册 applier |
| 只重启某一部分，不重启 Kiro Crew | 37 | 点的时候重启那一部分（见下表） |
| 只在启动时读 | 3 | 现在就保存，下次启动时用；不弹重启卡，卡上写明什么时候生效 |
| 要重启 Kiro Crew | 34 | 重启卡 |

**已经实时生效：** `agent.start_collect_timeout_secs`；`knowledge.extraction_effort`（池子重启时会重新读；
永不缩容的池子在它变化时也回收一次）；`whatsapp.db_path`（没有代码读它）。

**改一点就能实时生效：**
- agent：`admit_wait_secs`、`approval_mode`（读的地方多，又是安全设置：所有读取方一起改成读实时值）、
  `cold_start_concurrency`、`dangerously_skip_permissions`、`recovery_backoff_base_secs`、
  `recovery_backoff_max_secs`、`runtime_spawn_concurrency`、`session_start_concurrency`、
  `task_dispatch_window`。并发数调低时，对应的信号量要能缩小。
- `hooks.confirm_tools`、`mcp.honour_auto_approve`：变化时重建 agent 配置。
- `taskrunner.require_verification`、`taskrunner.test_command`：每次运行时重新读。
- dashboard：`idle_slot_sweep_days`、`restore_window_minutes`、`surface_channel_sessions`；`shared_crew` 这一段里除了监听端口以外的字段（`typing_idle_seconds` 和准入
  相关字段，其中大部分本来就每五秒刷新一次）；`tailscale.allowed_logins`、`tailscale.bind_refresh_chains`、
  `tailscale.enabled`、`tailscale.https_port`、`tailscale.pin_scope`、`tailscale.trust_identity`（tailnet
  信任放进一个容器里，整体替换）。
- `tunnel.relay_handle_email_domains`。
- mcp_gateway：`resource_subscriptions.enabled`、`resource_subscriptions.wake_window_secs`、
  `resource_subscriptions.wakes_per_day`、`event_subscriptions.enabled`。
- channel_servers：`servers`（它的 `apply_config` 已经只替换变了的 server）、`auto_event_subscriptions`、
  `auto_event_sessions`、`inboxes`。

**只重启某一部分：**

| 部分 | 设置 | 重启它会打断什么 |
|---|---|---|
| 每个聊天的代理（它的 Kiro Agent 引擎进程） | `agent.kas_api_key_first`、`kas_api_key_sign_in`、`kas_auth`、`kas_control_plane_endpoint`、`kas_endpoint`、`kas_machine_env_drop`、`kas_region`、`kas_token_path`、`kas_persist_mcp_sign_in`、`native_skill_projection` | 不打断正在跑的一轮：这一轮在原来的引擎上跑完。每个聊天的下一轮换到新的引擎进程上，和退出登录时换引擎的做法一样，并把聊天记录重放进去；新聊天、子代理和后台任务都用新进程 |
| 共享 MCP 服务器 | 其余所有 `mcp_gateway.*` 字段、`mcp.extra_path_dirs` | 正在跑的一轮对共享服务器的调用在短暂排空后以可重试的错误失败；每个聊天的 agent 进程重启（正在跑的那个等这一轮结束），并重新载入对话；资源订阅从存储里恢复；共享服务器只存在内存里的登录会丢 |
| 资源订阅 | `mcp_gateway.resource_subscriptions.event_service`、`resource_subscriptions.remote_enabled` | 不打断聊天：每个订阅重新连上，从存储里接着来；还在等唤醒窗口的更新会丢掉，下一条更新再唤醒聊天 |
| 定时任务工作池 | `cron.max_workers` | 什么都不打断：正在跑和排队的任务在旧池子里跑完；下一个任务在新大小的池子里开始 |

卡上写明这次点击会打断什么。只重启某一部分不需要重启卡。

**只在启动时读：** `dashboard.auto_open_browser`、`dashboard.cautious_boot`、`dashboard.restore_sessions`。

**要重启 Kiro Crew：** `dashboard.url`（主监听端口的绑定）、`agent.jail`（进程启动时就在沙箱里重新执行
自己）、`agent.task_store_journal_mode`（任务数据库打开时设定，而另一个存储也开着同一个文件）、`tunnel.relay_enabled`（组装平台上下文时就选定了隧道提供方，而且和安全有关）。Slack relay
传输方式下的 `channel_servers.servers` 也要等重启。

下面这 30 个暂时也要弹重启卡。实例管理器（`instances.enabled`、`instances.tunnel_base_port`）、11 个记忆
嵌入器字段（`memory.embed*`、`memory.ollama_*`；实时切换可能清掉存下的所有向量）、七个隧道和 relay 客户端
字段（`tunnel.enabled`、`name_mode`、`name_override`、`relay_lease_*`；和安全有关）、额外的监听端口
（`dashboard.entry_port`，启动时就读；以及 `shared_crew.ssm`、`ssm_port`、`tailnet_direct`、
`tailnet_direct_https_port`），还有 `dashboard.loop_stall_exit_after_secs`（看门狗的告警、呼叫宽限和退出
都从它算出来）。另外四个的读取方只在启动时起一次：`messaging.dm_scope`（会话键计数器）、`slack.transport`
（整个传输层）、`channel_servers.wakes`（它的持久存储）和 `channel_servers.webhook_inbox`（它等待中的行）。

**加共享 MCP server 而不重置聊天。** 现在重启 broker 能应用新的共享 server 集合，但会重置每个打开着的
聊天。守护进程的 `replace-targets` 帧已经能就地替换它在转发的 server 的启动方式；再加一个以同样方式接纳
新目标的帧，就能在不重启 broker 的情况下服务新共享的 server，或者 Bot worker 的 server。

## 这个设计改动的规则

四条决定条目记录这个设计，每条都引用 owner 的原话：

| 条目 | 替代 | 改动 |
|---|---|---|
| [2026-12-28](../decisions/2026-12-28-a-new-mcp-server-for-a-bot-loads-live-with-no-gateway-restart.md) | [2026-11-23](../decisions/2026-11-23-a-change-card-says-when-a-bots-new-mcp-server-needs-a-gateway-restart.md)、[2026-11-23](../decisions/2026-11-23-add-abilities-says-when-a-bots-new-mcp-server-needs-a-gateway-restart.md) | server 实时加载；不再提示需要重启 |
| [2026-12-28](../decisions/2026-12-28-pressing-an-app-card-approves-exactly-the-tools-it-lists.md) | [2026-12-20](../decisions/2026-12-20-a-pinned-apps-new-or-changed-agent-tools-wait-for-the-owners-approval.md)、[2026-12-03](../decisions/2026-12-03-an-apps-waiting-permissions-are-marked-on-its-library-tile-and-sidebar-row-and-approved-only-on-its-detail-page.md)，各一部分 | owner 对应用工具的逐个批准，也可以在聊天里的卡上给出，不必去应用的详情页 |
| [2026-12-28](../decisions/2026-12-28-a-planned-restart-keeps-a-sessions-yeses.md) | [2026-12-21](../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)、[2026-12-21](../decisions/2026-12-21-trust-or-yolo-confirms-an-aws-account-and-role-for-its-own-session.md)，各一部分 | 计划内的重启保住会话里的"是"，以及模式对 AWS 的确认 |
| [2026-12-28](../decisions/2026-12-28-every-change-to-kiro-crew-itself-is-a-card-a-person-presses-in-every-mode.md) | [2026-11-24](../decisions/2026-11-24-the-restart-warning-names-the-work-it-would-cut.md) 的一部分；写在 [2026-12-22](../decisions/2026-12-22-only-the-owner-adds-an-approval-card.md) 之下 | 这次加的卡种类（应用、skill、插件导入、重启），以及 Trust、YOLO 和 Approve for me 从不回答对 Kiro Crew 的改动。续跑轮是一种新的轮，从第一版起就按 2026-12-21 那张表走。重启卡自己列出会打断的工作，不再弹确认框 |

"agent 只能提、只有人点了才写"的规则
（[2026-11-20](../decisions/2026-11-20-agents-ask-before-changing-gateway-trusted-files.md)、
[2026-11-23](../decisions/2026-11-23-agents-ask-before-changing-kiro-cli-project-and-app-mcp-files.md)）
保持不变。Bot 在自己的 check-in 里改自己的目标
（[2026-12-19](../decisions/2026-12-19-a-bot-applies-its-own-goal-changes-without-a-card-only-in-its-own-check-ins.md)）
改的是 Bot 的工作，不是 Kiro Crew，也保持不变。

## 不做的事

- 让自动化或无人值守的轮改 Kiro Crew。
- 让 Trust、YOLO 或 Approve for me 替人回答对 Kiro Crew 的改动。
- 原生加载 Kiro Powers 和 agent 插件，这由
  [2026-11-07](../decisions/2026-11-07-installed-kiro-powers-are-listed-not-loaded-until-the-plugin-rulings.md)
  挂起。Claude Code 或 Codex 插件通过导入变成应用。
- 给 agent 一个 owner 凭证，或任何把 agent 当成 owner 的路由。
- 不重启就升级 Kiro Crew。
- 对 keystone 天花板、governance 或系统沙箱范围的任何改动。

## 反目标

即使功能能跑，出现下面任何一种情况，这个设计就算失败：

- Kiro Crew 没经过人点就变了，或者在一个没人提请求的轮里变了；
- 卡片把人支到别的页面、终端或新聊天（在频道里输入密钥用的单输入框页面除外）；
- 重启丢了一个聊天、一个在跑的轮、一项权限，或发起聊天手上的活。

## 考虑过的做法

| 做法 | 取舍 | 结论 |
|---|---|---|
| **每个改动都是一张人点的卡，就在发起的聊天里**（本设计） | 每个改动点一次，YOLO 下也一样；对 Kiro Crew 的每个改动都由人决定，自动化改不了它 | 采用 |
| 卡片跟着聊天模式走：Trust 和 YOLO 不用点直接应用 | 点得更少；但改 Kiro Crew 是人提出的事，应该由人确认，而且无人值守的轮会在没人看着时改 Kiro Crew | 不采用 |
| YOLO 下解开文件封印，让 agent 自己改 | 代码最少，最像 Claude Code；但沙箱在进程启动时就定了，改坏了 Kiro Crew 就起不来且没有撤销，而且 agent 一旦能写这些文件，gateway 就不能再信任它们 | 不采用 |
| YOLO 下给 agent 一个 owner 令牌 | 最灵活；但交出了每一个 owner 路由，包括沙箱和审批开关，也没法按种类限制 | 不采用 |

## 留给实现者的

- 新种类的名字和参数，以及它们的预览和撤销。
- MCP gateway 守护进程里哪一部分在运行中接纳新的启动目标，以及它怎样对待还没人批准过的启动。
- 让重启核查里每个设置变成实时生效、或只重启它的组件所需的改动。
- 每张卡、每句话的措辞，走 i18n 目录。
- 要更新的 spec：`memory-skills-hooks`、`mcp`、`config`、`app-kit-platform`、`messaging`、`session`、
  `shared-crew`。
- 四块并行上线，每块单独有用，谁也不等谁：聊天里的卡（谁能提谁能点、续跑轮、重启卡）；频道里的卡；
  应用、skill、插件种类和所有撤销；实时设置和 MCP 实时加载。每块都在真机上验证，至少 macOS 和 Linux，
  重启卡还要验 Windows。
