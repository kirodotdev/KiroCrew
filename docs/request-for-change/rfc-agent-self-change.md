---
title: Agent self-change — an agent changes its own Kiro Crew from the chat it is in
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

# RFC: Agent self-change

Chinese version: [rfc-agent-self-change.zh-CN.md](rfc-agent-self-change.zh-CN.md).
The two versions say the same thing; a change to one lands in both.

## Summary

A person asks, in a chat, for Kiro Crew to gain or lose something: an app, an MCP
server, a skill, a hook, a schedule, a Bot, a setting. The agent in that chat finds
it and shows one card in the same chat. The person presses it; the change takes
effect at once, and the agent tries it and reports back in the same chat. The person
never opens the settings page, never runs a command, and does not start a new chat.
A restart happens only when nothing else can make the change take effect. Then the
card restarts Kiro Crew, everything comes back as it was, and the work carries on.

## Founding ideas

1. **One writer.** The gateway writes every file a later session launches from or
   trusts: the MCP registries, agent specs, `config.json`, hooks, schedules, app
   records. The agent never writes them itself, and its sandbox keeps them read-only.
   That is why the gateway can trust what they hold without asking again.
2. **The person confirms every change to Kiro Crew.** A change to Kiro Crew itself is
   always a card the person presses, in every approval mode. Trust and YOLO answer a
   chat's tool calls; they never answer a change to Kiro Crew. Only a request a person
   made can raise such a card: automation and unattended turns never change Kiro Crew.
3. **The change lands where it was asked.** It takes effect in the asking chat, right
   after the press, without a restart. When a restart cannot be avoided, the same
   press restarts Kiro Crew; the restart keeps every chat, every permission and every
   piece of running work, and the asking chat continues on its own.

## What the person sees

Example: "Connect GitHub, and tell me when someone comments on my pull requests."

1. The agent searches the app registry and the MCP registry and says in one line
   what it will add.
2. A card appears in the chat. It shows what changes and, for an app, every agent
   tool and permission the app asks for. The person presses **Apply**, which approves
   the agent tools and installs the app, and the install approves the permissions an
   install always approves; a permission an install never approves (a connection
   call, the browser, a Bot) is approved on the app's page, and an app that asks to
   approve tool calls in chats gets no card.
3. A sign-in the change needs (OAuth, a token, a password) is a field or a button on
   the same card. It opens the provider's window, and the card turns done when the
   sign-in completes.
4. The asking chat continues by itself: the agent calls the new tool once, checks it
   works, and reports: "Connected. I can read your pull requests."
5. An applied card has **Undo**. Saying "undo that" works too.
6. In Slack or Discord the card is a message with buttons in that conversation.
   Nobody is sent to the dashboard.

## What an agent can change

Every change is a typed change kind from the change-card catalog
(`change_card_catalog`). The agent names the kind and its parameters; the gateway
derives the preview, the risk, the apply plan and the undo.

| Area | Kinds |
|---|---|
| MCP servers | `mcp.server`, `mcp.install`, `mcp.toggle`, `mcp.add_custom`, `mcp.project_server`, `template.mcp_server` |
| Agent templates | `template.update` |
| Settings | `setting.change` (the keys `_EDITABLE_CONFIG` allows) |
| Hooks, schedules, workflows | `hook.create`, `schedule.create`, `schedule.update`, `workflow.save`, `workflow.update` |
| Bots | `crewmate.*` |
| Connections, secrets | `connection.connect`, `secret.save` |
| **Apps (new)** | install from the official registry or a registry the owner added, update, uninstall, enable, disable. The card lists the app's agent tools and its other grants; the press approves the agent tools, the same per-tool approval the app's page gives today, the install approves the grants every install approves, and a grant an install never approves stays waiting for its own disclosure on the app's page |
| **Skills (new)** | install a skill from the skill registry, remove one |
| **Plugins (new)** | import a Claude Code or Codex plugin as an app (the existing `kirocrew app import`) |
| **Restart (new)** | raised by the gateway itself, never chosen by the agent (see [When a restart cannot be avoided](#when-a-restart-cannot-be-avoided)) |

Writing a skill file directly stays as it is today: skills live under
`<data home>/skills/`, which the agent can write.

**Never reachable by any kind:** the keystone ceiling (`security_policy.json`,
`profiles/`, `admission_policy.json`, `computer_use.json`) and governance. Their
OS seal does not change.

## One mechanism for chats, conductors and Bots

A plain chat, a conductor chat and a Bot's thread ask for a change the same way:
one catalog of kinds, one admission check, one card that renders the same in the
dashboard and in a channel, one press rule, one continuation turn and one restart
card. A Bot's requests about itself (its model, its approval mode, the capabilities
it needs) are kinds in that catalog, with no separate Bot path; the kind names the
Bot it changes. A conductor's workers and a Bot's worker are automation and ask
through the chat that owns them.

A Bot's own work (its goal, milestones and check-in rhythm, its notes and memory,
its name and face) is not a change to Kiro Crew and keeps its own rules
([2026-12-19](../decisions/2026-12-19-a-bot-applies-its-own-goal-changes-without-a-card-only-in-its-own-check-ins.md),
`update_self`).

## Who may ask, and who presses

**A person's request.** A card can be raised from a turn a person sent, in a plain
chat, a conductor chat or a Bot's thread: in the dashboard by the owner or a Shared
Crew teammate, or in a channel conversation by the owner. A channel account is not
tied to a Shared Crew teammate, so a teammate asks from the dashboard. The
continuation turn after a press and the turn that continues the asking chat after a
restart carry that same request, so they may raise a further card; it still waits
for the person.

**Never from automation.** Every other turn is refused, and the tool result tells
the agent that a person has to ask: cron runs, loop, nudge and job-wake turns,
workflow steps, sub-agents, conductor workers, webhook and MCP event turns, a turn an
app or a Dashboard card's reply opened, and a message from a channel sender who is
not the owner. A sub-agent's or worker's finding reaches the person's chat, and the
agent there asks. A Bot's thread keeps what it may raise today from a turn the user
did not send (a check-in, a worker report): its own-work cards and a capabilities
card that only adds servers the gateway already runs (`member_self.OWN_GOAL_PROPOSALS`
and `_gateway_servers_only`); any other kind is refused there too. Every such card
still waits for a person's press.

**Outside this design.** The agent's ordinary tools are not change cards and keep
the [2026-12-21](../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)
table: its own schedules through the cron tools, writing a skill file directly,
memory, and a Bot's `update_self`.

**Who presses.** The owner or a Shared Crew teammate in the dashboard, and the owner
in a channel. A change the catalog marks
`widen` (it loosens the agent's own guardrails: the sandbox, the approval mode,
trusted apps, registries, turning a deny rule off) is the owner's alone, one row in
`shared_crew/teammate_rules.py::OWNER_RULES`. A teammate may press the restart card, as
a teammate may restart Kiro Crew today. Trust, YOLO and
Approve for me never press a card. The model is told what happened to its request
(applied, waiting for the person, refused, and why), never which mode the chat is
in ([2026-12-27](../decisions/2026-12-27-yolo-and-trust-all-tools-change-approval-cards-only.md)).

**In a channel.** Slack and Discord show the card as a message with buttons. An
OAuth sign-in is a button that opens the provider's page. A secret's value is never
typed into the channel, where it would pass through the vendor: the card links to a
page with that one field. A transport with no buttons links to the card.

**Undo.** Every applied card offers Undo. The kinds that have none today
(`offers_no_undo`: the MCP server additions, `connection.connect`,
`schedule.update`, `workflow.*`, `trust.app`, an added deny rule, `hook.create`) get
one: the reverse change, refused when the thing changed since the apply. Three stay
without: the owner actions, and a Bot's memory and dashboard page, whose own pages
restore earlier versions. Saying "undo that" makes the agent raise the reverse card.

## Taking effect without a restart

| What changed | Where it takes effect |
|---|---|
| A skill | At once: a gateway write clears the skill loader's cache |
| An MCP server for the asking chat | In the continuation turn below |
| An MCP server for other open chats | At their next turn |
| A shared MCP server, or one on a Bot's worker | At once: the running MCP gateway daemon takes a new server's launch in place (`replace-targets`), and other servers' calls go on. A Bot's second launch of a server the daemon already serves cannot be taken in place: that save restarts the shared MCP servers for the whole gateway, and its preview says so before the press |
| An app | At once: enable starts its backend; its tools reach the asking chat in the continuation turn |
| Hooks, schedules, workflows, Bots, templates | At once |
| A setting | Within the live watcher's reload, unless it is one of the [settings that need a restart](#settings-that-need-a-restart) |

**The continuation turn.** After the press, the gateway starts one turn in the
asking chat that carries the outcome. The agent uses or checks the new capability
and finishes the request. A failed apply reaches the agent the same way: it undoes or
fixes what it started and tells the person why in one sentence. The continuation is
not a person's turn, so an operation only a person's turn may run refuses inside it,
as in a loop wake, and it follows the chat's mode like every other turn. When the
asking chat was closed before the press, no turn starts; the card records the outcome.
A Decline starts no turn: the person is there, and the next turn hears it. A Bot's
thread keeps the wake it has today for every answer to its card.

## When a restart cannot be avoided

A setting that needs a restart, an update of Kiro Crew itself, or a change the
gateway cannot load live makes the card a restart card.

- **One press writes and restarts.** The change is written when the person presses,
  then Kiro Crew restarts. Nothing is written before the press, so a crash or the
  overnight update never makes it live early.
- **One restart for many changes.** The gateway holds at most one pending restart
  card. A further change that needs a restart joins it; the card shows in every chat
  that asked, and a press in any of them restarts once.
- **The press restarts at once.** It does not wait for other chats and does not
  show the "Work is still running" dialog, the same as the overnight update
  ([2026-12-13](../decisions/2026-12-13-the-overnight-restart-waits-for-nothing-and-resumes-every-chat.md)).
  The card itself lists the chats and scheduled jobs the restart cuts, as that dialog
  does ([2026-11-24](../decisions/2026-11-24-the-restart-warning-names-the-work-it-would-cut.md)),
  so the person sees it before the one press.
- **Permissions come back as they were.** Every chat's mode, YOLO with its scope
  and timers, and the owner's Trust already survive a restart
  ([2026-12-15](../decisions/2026-12-15-every-permission-state-survives-a-restart-and-an-old-yolo-becomes-trust-on-all-chats.md)).
  A planned restart (this card, the overnight update) also keeps the yeses a session
  holds in memory: Trust's once-a-session answers and a mode's AWS confirm for that
  session. A person's AWS account and role yes still ends at the restart, as its card
  says ([2026-11-29](../decisions/2026-11-29-one-yes-for-an-aws-account-and-role-covers-every-chat-until-kiro-crew-restarts.md)). The kept ones travel in the gateway's signed restart record, which the
  sandbox masks. A crash still drops them.
- **Running work comes back.** Chats cut mid-turn resume (`restart_resume`), with Bot
  threads and sub-agents (`subagent_restart_resume`). A chat whose background job
  the restart killed is woken and told which job ended (`interrupted_job_turns`); the
  agent decides whether to run it again. A cron run in flight is cut, with its
  notice, and runs at its next time.
- **The asking chat carries on.** When the card is raised, the agent writes what it
  will do after the restart ("check that X took effect, then continue with Y and
  Z"). The note goes into the same signed restart record. After the restart the
  gateway starts a turn in each asking chat with its note, whether or not a turn was
  running at the press. The agent checks the change and continues.
- **The person stays where they were.** The page shows that Kiro Crew is restarting
  and reconnects by itself. The card then reads **Restarted** with the outcome. In a
  channel, the thread continues the same way.
- The restart works for every way Kiro Crew runs: the desktop app hosting the
  gateway, a service manager, a terminal, on macOS, Linux and Windows. Where an
  in-place restart cannot run, the card says so before it is pressed.

## Settings that need a restart

Of the 1,075 settings, 110 are marked `restart=True`. Checked against their readers,
only four are process-level. Most of the rest become live, or restart one part of Kiro
Crew at the press instead of all of it. 37 keep the mark: the three read only at start,
and 34 that take the restart card, 30 of them for now (listed below).

| Verdict | Count | What it takes |
|---|---|---|
| Already live: the mark is stale | 3 | Drop the mark |
| Live with a small change | 33 | A re-read at use or an applier, with the mark dropped: `config/live.py` refuses an applier under a marked path |
| One part restarts, not Kiro Crew | 37 | Restart that part at the press (table below) |
| Read only at start | 3 | Saved now, used at the next start; no restart card, the card says when it takes effect |
| A restart of Kiro Crew | 34 | The restart card |

**Already live:** `agent.start_collect_timeout_secs`; `knowledge.extraction_effort`
(the pool re-reads it when it restarts; a pool that never scales down also recycles
on a change); `whatsapp.db_path` (nothing reads it).

**Live with a small change:**
- agent: `admit_wait_secs`, `approval_mode` (many readers, and a security setting:
  every reader moves to the live value together), `cold_start_concurrency`,
  `dangerously_skip_permissions`, `recovery_backoff_base_secs`,
  `recovery_backoff_max_secs`, `runtime_spawn_concurrency`,
  `session_start_concurrency`, `task_dispatch_window`. A lowered concurrency needs a
  shrink on its semaphore.
- `hooks.confirm_tools`, `mcp.honour_auto_approve`: rebuild the agent specs on change.
- `taskrunner.require_verification`, `taskrunner.test_command`: re-read at each run.
- dashboard: `idle_slot_sweep_days`, `restore_window_minutes`,
  `surface_channel_sessions`; the `shared_crew` section
  apart from its listeners (`typing_idle_seconds` and the admission fields, most of
  which already refresh every five seconds); `tailscale.allowed_logins`,
  `tailscale.bind_refresh_chains`, `tailscale.enabled`, `tailscale.https_port`,
  `tailscale.pin_scope`, `tailscale.trust_identity` (one holder for the tailnet
  trust, swapped whole).
- `tunnel.relay_handle_email_domains`.
- mcp_gateway: `resource_subscriptions.enabled`,
  `resource_subscriptions.wake_window_secs`, `resource_subscriptions.wakes_per_day`,
  `event_subscriptions.enabled`.
- channel_servers: `servers` (its `apply_config` already replaces only the changed
  servers), `auto_event_subscriptions`, `auto_event_sessions`, `inboxes`.

**One part restarts:**

| Part | Settings | What its restart interrupts |
|---|---|---|
| Each chat's agent (its Kiro Agent engine process) | `agent.kas_api_key_first`, `kas_api_key_sign_in`, `kas_auth`, `kas_control_plane_endpoint`, `kas_endpoint`, `kas_machine_env_drop`, `kas_region`, `kas_token_path`, `kas_persist_mcp_sign_in`, `native_skill_projection` | No running turn: a turn finishes on the engine it started on. Each chat's next turn starts on a new engine process, the way a sign-out already retires them, with the chat's history replayed into it; new chats, sub-agents and background runs start on new processes |
| The shared MCP servers | every other `mcp_gateway.*` field, `mcp.extra_path_dirs` | A call a running turn has open to a shared server fails with a retryable error after a short drain; each chat's agent process restarts, a running one once its turn ends, and reloads its conversation; resource subscriptions resume from their store; a sign-in a shared server held only in memory is lost |
| Resource subscriptions | `mcp_gateway.resource_subscriptions.event_service`, `resource_subscriptions.remote_enabled` | No chat: each held subscription reconnects and resumes from its store; an update still waiting out its wake window is dropped, and the next update wakes the chat |
| The cron worker pool | `cron.max_workers` | Nothing: running and waiting runs finish on the old pool; the next one starts on a pool of the new size |

The card names what the press will interrupt. A part restart needs no restart card.

**Read only at start:** `dashboard.auto_open_browser`, `dashboard.cautious_boot`,
`dashboard.restore_sessions`.

**A restart of Kiro Crew:** `dashboard.url` (the main listener's bind),
`agent.jail` (the process re-executes inside its jail at launch),
`agent.task_store_journal_mode` (set when the task database opens, on a file another
store also holds open), `tunnel.relay_enabled` (it chooses the tunnel provider when the
platform context is composed, and is security-sensitive). `channel_servers.servers` under the Slack relay transport
also waits for a restart.

These 30 keep the restart card for now. The instances manager (`instances.enabled`,
`instances.tunnel_base_port`), the 11 memory embedder fields (`memory.embed*`,
`memory.ollama_*`; a live switch could clear every stored vector), the seven tunnel and relay
client fields (`tunnel.enabled`, `name_mode`, `name_override`, `relay_lease_*`;
security-sensitive), the extra listeners (`dashboard.entry_port`, read at boot, and
`shared_crew.ssm`, `ssm_port`, `tailnet_direct`, `tailnet_direct_https_port`) and
`dashboard.loop_stall_exit_after_secs` (the watchdog's alarm, paging grace and exit all
derive from it). And four whose readers start once at boot: `messaging.dm_scope`
(session-key counters), `slack.transport` (the whole transport), `channel_servers.wakes`
(its durable store) and `channel_servers.webhook_inbox` (its waiting rows).

**Adding a shared MCP server without resetting chats.** A broker restart applies a
new set of shared servers today, but resets every open chat. The daemon's
`replace-targets` frame already swaps the launch of a server it routes, in place; an
added frame that admits a new target the same way serves a newly shared server, or a
Bot worker's, without a broker restart.

## Rules this design changes

Four decision entries record this design, each quoting the owner's words:

| Entry | Replaces | Change |
|---|---|---|
| [2026-12-28](../decisions/2026-12-28-a-new-mcp-server-for-a-bot-loads-live-with-no-gateway-restart.md) | [2026-11-23](../decisions/2026-11-23-a-change-card-says-when-a-bots-new-mcp-server-needs-a-gateway-restart.md), [2026-11-23](../decisions/2026-11-23-add-abilities-says-when-a-bots-new-mcp-server-needs-a-gateway-restart.md) | The server loads live; nothing says a restart is needed |
| [2026-12-28](../decisions/2026-12-28-pressing-an-app-card-approves-exactly-the-tools-it-lists.md) | [2026-12-20](../decisions/2026-12-20-a-pinned-apps-new-or-changed-agent-tools-wait-for-the-owners-approval.md), [2026-12-03](../decisions/2026-12-03-an-apps-waiting-permissions-are-marked-on-its-library-tile-and-sidebar-row-and-approved-only-on-its-detail-page.md), each in part | The owner's per-tool approval of an app's tools can also be given on the card in the chat, outside the app's detail page |
| [2026-12-28](../decisions/2026-12-28-a-planned-restart-keeps-a-sessions-yeses.md) | [2026-12-21](../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md), [2026-12-21](../decisions/2026-12-21-trust-or-yolo-confirms-an-aws-account-and-role-for-its-own-session.md), each in part | A planned restart keeps a session's yeses and a mode's AWS confirm |
| [2026-12-28](../decisions/2026-12-28-every-change-to-kiro-crew-itself-is-a-card-a-person-presses-in-every-mode.md) | [2026-11-24](../decisions/2026-11-24-the-restart-warning-names-the-work-it-would-cut.md) in part; written under [2026-12-22](../decisions/2026-12-22-only-the-owner-adds-an-approval-card.md) | The card kinds this adds (apps, skills, plugin import, restart), and that Trust, YOLO and Approve for me never answer a change to Kiro Crew. The continuation turn is a new kind of turn and follows the 2026-12-21 table from its first version. The restart card lists the work it cuts instead of a dialog |

The rules that agents ask and only a person's press writes
([2026-11-20](../decisions/2026-11-20-agents-ask-before-changing-gateway-trusted-files.md),
[2026-11-23](../decisions/2026-11-23-agents-ask-before-changing-kiro-cli-project-and-app-mcp-files.md))
stand as they are. A Bot's own goal changes in its check-ins
([2026-12-19](../decisions/2026-12-19-a-bot-applies-its-own-goal-changes-without-a-card-only-in-its-own-check-ins.md))
change the Bot's work, not Kiro Crew, and stay as they are.

## Non-goals

- Letting automation or an unattended turn change Kiro Crew.
- Letting Trust, YOLO or Approve for me answer a change to Kiro Crew.
- Loading Kiro Powers and agent plugins natively, held by
  [2026-11-07](../decisions/2026-11-07-installed-kiro-powers-are-listed-not-loaded-until-the-plugin-rulings.md).
  A Claude Code or Codex plugin arrives as an app through import.
- Handing the agent an owner credential, or any route that accepts the agent as the
  owner.
- Updating Kiro Crew without a restart.
- Any change to the keystone ceiling, governance or the OS sandbox's scope.

## Anti-goals

The design fails, even if it works, when:

- Kiro Crew changes without a person's press, or from a turn no person asked in;
- a card sends the person to another page, a terminal or a new chat, apart from the
  one-field page for a secret typed in a channel;
- a restart loses a chat, a running turn, a permission or the asking chat's work.

## Approaches considered

| Approach | Trade-off | Outcome |
|---|---|---|
| **Every change is a card the person presses, in the chat that asked** (this design) | One press per change, also under YOLO; the person decides every change to Kiro Crew, and automation cannot change it | Chosen |
| Cards follow the chat's mode: Trust and YOLO apply a change without a press | Fewer presses; but a change to Kiro Crew is something the person asked for and should confirm, and unattended turns would change Kiro Crew with nobody watching | Rejected |
| Unseal the files under YOLO and let the agent edit them | Least code, closest to Claude Code; but the sandbox is fixed at process start, a broken edit leaves Kiro Crew unable to start with no Undo, and once the agent writes the files the gateway can no longer trust them | Rejected |
| Give the agent an owner token under YOLO | Most flexible; but hands over every owner route, including the sandbox and approval switches, with no per-kind limit | Rejected |

## Left to the builder

- The names and parameters of the new kinds, and their previews and undos.
- Which part of the MCP gateway daemon admits a new launch target live, and how it
  treats a launch nobody approved yet.
- The changes that make each setting in the restart check live or restart only its
  component.
- The wording of every card and line, through the i18n catalog.
- The spec updates: `memory-skills-hooks`, `mcp`, `config`, `app-kit-platform`,
  `messaging`, `session`, `shared-crew`.
- Four parts ship side by side, each useful alone and none waiting for another: cards
  in the chat (who may ask and press, the continuation turn, the restart card); cards
  in channels; the app, skill and plugin kinds with every Undo; live settings and live
  MCP loading. Each is verified on a real machine, macOS and Linux at least, and
  Windows for the restart card.
