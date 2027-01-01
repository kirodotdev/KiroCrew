# Crews

<!-- docs-lint: wrong-on-purpose CrewCapabilitiesPane, crew_chat, crewmate_dynamic_capabilities -->

A **crew** is a named entry in the config's `agents` map. It binds a kiro-cli
agent template plus a workspace, a memory store, a model and a reasoning effort,
and it carries free-text `triggers` that decide whether the orchestrator may
route work to it. The selection path is the `select_crew` MCP tool.

A second thing spelled *crew* is **Crew Mode**, the
`"crew"` chat-slot mode whose control plane (`crew_chat.py`) fanned one
session's topics out to sub-sessions. It is retired — see
[Retired: Crew Mode](#retired-crew-mode) — in favour of the Crew Members page
(`/members`, served by `dashboard/handlers/members.py` and `members.py` in the
table below), where each crew is a standing agent with its own thread.

The name now belongs to something else: **Conductor mode** is the composer switch that
runs a dashboard chat on a conductor template -- `agent.crew_mode_agent`, default
`kirocrew-conductor`, with the conductor mode family in `kiro_crew/crew_mode.py` (a UI over
that agent; its rules are in [Conductor mode](#conductor-mode) below, its session-control
verbs in [session-control](session-control.md)). It shares nothing with the
retired slot mode: no `"crew"` mode value, no `crew_chat.py`, no queue or topic
store.

## Conductor mode

Conductor mode is a chat that runs a conductor and the sessions that conductor dispatches.
The person sees the chat; the crew it dispatched is the chat's to show.

| Rule | Where |
|---|---|
| `agent.crew_mode_agent` names THE conductor a chat switches to when conductor mode is turned on (default `kirocrew-conductor`); read live from the config snapshot, so no restart | `config/sections_agent.py`, `crew_mode.crew_mode_agent` |
| `kirocrew-team-lead` can call every server an edition contributes (`McpToolingProvider.extra_mcp_servers()`) that its spec mounts: each gets an `@<server>` ref in `tools`, which `build_agent_config()` leaves out; `allowedTools` gains nothing, so those tools prompt. A standalone build contributes none, so its lead spec is unchanged | `service_agents._install_team_lead_agent`, `service_agents._register_edition_refs` |
| Every conductor runs conductor mode: `conductor_agents` is the shipped conductor templates plus the configured one and the deprecated names that resolve to it; the catalog lists them as `conductor_agents` and names `crew_mode_agent`, and masks both for a non-owner | `crew_mode.conductor_agents`, `handlers/agent_catalog.py` |
| A chat that turned conductor mode on carries the stamp `crew_mode_agent` (the slot field, persisted with the slot's own metadata), so a root on a custom conductor absent from the config stays conductor mode | `crew_mode.STAMP_FIELD`, `slot_persistence/metadata_codec.py` |
| A **Conductor mode root** is a root session (nothing dispatched it) running a conductor as a template. Every session it dispatched, directly or through another, is its **crew member**: the slot list stamps `crew_mode_root: true` on the root and `crew_root: <root key>` on each member, following the persisted lineage past closed sessions, so a member whose root's tab closed after this gateway saw the root, or one reopened from History while its root is known, keeps its root. The known roots are in memory: a root still closed when the gateway starts is not remembered until it is reopened (the migration part reads closed roots from saved metadata). A conductor chat another session opened and `session_release` then let go is a root at once, live or reopened: its birth stamp `created_by` stays, but once the settled session tree holds it with no parent and its creation record names that same creator, the stamp no longer refuses it. Any other stamp (a cron's, the unverified sentinel, one the tree never recorded) still does, and the gates that read `_created_by` themselves (`_owner_tab_conductor`, `crew=`'s `owner_only`) still refuse such a chat. A released conductor that is closed when the gateway starts is not learned from its saved metadata, whose birth stamp stands: it is a root again once reopened | `crew_mode.stamp_rows`, `crew_mode._row_is_root` (`_let_go`), `state_parts/slots_frame.py`; the lineage patch frame carries the two stamps when they change (`state_parts/slots_push.py`) |
| The Crew panel's routes (`GET .../crew-workers`, `GET .../crew-timeline`, `POST .../crew-workers/{worker}/steer`, `POST .../crew-workers/{worker}/approve`) answer a **Bot thread** as a root too: its sessions are those stamped `mate_root` for it, live, and closed ones from the session tree; a closed Bot thread this gateway saw is answered from saved data like a closed conductor mode root. The list answer for a Bot carries `root_kind: "mate"`; a conductor mode root's answer is unchanged. The gate is the same owner-only, app-token-refused gate, and a session outside the named root's own tree is refused `not_a_worker` whatever the root's kind. A steer into a Bot's session is not counted as a conductor mode steer ([RFC](../../request-for-change/rfc-crewmate-workers-under-the-crewmate.md), migration step 3) | `dashboard/handlers/crew_workers.py` (`_live_root`, `_closed_root_kind`, `_tree_workers`), `crew_mode.mate_workers_of` |
| A Bot thread's `GET .../crew-workers` answer also lists the turns apps woke that Bot in (`POST /v1/crew/bots/{bot_id}/wake`), named by Bot name: the running ones from their live rows, then each Bot's 20 newest ended ones as `closed`, each with `woken_by` (the app's name the Bot was shown), `wake_result` and, in `summary`, the start of the reply redacted in full. The answer counts the ended ones past those 20 in `wakes_omitted`. The records are in memory only, and a Bot's are dropped when it is deleted, a running one's included. The slot frame carries no app name: the Bot page knows a wake row by its session key (`resp-w…` or `resp-g-w…`) and takes the app's name from this owner-only answer alone. The wake session carries no `mate_root`, so steer, pause and close never reach it; the Bot page answers a wake's pending tool call only through that session's own approve route | `dashboard/crew_api_bot_wake_view.py`, `dashboard/handlers/crew_workers.py` (`_wake_rows`) |
| A worker remains **Working** while it owns live work after its own turn goes idle: the shared session activity covers attached sub-agents, dynamic workflows, synthesis, preparation and compaction, while the existing loop signal covers automation between checks. A synthesis that a person's Stop holds armed starts nothing until the next turn, and one a Pause all holds starts nothing until Resume all or the member's own Continue, so it is not live work: the activity does not count it. The worker-list push key re-reads both the worker list and Board when any of those stores move; the matching milestone and root run line therefore cannot call active delegated work quiet. Queued or background work suppresses a false stale label but never hides an unanswered `needs_human` report; only the worker's next model turn does. The Board's `awaits_person` is the one place that decision is made: the server reads the worker's model turn for it, the milestone's Needs you and the Needs your input cards read only it, and the worker list carries no activity or turn field that could decide an ask. The Sessions row's count and the status line under the conductor's reply read the same model turn from the worker's live slot row (`running` with a `turn` number, which the row carries while the slot's own turn task runs, a turn waiting in admission included), never the worker list's `working` group. A Board from an older gateway carries no `awaits_person`, so the milestone falls back to its `alive`, which there meant the model turn | `dashboard/session_activity.py`, `dashboard/handlers/crew_workers.py`, `dashboard/handlers/work_ledger_board.py`, `website/src/pages/chat/command-center/CrewWorkerList.tsx`, `website/src/pages/chat/command-center/ConductorModeCrewPanel.tsx`, `website/src/lib/crewWork.ts` (`crewNeedsYou`, `hasModelTurn`), `website/src/components/crew/useCrewRootAttention.ts` |
| Conductor-to-worker follow-ups never sit behind a worker's current turn: after the initial dispatch seed, every direct `session_send` for an answer, ruling, correction, nudge or follow-up passes `steer: true`. A busy worker receives it in the running turn; an idle worker starts a turn. The initial seed stays plain because the new session has no turn to steer. Older queued messages remain queued, so a superseding steer names what it replaces. The root and Bot conductors share this rule through `_LEDGER_CONDUCTOR_RULES` | `agent_parts/spec_prompts.py`, `builtin_skills/goal-conductor/SKILL.md`, `crewmate_prompts.json` |
| A **Bot thread** (slot `mode` `member`) is a root of its own kind, kept apart from conductor mode: the same walk stamps `mate_root: <mate thread key>` and `mate_dispatched_by: <direct creator>` on each session it dispatched, directly or through another, stopping at the nearest root of either kind, and a Bot thread this gateway saw holds its sessions after its tab closes. No row gains `crew_root` from it. The person's lists read `mate_root` and leave a live Bot thread's sessions out unless that Bot's sessions are listed (the row on the person's session list below); the Crew panel's routes read both fields to answer a Bot thread as a root (next row) ([RFC](../../request-for-change/rfc-crewmate-workers-under-the-crewmate.md), Design 1) | `crew_mode.stamp_rows`, `crew_mode.live_stamp_rows`, `state_parts/slots_frame.py`; the lineage patch frame carries the two stamps when they change (`state_parts/slots_push.py`) |
| **The person closing a conductor closes its workers.** When `DELETE /api/chat/slots/{slot}` closes a conductor mode root or a Bot thread with no app token, the open sessions it still manages after its own close (`session_managers.holder`) close too, down the line, each archived to history, but only one that was in the conductor's tree just before that close (its stamped row names the conductor as `crew_root` or `mate_root`, read in one pass with no await before the close) or was opened while the line was closing; the response names them in `closed_workers` and any that stayed open in `failed_workers`. A session handed up or back by the conductor's own hand-back stays open, as does one that left the tree (`session_release`, an adoption elsewhere), which moves the tree edge and not the manager record, as do a plain chat's sessions and every close by an agent, an app or the idle sweep. `GET /api/chat/slots/{slot}/close-preview` answers `{"workers": N, "worker_keys": [...], "workers_busy": B}`, the number and keys of the sessions that close would take now (the keys `closed_workers` names to the same caller) and whether any of them still owns work by its own activity snapshot (`session_activity`: work in progress or queued, `session_work_pending`, an armed goal loop or monitor, a queued prompt that is not a restored card waiting for a person, an approval the close would reject, or a Kiro Workflows run that is working or waits on a person; left out when a probe of it cannot be read, or when a session holds a background task that snapshot does not count, such as another harness's task that is reported only as launched), with nothing closed or written (a different slot that took the key during the preview's reads is answered the uniform 404): the same tree read, the conductor's own hand-back when the manager chain switch is on, then the same per-layer rule (`_managed_layer`) the close applies, so a tab adopted under the conductor that it does not manage is not counted. Its gates are request authentication, the slot-ownership checkpoint, the App Kit check and the uniform 404; it closes nothing, so it runs none of the `DELETE`'s close-only checks (the script cron's creator admission, the `?incarnation=` match, the sandboxed caller's own-session re-check); an app caller is answered 0, and an internal caller only the count. Before such a close the dashboard asks once, "Close this session and its N workers?" with **Close all** and Cancel, with N from that preview, from the sidebar ✕, every session menu's Close, ⌘W / Ctrl+W and ⌥⇧W, whatever the confirm-before-close setting says; it reads the preview only when the live slot list holds a row stamped with the conductor as `crew_root` or `mate_root`, and when the read fails it still asks, "Close this session and its open workers?". The body says the workers "stop what they are doing" only when one of the sessions in `worker_keys` has live work by `workers_busy` or by the close gate's rule (`closeBusyReasons`), or when that cannot be told (no `workers_busy`, no keys, keys that do not match the count, a session the dashboard does not list); otherwise it says only that they close with it and that each one's conversation is kept in History. The wording is built when the preview answers and does not change while the dialog stays open. Cancel closes nothing, and a close the preview says takes no workers asks only when any other close would. The folder Close sessions panel names the same count on the conductor's row instead, and its Close reads it again first: when it changed, nothing closes until Close is pressed again | `chat_api/slot_lifecycle.py` (`api_chat_slot_delete`), `chat_api/conductor_close.py` (`_conductor_line`, `_managed_layer`, `_close_managed`, `_close_preview`, `_workers_busy`, `_live_task_keys`, `api_chat_slot_close_preview`), `session_control_parts/session_handoff.py` (`hand_back_changes`); the prompt: `website/src/lib/closeConfirmPrompt.ts` (`decideClosePrompt`, `closeWorkerCount`) |
| **The person's session list leaves crew members out.** `GET /api/chat/slots` drops `crew_root` rows for a person; `?crew=all` keeps them (the dashboard reads this and filters on the client); a read with `internal_auth` (an agent's folder, status and lineage tools) keeps every row. A session a live Bot thread dispatched (`mate_root` names a Bot thread present in the list) leaves the person's list the same way, unless that Bot's sessions are listed (`bot_sessions_listed` on the Bot thread's row, which folds the two switches in [Bot conversation layout](#bot-conversation-layout-switcher-profile-dashboard-files)); the Bot's Sessions tab shows its sessions either way, and `crewModeView` applies the same rule on the client. A session whose Bot thread is closed keeps its row | `crew_mode.list_view`, `crew_mode.mate_lists_sessions`, `chat_api/slot_detail.py`, `crewModeView` in `website/src/lib/crewMode.ts` |
| A conductor mode chat and its crew are filed in no folder: `session_create` and `session_fork` from inside the tree leave the child unfiled and say so | [session-control](session-control.md) § `session_create`'s folder |
| **A person's fork of a conductor mode root is a normal chat.** `POST /api/chat/slots/{slot}/fork` on a root copies the transcript as any fork does, onto the default template with conductor mode off: a top-level chat with no `crew_root`, ledger or Board of its own, which the person may turn conductor mode on in like any chat with messages. The root, its ledger, its Board and its workers are not touched, and its lock stands. Every other fork keeps the parent's agent, and so does a root whose default agent is a conductor; an agent's `session_fork` is unchanged | `dashboard/chat_fork_conductor.py` (`conductor_root_fork_template`), `dashboard/chat_fork.py` (`fork_slot`'s `to_template`) |
| `dashboard.new_chat_crew_mode` (default off; Settings → Chat → Sessions → **Start New Chats in conductor mode**, shown wherever conductor mode is, so in every build but LTS) turns conductor mode on for the person's New chat the way a press of the chip does: the create is unchanged, then the ordinary agent switch moves the new chat to the conductor before it opens, so the chip starts pressed and can still be turned off before the first message. Only the entry points that pass `crewModeDefault` (New chat in the sidebar and a folder's `+`, the new-chat shortcut, the palette and command bar, the Sessions page, an embed tab, a Split View pane, the phone session menu's New chat, the empty chat page) ask for it, and only a created chat the chip would be offered on switches: still on the default agent after the server applied any folder or default-folder pin, no chat mode, Persistent, a default agent that is no conductor. A catalog not read yet is read first. A failed read or a refused switch leaves the plain chat. A `?new=1&conductor=1` link asks for the same switch outright (`createSlot({ conductor: true })`, see [learn-cron-dashboard](learn-cron-dashboard.md) "Chat cold-URL deep links"), without reading the setting. A first send from a chat page with no session open keeps the default agent | `store/chat/lifecycle.ts` (`createSlot`, `startNewChatInCrewMode`), `lib/crewMode.ts` (`newChatCrewModeAgent`) |
| The Sessions header's **New** caret menu has, right under **New chat**, one row for the type New does not make: **New chat with conductor mode** while `dashboard.new_chat_crew_mode` is off, **New chat without conductor mode** while it is on. The label names the type, and each row carries an icon of its own type (the conductor mode bolt, or the bolt struck out) and an `InfoTip` at its end that says what conductor mode does. The lock a root's first message sets (`409 crew_mode_locked`) is a consequence the reader needs before the click, so the conductor row shows it as a visible muted hint line, "Conductor mode can't be turned off after your first message", like the private-mode rows; the plain row locks nothing and has none. A menu keeps Tab from reaching the glyph, so the hint and the tip are the row's accessible description, and the row's name is its label alone. **New chat** keeps its plus and no hint. The label and the create read the same dashboard config read, so a change of the setting relabels an open menu and the row makes what it names. The conductor row is the `?new=1&conductor=1` create (`createSlot({ conductor: true })`), the plain row a New chat that asks for no conductor mode; both keep the person's start mode, default folder and previous-chat directory, and the split button's main segment and **New chat** still follow the setting. When the conductor row's chat stays plain (a refused switch, a folder pin, a private memory mode) the sidebar says "Opened a plain chat: Conductor mode could not start", and when the plain row's chat runs a conductor anyway (the default folder's agent pin names one, and a pin wins over a create that names no agent) a neutral `StatusNotice` (`NewChatNoticeBanner`, not the error) says the default folder starts new chats in conductor mode and that the composer's **Conductor mode** chip keeps this one plain before the first message. It has no switch of its own: the chip is the one control that turns conductor mode off. It shows only while its chat is the one open, still runs the conductor, and the chip can still act there (no user message, no running turn). The row is absent until the config is read, where no chat could be either type (`newChatCrewModeOffered`: the LTS build, a gateway without conductor mode, a default agent that is itself a conductor) and while New chats are Incognito or Temporary. A failed config read shows an inline `ErrorNotice` in the row's place, with its agent hand-off as a sibling `ErrorNoticeMenuItem`. The warm pool prewarms the default agent only, so with the pool on the conductor row's create claims a pooled process that the agent switch then resets, the pool refills to its size, and the conductor starts cold, as for the link (`test_session_pool_conductor_switch.py`) | `pages/chat-sidebar/SidebarHeader.tsx` (`InverseChatRow`), `pages/chat-sidebar/create.ts` (`createChatMutation`'s `conductor`), `pages/chat-sidebar/NewChatNoticeBanner.tsx` (the `new-chat-notice`), `lib/crewMode.ts` (`newChatCrewModeOffered`) |
| `dashboard.auto_open_conductor_board` (default on; Settings → Chat → Side panel → **Auto-Open Board in Side Panel**, shown wherever conductor mode is, so in every build but LTS) decides the first entry to a conductor mode root: on, the side panel opens with the Board tab (`workers`) in front, unless the chat has a saved panel choice (`mc-activity-open:<slot>`) or the page is in its phone form; while Split View is open the entry waits, as for the config read, so a root turned on from a pane's chip opens its Board only once the split closes; off, the chat is entered like any other chat, closed unless Keep side panel open is on. The entry waits for the dashboard config read and is decided once, so a change during the visit opens nothing; a failed read counts as on. Turning conductor mode on (`turnOnCrewMode`) and the welcome page's Board button open the Board either way, except from a Split View pane, whose switch passes no `openView` | `pages/chat/page/crewModeSwitch.ts` (the enter-root effect), `pages/chat/page/pageEnvironment.ts` (`autoOpenConductorBoard`) |
| A conductor mode chat (a root or one of its crew members) shows no **Dashboard** tab: its side panel withholds the `command-center` view (no tab on the strip, no + menu row, no body; a focus stored on it falls back to a shown tab), and turning conductor mode on opens only the Board. A Dashboard that holds an unsent answer stays on the strip, with its body, until the answer is sent or cleared, so turning conductor mode on drops no typed text. A stored `command-center` tab is kept, and shows again once the row carries no conductor mode stamp (conductor mode turned off before the first message, or an LTS build). A normal chat, a Bot thread and a session under a Bot (`mate_root`) carry no conductor mode stamp and keep the tab | `pages/chat/SidePanel.tsx` (`hiddenViews`), `pages/chat/page/crewModeSwitch.ts` |
| A Slack code channel's session born on a conductor (with **Always use conductor mode** on, `slack.conductor_mode` or, while that is unset, the earlier `slack.code_channel_defaults.conductor_mode`, where conductor mode is offered, it is born on `agent.crew_mode_agent`, over the code-channel default agent and the folder's agent) is a conductor mode root by its agent but carries no `crew_mode_agent` stamp, so the helper agents it dispatches stay filed in the channel's folder (the stamp is what moves a root's workers out of folders). A missing or malformed value, or the LTS edition, reads as off | `slack/code_channels/binding.py` (`resolve_session_spec`), `slack/features.py` (`code_channel_conductor_agent`) |
| A new chat born on a conductor counts once in `kirocrew.crew_mode.turned_on`; every new chat counts once in `kirocrew.crew_mode.new_chats` with `crew_mode` true or false; no attribute carries a key, a title or an agent name | `metrics/crew_mode.py`, [metrics](metrics.md) |

The design and its parts are recorded in
`docs/decisions/2026-10-27-crew-mode-is-a-composer-switch-to-the-conductor-template.md`.

A crew is not a *Remote Crew* — that is another machine running its own Kiro Crew
gateway, which this one reaches through a tunnel (see [instances.md](instances.md))
— and not an Issue Radar *crew*, which is that app's own repository work crew
(the app runs from its own repository).

See also: [context management § 5](../../architecture/context-management.md#5-crew-mode-crew-page),
which restates what a member's DM session carries in its context.

## Components

| File | Role |
|---|---|
| `src/kiro_crew/config/sections_session.py` | `KiroCrewAgentConfig` — the crew record: `kiro_agent`, `workspace`, `memory_store`, `model`, `reasoning_effort`, `display_name`, `description`, `triggers`, `source`, `session_color`, `avatar`, per-crew watchdog overrides |
| `src/kiro_crew/config/loader_agents.py`, `src/kiro_crew/config/loader.py` | `resolve_agent_bindings` (crew to workspace / memory store / template) and `resolve_effective_model` (the default-model precedence) |
| `src/kiro_crew/mcp_core_parts/crew.py` | `_do_select_crew` — the roster and bind bodies |
| `src/kiro_crew/mcp_tools/control.py` | The `select_crew` tool handler and its `HANDLERS` row |
| `src/kiro_crew/mcp_tools/control_parts/schemas.py` | The `select_crew` tool declaration |
| `src/kiro_crew/validation_parts/messaging_session_schemas.py` | `SELECT_CREW_SCHEMA` — argument validation for that tool (imported through `kiro_crew.validation`) |
| `src/kiro_crew/members.py` | The per-crew member space's import and patch surface: a mirror facade over the `members_parts` owners below, so every name is still read and patched through `kiro_crew.members`; new member-space code goes to the owner whose responsibility it is |
| `src/kiro_crew/members_parts/member_space.py` | The space's layout (every file and directory name), member display names and crew ids, slugs, the containment-checked member paths, the first-welcome marker, the create-request record |
| `src/kiro_crew/members_parts/member_sessions.py` | A member's DM session: its key and alias, the backend it routes to, the session-level MCP mounts, the member turn chokepoint |
| `src/kiro_crew/members_parts/dm_bindings.py` | The DM-thread binding under `member-records/` and the identity it answers for a session |
| `src/kiro_crew/members_parts/self_edit.py` | What a Bot may change on its own record: cleaning, the update, its undo, the rename |
| `src/kiro_crew/members_parts/prompt_layers.py` | The permanent rules, the Soul and the self-maintained briefing |
| `src/kiro_crew/members_parts/member_activity.py` | The activity log |
| `src/kiro_crew/subagent_parts/agent_policy.py` | `_validate_agent` — what an `agent=` name is checked against, and `UNADVERTISED_AGENTS` (both read and patched through `kiro_crew.subagent`) |
| `src/kiro_crew/dashboard/handlers/agents.py` | The agents handlers' import and patch surface: `GET /api/agents`, the model picker reads and the crew model-pin checks, composed with the `agent_admin` owners below |
| `src/kiro_crew/dashboard/agent_admin/` | Crew CRUD on `/api/agents` (`crew_records.py`, `crew_update.py`, `crew_removal.py`), the roster row serializer (`roster.py`), the Custom agents tab's detail, fork, publish and reset (`agent_detail.py`, `fork_publish.py`, `template_lineage.py`) and the default-agent write (`default_agent.py`) |
| `src/kiro_crew/dashboard/handlers/agent_catalog.py` | Read-only `/api/agents/catalog` execution choices, with separate member and template namespaces, plus conductor mode's `crew_mode_agent` and `conductor_agents` |
| `src/kiro_crew/crew_mode.py` | Conductor mode's facts: the configured conductor (`agent.crew_mode_agent`), the one conductor set (every conductor runs conductor mode, `conductor_agents`), the stamp that marks a chat as conductor mode, the known roots and the persisted lineage, which slot rows are conductor mode roots and which are their workers (`stamp_rows`), and the session list's view (`list_view`) |
| `src/kiro_crew/dashboard/mate_user_actions.py` + `handlers/mate_terminal_run.py` + `dashboard/terminal_run_output.py` + `dashboard/terminal_run_wake.py` + `dashboard/card_continuation.py` + `dashboard/gateway_wake.py` | What the user did with a Bot's card or Run in terminal command, as one queued `[User action]` line on that Bot's own thread, and what a run printed, to that thread or as context for a turn started in any other chat; in any other chat a card's outcome starts a turn too, and both such turns share one idle wait ("The user's answer reaches the Bot"); the route is `POST /api/chat/slots/{slot}/terminal-run` |
| `src/kiro_crew/dashboard/handlers/crew_workers.py` | A conductor mode root's or a Bot thread's worker list (`GET /api/chat/slots/{slot}/crew-workers`), its timeline (`GET .../crew-timeline`) and the person's steer into one worker (`POST .../crew-workers/{worker}/steer`), owner only. The steer names its sender (the request's server-derived author; the owner gate admits a Shared Crew teammate too) on its row, its `steer_push` frame and its queue entry, which the drained row and `queue_pop` frame read, as a send from the worker's own composer does |
| `src/kiro_crew/dashboard/handlers/crew_worker_status.py` | A worker's status in that list (approval, question card, running turn, idle, closed) and its side panel group, from real signals only |
| `src/kiro_crew/crew_timeline.py` | The timeline's lanes, bars, marks, hand-offs and header, derived from recorded transcript rows only, and the named gaps it does not draw; a lane's credits are the per-turn usage store's for its slot since its first loaded row (`add_billed_credits`), so a turn that ended with no reply still counts |
| `src/kiro_crew/dashboard/handlers/agent_templates.py` | The Custom agents tab's roster (`/api/agents/templates`), create, delete with reference guard, and the read-only rule the detail PATCH applies to definition edits |
| `src/kiro_crew/dashboard/handlers/agent_templates_unlisted.py` | The roster's `unlisted` list (the spec files it does not show although each still takes its stem), the delete's lookup of an unreadable file by its exact stem, and the `409 name_taken` sentence that names such a file |
| `website/src/pages/overview/AgentTemplatesTab.tsx` | The **Custom agents** tab of `CapabilitiesPage` (Customize): list by origin, edit the shared definition, create, delete, chat-with / enroll (`EnrollAsBotDialog.tsx`: a Bot under a free name, then the agent's abilities added to it; the created Bot invalidates `['kirocrew-agents']` and `['kirocrewConfig']`) |
| `website/src/pages/overview/UnlistedSpecFiles.tsx` | The tab's **Files not shown** section: each `unlisted` entry with its reason, and **Delete file** or the rename-by-hand instruction |
| `src/kiro_crew/dashboard/handlers/members.py` and its `members_<role>.py` owners | `/api/members` roster, thread get-or-create, rules, activity |
| `src/kiro_crew/crew_teams.py` + `src/kiro_crew/dashboard/handlers/teams.py` | Bot teams (`teams.json` in the masked gateway-only data-home directory `crew-teams`; `/api/teams`): the Bots page's roster grouping and team view — specified under [learn-cron-dashboard](learn-cron-dashboard.md) with the members handlers |
| `website/src/pages/KiroCrewAgentsPage.tsx` | The Bot roster, mounted as the **Bots** tab of `CapabilitiesPage` (Customize), and a host of the one Bot editor. The page holds the roster query, the create door (`NewCrewmateDialog`), the deep links (`?crew=`, `&avatar=1`, `&pane=capabilities`, `?new=1`), the fresh-roster admission latch the editor opens behind, and the editor's guide facts, and composes the roster cards, rows, toolbar and list (`KiroCrewAgentsPageRoster.tsx`) and mounts the binding fields every crew form shares (`components/crew/crewFields.tsx`; each consumer imports them from there, and the page re-exports each for its existing importers). Editing a Bot opens `components/crew/CrewEditorModal.tsx` (`CrewEditorNextDialog` driven by `useCrewEditor`), the same editor the Bots page opens in place; that hook re-exports `INHERIT_MODEL` from `crewFields.tsx`. The editor's General section edits the Bot's `description` in a field labelled **About** (`DescriptionField`), the text the Profile card's About section shows and whose empty state points at the card's pencil: seeded from the record on open, sent as `description` with every Save like `triggers`, and an edit counts as unsaved (`dirtyPanes`), so Save enables and closing asks before discarding it. The General section also names what the Bot's Profile card holds instead (sessions, goals, permission) and opens that card on its Profile tab (`onOpenProfile`, through the editor's `leaveGate`): from here it navigates to `/members?member=<name>` with `OpenMateSessionsState`, and on the Bots page it closes the editor and opens the card in place |
| `website/src/components/crew/crewEditorSections.ts` | The `CrewPaneKey` names and section facts `useCrewEditor` keeps for its deep links and dirty tracking. No dashboard editor renders a Routing, template or Capabilities pane from it; `triggers` is edited on the editor's General section (`TriggersField`), and an edit there marks the `routing` key dirty |
| `website/src/components/CrewWakeSection.tsx` | "What wakes this agent" — schedules, deliberately distinct from `triggers` |
| `website/src/components/CrewWebhookSection.tsx` | "Webhooks that wake this agent" — the tokens whose call runs as this crew. A token pins a template, never a crew, so it is listed for every crew that runs that template or is named like it (`webhookBoundToCrew` in `components/crew/wakesCrew.ts`; the name covers an older row that stores the template's file name), a crew with its own memory included: a hook it registers keeps its memory. Once a registered hook's recorded store (`store_id` in the payload's `contexts`) is that crew's own memory store, a token pinned to any agent can deliver to it, so every pinned token is listed; the shared `default` store names no crew. The pane re-reads on the refresh frame that ends a turn and after the dashboard reconnects, since a turn can register a hook. The pane may over-list but never hides a token with real access |
| `website/src/components/chat/crewmateBubbles.ts` | A Bot's chat: what the transcript draws (`filterCrewmateChat`) and the run / corner rule for its bubbles (`crewmateRunPosition`, `crewmateBubbleClass`) |
| `src/kiro_crew/dashboard/warm_task_brief.py` | Owner-return trigger, the `dashboard.warm_task_brief_away_minutes` away time (default 30) from the in-memory last-on-screen time with a durable chat-history fallback, durable task-fingerprint claims, one ordinary Bot message (a fixed quiet line, or the gateway-written four-part welcome of `warm_task_brief_welcome.py` with a bounded live PR read; no model call), and stale-result suppression |
| `website/src/pages/chat/CrewmateMessage.tsx` | One Bot message in its chat: the bubble alone, placed by its run position (no author line, no avatar gutter) |
| `website/src/components/chat/CrewmateTimeDivider.tsx` | A Bot's chat: the time line between messages, drawn above a message 5 minutes or more after the one above it (`opensTimeGroup`, `withTimeBreak`) |

Crew creation reports `409 agent_exists` for both an existing name and a
concurrent name collision. The member-titled form uses its translated duplicate
message only for that status and code together. Other conflicts, including
memory and template-ownership failures, retain the API error message; missing
or malformed codes are not guessed to mean a duplicate. Failed creation leaves
the form open with its entered name and selected template intact.

A create answers `{ok, name, memory_store, member_id}`: `name` is the config key
the crew was given and `member_id` its immutable identity. A caller that can lose
that answer (a dropped connection, a gateway restart) names the create with a
UUID it mints, `request_id` (absent or `null` names nothing; any other value that
is not a UUID string is `400 invalid_request_id`). Once that create has finished,
the server records the id in the new member's directory
(`members/<slug>/create_request.json`, `members.mark_create_request`). The
reconcile path for a lost answer is to send the same name with the same
`request_id` again. If the first create landed, the repeat answers `200` with
that same identity and writes nothing; if it never landed, the repeat is the
create. `409 agent_exists` means no record names that request: the first create
has not finished yet or could not record the id, or another crew holds the name;
the caller retries later or reads the roster. A repeat with no `request_id`, or
another one, is `409 agent_exists` as before.
The greeting stays server-owned: the first-greeting record is written before the
request record, so a caller acting on a `200` repeat finds the greeting owed as
the first answer would have, and the repeat itself records and starts nothing
(the welcome below).
The New Bot dialog sends no `request_id` yet and reconciles a lost answer from
the roster (below).

## Execution-choice catalog

`GET /api/agents/catalog` lists configured members and discovered shared templates
without enrolling, pruning or allocating a member. Its one write is the owner's:
the owner's own fetch runs `reset_dangling_default_agent()` over a complete
snapshot, which may reset a `default_agent` whose template is gone. Any other caller's
fetch never writes config. Each row carries an explicit
`selection_kind` (`member` or `template`); a member and template with the same name
remain separate choices. This projection grants no execution or memory authority.
Member rows retain the existing roster's field allowlist and redaction rules.
Template rows expose only name, kind, scope, provider-template name, description
and source; they do not claim a member memory binding or expose spec paths.

Project discovery uses only the requesting chat's project, selected through
`X-Session-Key`. An unscoped chat or a request without a chat key never borrows
another slot's project. On a read of a chat by the owner or an admitted Shared
Crew teammate (whom `GET /api/chat/slots` already answers all three, as stored)
the answer also carries `session_source`, that chat's `agent`, `agent_kind` and `project`
exactly as its slot held them in the same step the scope was read ('' for
none), so a caller can pair a template's `scope` with the agent and the
directory it was listed for; any other reader, a relayed pane and a read with no
chat key get none. An unknown slot and an app request for a foreign slot
return `404 slot_not_found`. A request that names no chat may name a directory
instead with `?project_path=` (the folder settings modal's Default agent picker,
for a folder's own or inherited project directory); it is honoured for the owner
only. It goes through the shared file-path screen first (an untrusted UNC share
is refused before anything resolves it, and a refusal is SEL-audited as
`agents.catalog` denied), then through the folder `project_dir` validator
(absolute, not sensitive, an existing directory); a path that fails lists the
global templates only. Project templates shadow same-named global templates
according to discovery's existing execution precedence, not member-name precedence.

Private copies and the runtime's two background-only specs, `kirocrew-lite` and
`kirocrew-guest` (`_BACKGROUND_ONLY_FILES`, matched on
the owned file, so a project checkout's own same-named spec stays an ordinary
choice) are withheld from standalone choices. The primary `kirocrew` spec is
offered and leads the template rows: a chat session is a template choice, and the
main managed agent is the default one. This is deliberately narrower than the sync
route's exclusion, which decides enrolment as a crew member, a different question:
the sync enrols no `source == "kirocrew"` spec, no other managed spec
(`kirocrew_owned`: conductor, worker, knowledge, research, heartbeat, ...) and no
generated internal spec (`is_internal_agent_spec`: a derived `<agent>--readonly`
side-turn spec, a skill-view alias), because each is a template the runtime spawns,
not a Bot: a row written for one would sit on the shared `default` memory store as a
Bot nobody created, and the startup prune never removes a `kirocrew_owned` row. In
the catalog those shipped specs are ordinary template rows.
Lineage is read strictly in addition to discovery's optional display enrichment:
an unreadable lineage file cannot make a private copy appear shared. Discovery,
config or lineage failure returns `503 agent_catalog_unavailable`, not a partial
success that looks like an empty catalog. Existing member records remain listed
when their template is absent, and querying the catalog leaves their configuration
and memory unchanged (apart from the owner's dangling-default reset above). The member-management API (`/api/agents`) and the
synchronization route (`POST /api/agents/sync`) retain their contracts, but the
dashboard pickers no longer call sync: `useAgents` reads the catalog, so opening a
chat, the schedule form or the channel page enrols nothing. The hook returns the
typed list as `choices` (the chat agent pop-up renders it grouped under
**Custom agents** then **Bots** -- the template group leads because a session
created without a Bot runs the default template, so the group holding the way
back from any switch is read first -- each member row wearing the same avatar the
roster draws for it, the origin badge dropped because the header already says what
a row is, and the custom-agents group carrying a one-sentence hint saying what a
custom agent is -- a reusable agent setup -- and nothing about where it runs) and
the same list folded to one row per name, member first, as `agents` for the
name-only consumers (cron `agent_id`, channel and project bindings, the cycle
shortcuts). The pop-up draws the group headers and the custom-agents hint only when it
lists more than one kind: a header that separates nothing is chrome, and the hint
contrasts a template against a Bot the list must then be showing. The folded
rows keep their `selection_kind`. `AgentSelector` (the shared roster picker) always
renders its rows flat; the schedule job form splits the kinds itself with a **Runs
as** switch (Custom agent / Bot) and hands the selector one kind at a time.
A template pick stores the bare template name -- the backend's name-first
resolution runs an unaliased template on `default_workspace` and Global memory, so
no cron contract changes. Unless the config key
`dashboard.crewmates_in_agent_picker` is on (off by default, read from the shared
`/api/config/kirocrew` query), `useAgents.ts` withholds from `choices` every member
row a listed template already COVERS (`withoutCoveredCrewmates`): the member has no
memory of its own (`memory_store` is `default`), runs a listed template, and has
nothing of its own. Its row shows the first part: its workspace is
`default_workspace` (read from the same query), it pins no model (`auto` pins
nothing) and no reasoning effort, and it has no display name, no triggers and no
description other than the template's own (the one a template enrolled through
`POST /api/agents/sync` carries). The catalog answers for the rest with the member
row's `own_setup` bool (`agent_catalog._own_setup`, sent on shared-store member
rows only): `true` when the member has permanent rules, a goal or a briefing on
disk, or a harness (`acp_backend`), worker model or effort, or `approval_mode`
of its own, and also when one of those records cannot be
read. Own skills need no check: adding one forks the member onto a private copy,
which the catalog never lists as a template. A member with nothing of its own is
the template under another name (the built-in `default` crew is this case).
Shared memory on a listed template alone does not cover: a template pick runs on
`default_workspace` with no member identity or permanent rules, so a member set up
for its own work on the shared store (its own workspace, description, triggers,
rules or briefing) is a different crewmate, and withholding one leaves it
unreachable from any chat. A shared name alone
does not cover: a template pick binds the shared `default` store, so a member with
its own memory stays pickable even beside a template of its name, as does one
running its own private copy, which the catalog never lists as a template.
Withholding those left the agent unreachable from any chat, since neither group
offered it. No Bot is exempt for being "the
default": a session created without a Bot runs the default TEMPLATE, which
the catalog lists as its own row (`default_agent` in the catalog response is
`default_template(config)`) and the badge marks, so the way back from any switch
is that template row. With the key off, a stock install's pop-up therefore lists
the **Custom agents** group with `kirocrew` wearing the default badge, and the
built-in `default` Bot -- shared memory, the `kirocrew` template -- is
withheld as a covered mate.
Turning the key on lists every member; the folded `agents` list and the request
contract below are unaffected either way.
A pick sends `agent_kind` with the name on slot create and on
`/api/chat/slots/{slot}/agent`; the slot stores the committed kind, persists it with
the other slot-owned metadata (`SLOT_OWNED_META_KEYS`, so a restart restores a
template pick as a template pick and a later name-only pick retracts it) and the list
projection exposes it, so a same-name member and template are distinct sessions. A
local switch publishes the name and kind together and writes them to history in one
operation; a history write that fails rolls the selection back and answers 503
`history_unavailable` (`chat_api/agent_switch.py`), so a restart never restores a pair
that was not saved. A remote dispatch create carries the kind across the gateway
boundary (`handlers/remote_dispatch_routes.py`, `agent_kind` `""` or `"template"`). A
member DM thread's pin covers the namespace too: the same name picked as a template
is refused like any other re-bind (`409 member_thread_agent_pinned`).
Request and error contract: [learn-cron-dashboard](learn-cron-dashboard.md) → Chat.
The stamp also decides the RUNTIME read of a slot with no execution record yet
(`resolve_session_agent_bindings(..., agent_kind=slot.agent_kind)`): the owner's
create writes the record at once, but a non-owner create (an app token) leaves
the first send -- and the eager spawn -- to resolve from the stamp alone, and a
`template` stamp must never resolve a same-named Bot's store and pin. A
record, once written, stays authoritative. The kind is part of every binding
tuple the race guards compare (`_slot_binding`, `_current_binding`, the
agent-conflict compare), so a kind change is a binding change. The store in `_slot_binding` is compared by the store it names (`named_store_or_empty`), because the agent switch commits the global store as `"default"` and the first turn's admission writes it back as `""`: a message sent while a switched chat's eager start is still running changes only that spelling, and must not tear down the session it is about to use.

An app's session never runs as a Bot. The owner approves the paths an app may
call (`permissions.api`), never a Bot, so owning a session gives an app no claim
on what is a Bot's own: its memory store, and its chat with the Permissions
that chat takes. `apps.cron_sdk` and `apps.spawn_sdk` hold the same rule for a
job and a background run, and `apps.agent_turn_sdk` for an app's agent turn:
`ctx.turns.run` refuses, before any session opens and with one `agent_turn` denial
row, every agent that is not one of the app's own (`<app>--<agent>.json`), a Bot's
key included, and every session `ctx.turns` opens claims `crew_agent=""`, so a name an app's
agent shares with a Bot's row stays the app's template
([app-kit-platform](app-kit-platform.md), "Agent turns"). The HTTP entries hold it for every caller with an
app claim (an app token, or an agent running in an app's session, scheduled run
or background run): `POST /api/crons` and the `cron_add` tool behind
`POST /api/crons/tools` refuse a create whose `agent` or `member_id` selects a
Bot's own (`cron_service.identity.app_schedule_names_bot`), and
`POST /api/spawn` refuses a run that `crew` / `target_member`, or the parent
session it names, would make a Bot's (`messaging_api/spawn._app_bot_spawn_refusal`).
Both judge the execution the create would store with `execution_context.is_bot_own_execution`,
and both let a caller that already runs as that Bot go on as itself
(`execution_context.is_same_bot`: the same named store, or on the shared store a
`member` selection of the same name).
What counts is one test, `execution_context.is_bot_own_execution`, on an
execution record: a record bound to a store other than the shared one counts
whatever its kind (a Bot's id or not, `member` or `template`), and a `member`
record on the shared store counts when it carries a Bot's id or its chat runs
on the conductor (a Bot with its own file). A record of either kind whose
template is a Bot's own file (`mate_worker.is_mate_owned_agent`) counts too:
that file carries the Bot's prompt, servers and tools.
`slot_ownership.selects_bot_identity` answers True for bindings that run a
Bot's own file in either namespace, answers with that test whenever the
resolved bindings carry a record, and applies it to a `config.agents` row with
no record: bound to a store other than the shared one, or chatting on the
conductor. A record on the
shared store with a plain template -- the reserved `default` row, a row the
agent sync wrote -- has nothing of its own to give: it names a template with a
workspace and a model pin on the memory a template session already has, so an
app that sends `default` as its agent, or as `model` on
`/v1/chat/completions`, runs as before. Turn admission is the floor
(`chat_turn/app_agent_binding.app_session_selects_bot`, called from
`_turn_admit` before the store is attached or a record is written): on a slot
with an app (`slot._app`) the turn ends on one error row, with the
`app_agent_refused` kind so the dashboard offers no Resume. That covers a name
stamped by any route and a record written earlier, by anyone; it starts no
provider, and the eager start stands down on the same test. A `template` stamp
on a name a Bot shares still runs the template, unless that name is the Bot's
own file. The four routes that take an
agent name from an app answer the request itself with the 404 an app gets for
anything it may not reach (`slot_ownership.app_names_bot`; request contract in
[learn-cron-dashboard](learn-cron-dashboard.md) → Chat). Each judges an app's
agent by one rule, `slot_ownership.app_agent_refusal`, which `POST /api/chat/slots`,
the agent switch, `app_names_bot` and `ctx.chat_slots.open(agent=)` share: bindings
that run as a Bot's own are `BOT_IDENTITY_DENIED`, and a config that cannot say
whether they do is `AGENT_CHECK_UNAVAILABLE`. That second answer covers no config
loaded, and a load that could not read the rows that name the Bots
(`bot_rows_unreadable`: `config.json` or `config.local.json` present but unparseable
and loaded as defaults, `_base_unreadable` / `_overlay_unreadable`, or this read
discarding the `agents` section). Defaults hold no Bot rows, so judging on them would
read any Bot's name as an agent nothing knows; where the loader serves the endorsed
copy of an unparseable file (the sealed hosts), the read succeeds and the agent is
judged on that copy. A load or resolution that raises refuses an app's agent the same
way on each of them. That second answer is asked only of an agent the app NAMED (the
rule's `named` flag): the default template a create or an agent switch stamps when the
request names none comes from the defaults themselves, a re-POST of a slot the app
already holds changes no agent, and a send naming the agent already on the app's own
slot names nothing new (`app_names_bot`'s `stamped_agent`), so each of those is judged
on the Bot half alone and an app's agentless chats keep opening while the file is
broken. Each refusal writes one app-isolation denial row. A caller
with no app is not judged by this rule, so the owner's choice is unchanged. Turn
admission keeps judging the turn's own bindings: on such a config they carry no Bot
row and no Bot store, so the turn does not run as the Bot, and a Bot's own file is
still caught by `is_mate_owned_agent`, which reads no config. A person's own
session, and a Bot's thread an app reaches through `sessionApproval` with the
`memberThreads` scope, are not the app's sessions and are not judged here.

An app token is not the owner on the run routes either. `POST /api/spawn` from
an app token is held to what `apps.spawn_sdk` holds an app's run to
(`messaging_api/spawn._app_token_spawn_refusal`): it names an agent, the route
hands the manager the app so the gate proves the agent is the app's own, judges
the spawn under the app's profile and records the run under the app, and a
parent session must be the app's own
(`run_control._app_token_parent_refusal`, by
`token_auth_callers.app_owner_of_session_key`). The key's namespace decides
ownership: cron jobs and subagent runs use only their own registries; a
`dashboard:` key requires its named slot to have no linked session; other keys
require an exact `linked_session_key` match. A slot name cannot grant ownership
of a cron or subagent key. The per-run routes and the live half
of the listing then reach only a run recorded under that app
([subagent](subagent.md) → Properties). A job an app created takes nothing of a
Bot's at fire time: a name it stores that is a Bot's own row is dispatched as a
template, not collapsed onto the Bot's agent, workspace and crew identity
(`cron_fire._app_job_names_bot`, for the single run and for each
`agent_sequence` step). A job that captured a Bot's execution before the
create refused it, or that stores a name which is a Bot's own file, is refused
when it fires (`cron_fire._app_job_runs_as_bot`,
`fire_time_denied`, so it does not feed the auto-pause counter).

## Template names the harness cannot activate

A Bot's private copy is named after the Bot, and a published or
created template after the user's choice. Three name classes are taken before
either lookup runs: a Windows device basename (`CON`, `NUL`, ...), a stem the
runtime rebuilds on boot (`OWNED_KIRO_AGENT_FILES`, present or not), and an id
the KAS engine keeps for itself (`agent_files.KAS_RESERVED_AGENT_IDS`:
`default` plus the built-in mode ids `vibe`, `spec`, `quick-spec`, `bug-fix`,
`plan`, `autonomous`). The last class exists because the seeded first Bot
is itself named `default`, and because kiro-cli's v3 engine accepts a
`customAgents` batch under any of those ids without an error and then does not
run it: `default` is left out of `availableModes`, so `session/set_mode` finds
nothing to switch to; a built-in id keeps the engine's own definition
(`origin: bundled`), so `set_mode` would activate the built-in with the
Bot's name on it. Measured on kiro-cli 2.23.0, with each injected entry
carrying a distinctive description: every case variant (`Default`, `Vibe`,
`PLAN`) and every collision with an on-disk `~/.kiro/agents/<id>.json`
(`kirocrew-conductor`) registered the client entry (`origin: client`, the wire
definition replacing the on-disk one), so the match is exact and
case-sensitive. The fork suffixes past a reserved stem (`default-2`), publish
and create refuse it as `400 template_name_reserved_by_engine` (its own code,
so the runtime-owned stems' `template_name_reserved` is not blamed on the
engine). A template that already carries a reserved id -- the seeded `default`
Bot's private copy written before these writers refused it, or a kiro-cli
setup carried over when the operator switches to KAS -- needs no rename: the KAS
wire registers and activates it as `agent_files.kas_wire_agent_id(id)`
(`<id>-crewmate`), and every Crew-side record keeps the Bot's id
([acp-client](acp-client.md), Guard (C)). The dashboard renders the
refusal in the user's language inside the dialog that sent the name
(`pages.overview.agentTemplatesTab.err_name_reserved`), naming the typed name.

## Custom agents tab

The **Abilities** section of the Bot editor (section key `builtFrom`) is the
**capabilities view**: "What *&lt;Bot&gt;* can do", split into two bands —
**Comes with** (read-only: what the worker base, `kirocrew-mate-worker`,
provides) and **Added to** (what the Bot's own file adds beyond that base).
Both list tools, MCP servers, skills and resources, partitioned by each
capability row's `state` (`inherited` → Comes with, `local` → Added to). The
**Resources** group holds every `resources` entry the worker loads that is not
a skill (a `file://` document or glob, such as the base's steering glob or a
file an add copied in), named by its path, and every knowledge-base object, named
`<type>:<name>`; an add copies such an object as written and the worker spec
carries it (`agent-spec-fields.md`, Resources). An added row that names
a stored row carries **Remove**, which goes through the capabilities `remove`
op. A refused Remove says why under the band, never as the code: a
`stale_revision` re-reads the view and asks for Remove again, and any other code
reads as the sentence Add abilities shows for it (`workerKitErrors.ts`). A
name in the file's own `skills` list counts as stored: an add copies that list
as written, so an entry can outlive the agent that listed it, and a
`skills` remove drops the named entry from the list along with any catalog skill
of that key, leaving every other entry (`mate_capabilities._drop_listed_skills`).
The view flags every `skills` row the list names `listed`, and lists a name
with no catalog row as a row of its own, so a capabilities card can name it.
The card's snapshot keeps the flag, and a removal of a `listed` row has no Undo
(`listed_skill_entry`), because a `set` writes catalog skills only and would not
put the list entry back. The Added band's **Tool settings** group lists each
tool whose `toolsSettings` entry the file adds beyond the worker base
(`mate_spec_policy.without_held`), one row per tool naming, in words, the tool
and the keys it sets: the terminal tool (any kiro-cli spelling of `shell`) reads
**Terminal**, `deniedCommands` reads *blocked commands* and `allowedCommands`
*allowed commands*; any other tool or key shows as the file names it. Its
**Remove** confirm names the row in the same words ("Remove “Terminal: blocked
commands”?"), says that what the settings allowed goes back to the Bot's
approvals, and that the removal is saved at once.
Its **Remove** sends a `toolsSettings` `remove` op, which only this in-place
path accepts: it takes that tool's whole entry out of the file
(`mate_capabilities._drop_tools_settings`), so the worker's next session carries
none of it, limits and grants alike: for the terminal tool no `deniedCommands`
and no `spec-unjudged-denies` hold. An entry the upgrade move or its startup
repair carried (`mate_restriction_carry.carry_restrictions`) is listed the same
way; once removed nothing writes it back, since the repair checks a Bot once
(`policy_checked`). The route is the owner's alone, and a
capabilities card that names `toolsSettings` is refused at validation, so no
agent lifts a limit this way. Approvals are configured in the
**Approvals** section, never here. The Bot's
**behavior directions** appear with **Remove**, which clears its single directions
slot. **Add abilities** sits on the same page, under the bands
(see "Adding abilities to a Bot" below). General shows the section's name
with **View abilities**, which opens it. The **Custom agents**
tab under Customize (page title and sidebar label; route `/capabilities`) is the
other half: it manages the shared templates themselves — "custom agents" in every
user-facing string, the agents a chat or a Bot copies abilities from — the files
under `~/.kiro/agents/` a chat or a Bot runs. The tab sits flat in the pane like
the Bots tab: no card, no title row (the rail tab and the page title
already say "Custom agents"), one toolbar row with the filter on the left (it
matches a row's name, description, package, source and the names of the MCP
servers its spec lists, ignoring case) and the **New custom agent** primary
button on its right (the Skills tab's rhythm),
then the list and detail panes. The roster on the Bots tab likewise shows
no page-level private-memory notice and no "New sessions use" default picker
any more; the default Bot is still marked by its badge on the card / row (a
status stamp, nothing more — a badge that carried a verb ate the card's own name
on a 290px card), and the toolbar carries, once a second Bot exists, a
**Change default Bot ›** link beside the view toggle — its title is the
control's own sentence — to the Default Bot row, ringed on arrival through
`useSettingHighlight`'s late-mount anchor `default-crewmate`; and the
per-binding memory tips stay. The default itself is changed in
Settings → Developer → Kiro Crew config (`KiroCrewCfgTab`), whose agents table
already badges the default: a "Default bot" select (`pages.overview.kiroCrewCfgTab.default_crewmate` in `en.manual.json`), rendered whenever a
Bot exists (the roster link deep-links here even with one), calls
`PUT /api/config/default-agent` and reports a refusal in
an inline `ErrorNotice` beside itself — the table below it keeps the previous
badge until the write lands, so the page never shows a default it did not set.

`PUT /api/config/default-agent` writes one of two defaults, told apart by the
namespace the picker chose the name in (`agent_kind`, as the create and switch
routes take it). A name in the template namespace, or one that is no Bot
alias, is the **default for new sessions**: the template a session created
without a Bot runs. It is written to `agent.default_agent`
(`default_template` reads it back), enrolls no Bot, and is logged as a
`default_template.write` SEL event. It must be an installed user-level
template the picker offers: a project agent, a background-only managed spec and
a name nothing installs answer `400 default_template_not_installed`; an app's
agent answers `409 app_registered_template` (the app removes the file on
disable); a spec Kiro Crew generates for its own use (`is_internal_agent_spec`,
for example a side turn's `<agent>--readonly` copy) answers
`409 default_template_internal` and is not `default_eligible` on the templates
tab; when `config.local.json`
pins `agent.default_agent` to another name, so the base write would change
nothing a new session reads, `409 default_template_overlaid` names the file to
edit, refused BEFORE the write (a landed base value would take effect,
unrecorded, the day the pin goes). The locked write re-reads the directory
under the agents-spec lock: the same owned file must still declare the name and
still not be a generated spec, else `409 stale_binding` (deleted or renamed
between the probe and the write; when the lock FILE cannot be opened -- a
read-only `~/.kiro/agents`, probed before the lock -- the recheck runs unlocked,
since no writer can change that directory either; a lock that opens but is not
acquired within the bounded wait propagates, since the holder is a writer still
at work); another crew's private copy answers `409
foreign_private_copy`, an unreadable lineage `409 lineage_unverifiable`
(checked strictly in that same lock hold, as every binding writer does). A
Bot alias (`agent_kind` `member`, or an alias name with no namespace) is
the roster's **default Bot** (top-level `default_agent`: the badge, the
undeletable row) and a different setting; a non-alias name in the `member`
namespace answers `400 default_agent_not_alias` and is never rerouted to the
template write. `GET` returns both: `default_agent`, the Bot alias (the
Kiro Crew config tab's select), and `default_template`, the default custom agent
(`default_template(config)`), which the shared `['default-agent']` query reads
so the Schedule page's agent column labels an agent-less job with the
template it runs, never the alias. The
chat picker's **Default for new sessions** row reads and writes the template
default: the execution catalog's `default_agent` IS `default_template(config)`,
the badge marks the template row of that name, the ✓ row names that agent
("`atlas` is the default for new sessions"), and a Bot's chat shows no such
row (a Bot is never the default for a new session) -- a slot stamped
`member`, or one with no kind whose agent the roster lists as a Bot; a
kind-less slot writes with no namespace, so the server routes the name. A default template whose spec is GONE falls back to `kirocrew` at
resolution (`default_template`): "gone" is a removed name in the landed,
complete materialized snapshot that the edition does not supply, the evidence
`reset_dangling_default_agent` acts on; absence alone is not evidence, since a
project checkout or the edition can supply a name the directory never declared.

Every binding writer answers the same `409 lineage_unverifiable` when it cannot
verify whether its target is another crew's private copy: crew create
(`POST /api/agents`), both crew-update paths (`PUT /api/agents/{name}` and `PUT /api/agents` (name in body)), the
default-agent write, fork (`POST /api/agents/detail/{name}/fork`), publish and
reset. Its `error` sentence depends on the
cause, which `_UnverifiableLineage.reason` classifies, because only one cause
clears by itself:
`ambiguous_template_name` (two or more spec files resolve to the target and at
least one resolves under another name, such as a `<target>.json` declaring a
fork-backed name; the sentence lists their paths and asks to keep one or rename
the others),
`ownership_record_unreadable` (the lineage sidecar `agent_model_state.json` is
not a plain JSON object within the reader's size cap, is symlinked or
hard-linked, or refuses the read; the sentence names the file and the error,
asks to restore it, and warns against deleting it, which would make every
private copy read as a shared template) and `read_failed` (any other read
error, including a Windows sharing or lock violation while another process
holds the file open; the sentence keeps the retry hint). The refusal still
fails closed in every case and writes nothing. Files that all declare the
target are not ambiguous to this read: lineage is keyed by the declared name,
whose strict read already found no record, so none of them is a private copy
whichever one runs (`_foreign_private_copy_owner`, the spawn gate's verdict
for the same files). The package twins an installer writes for an agent
several packages ship (`<Package>-<name>.json`, `local-<Package>-<name>.json`)
are therefore bound like one file; which file a session runs is the session
start's question (identical twins start, differing ones need an
`agent.spec_pins` entry). A recorded private copy with twins is still
`foreign_private_copy`.

A binding writer that moves a crew OFF a template with a saved Capabilities
intent is refused `409 capabilities_editor_required` (`require_unmanaged_template`,
rechecked inside the locked rebind), never `409 stale_binding`: the refusal is
by design and repeats on reload, while `stale_binding` means only that the
crew's binding changed under the request. Both crew-update paths answer it with
an `error` that names the template and says to change it in the Capabilities
panel; publish and reset return the bare code.

`GET /api/agents/templates` returns every global discovery row, every
externally controlled string rendered through `_roster_mask` — the control
`GET /api/agents` and the chat catalog apply — so a credential- or
exfil-URL-shaped description, model, package, skill, MCP server name or
reference label arrives as the sentinel, and a row whose `name` or `filename`
would itself be masked is left out (as the catalog leaves it out of the
picker); the delete refusal's `references` list is masked the same way. It
adds two fields. `read_only` is `null` for a template the user owns, or names why it
cannot be edited or deleted here: `package` (the package rewrites the file on
its next install), `runtime` (`OWNED_KIRO_AGENT_FILES`, refreshed by the
runtime, and a spec Kiro Crew generates for its own use,
`is_internal_agent_spec`, such as a side turn's `<agent>--readonly`, rewritten
on its next publication, so the definition PATCH and the delete refuse it with
`409 template_read_only` — and any row with no spec file beneath the agents
directory, such as an edition catalog row whose `filename` is empty or foreign: the runtime
supplies it and no action here has a file to write, so it is never offered an
edit or delete that could only answer 404), `markdown` (a JSON round-trip would lose fields), `private_copy`
(it belongs to one crew's pane, where reset and publish keep its lineage
straight). `used_by` lists what still points at the template — each crew whose
`kiro_agent` resolves it, the default agent (`agent.default_agent`, a TEMPLATE
name; the top-level `default_agent` is a crew alias `load()` normalizes onto
`agents`, and the template that crew runs is already counted as that crew, so
a template merely sharing the alias is not "the default"), the conductor-mode agent
(`agent.crew_mode_agent`, the template every chat switches to when conductor mode
is turned on; the crew-mode migration checks that name only when the setting
changes), each schedule that DISPATCHES it
(through `cron.dispatched_agents_from_disk(loadable_only=True)`, the ONE walk
that encodes the dispatch rule for both this guard and `kirocrew doctor`'s
`job_agent_names_from_disk` wrapper — a multi-entry `agent_sequence` over a
dormant `agent_id`; otherwise the captured `execution_context.template_id`
when the record carries one, which is where the dispatcher reads the template a
job runs (a schedule created from a template chat with no `agent` argument
names its template ONLY there, `agent_id` staying empty), and `agent_id` only
for a legacy record without one; a script or command job over neither; the guard asks only
for records the scheduler could build, since a record with no `schedule` never
fires and must not pin a template, while doctor reads every name on disk; one
row per job), each chat folder whose `default_agent` pins it (what every new
session filed there starts on), each webhook token whose `agent` pins it (its
calls are refused once the agent is gone), each private copy forked from it —
and is the same list the delete guard evaluates, so the tab shows before a
delete what a refusal would say. In the usage line the crews, schedules,
folders and webhooks are links to where they are held (a crew to that
member's pane, a schedule to the Schedule page, a folder to the chat sidebar,
a webhook to the Webhooks page — `referenceHref`), so clearing a reference is
one click away rather than a hunt; the default, the conductor-mode use and the
private-copies count are plain text. In the refusal dialog every row but two
has an Open link (a private copy to its crew's pane): the default, changed in
the default-template bar on the same tab, and the conductor-mode use, whose
row names the config key `agent.crew_mode_agent` because no Settings row edits
it. The folder pins are snapshotted from the
dashboard's folder store on the event loop (`state.read_folders`) before the
roster is built in the discovery executor. An open chat slot that picked the
template (`agent_kind: "template"`) is deliberately NOT a reference: a slot is
a conversation on screen, not a configuration that redirects future work, and
a guard whose answer depended on which tabs are open in which window could not
be reasoned about from the roster — the decision and its consequence are
stated in the module docstring of `handlers/agent_templates.py`.

The response also carries `agents_folder`: the agents directory, written from
home with `~` when it sits under home (`side_readonly_spec._home_relative`).
`KIRO_HOME` and a pod gateway move that directory away from `~/.kiro/agents`,
so the tab's copy names this value wherever it points at a file there: the
template header, the delete confirm, the New dialog and **Files not shown**.
After a failed roster read the New dialog leaves its intro out instead.

Beside `templates` the response carries `unlisted`: every spec file in the
agents directory that backs no row although its stem stays taken. A create
checks the stem of EVERY spec file, readable or not, while discovery lists
only a file that reads and keeps one row per declared name; this list is
what gives a create refused `409 name_taken` by such a file something on the
tab to open, rename or delete (`handlers/agent_templates_unlisted.py`). Each entry is
`{filename, stem, reason, deletable}`. `reason` is `unreadable` (the hardened
reader refused the file: it does not parse, is not an object, is over the size
cap, or is a link the reader will not follow; or its read raises, as a document
nested past the JSON parser's depth raises `RecursionError`, which discovery
skips too; or it reads but building its row raises, which discovery skips at
DEBUG too, so it fails neither the roster nor
a create or delete of another name; such a file still takes the name it
declares, which the create's taken check counts beside the stem, so its entry
carries that name as `declared_name`) or `duplicate_name` (it reads
but declares a name another listed file holds, named by `declared_name` and
`listed_as`; discovery logs dropping such a plain file at WARNING naming both
files, as it already did for two different packages). The files the roster
leaves out on purpose stay out: an app launch copy, an AppleDouble sidecar,
the runtime's own spec files (a create refuses those names as reserved before
it checks for a taken one), the same-package twin a locally published package
ships beside its listed file (`{package}-{name}.json` and
`local-{package}-{name}.json`, which discovery drops at DEBUG and the package
manager owns), a file whose filename would be masked, and a duplicate whose
declared name would be (an unreadable file whose declared name would be masked
is still listed, without `declared_name`, since its stem stays taken).
`deletable` says whether `DELETE /api/agents/detail/{stem}` reaches
that file alone: a `.json` file directly beneath the agents directory that is
not read-only, which for an unreadable file means no spec that reads answers
to its stem, and for a duplicate means its stem reaches no other file and the
file listed for its name still holds that name once it goes (below). The
delete reaches an unreadable file by its exact stem only, and only when no
spec that reads answers to the name. It classifies a file that does not parse
without its contents (its filename for a runtime or markdown file, the fork
sidecar for a private copy) and keeps the reference guard over that one name.
A file that reads but yields no row is classified and guarded by the name it
declares as well: the fork sidecar and every reference to either name are
checked, and the package discovery's filename rule reads from that name
(`Pkg-helper.json` declaring `helper`) makes it read-only, so it is listed
as not deletable and its delete is `409 template_read_only`. When another
listed file still declares the name a deleted file declares (`atlas_v2.json`
declaring `atlas` beside `atlas.json`, or an unreadable `odd.json` declaring
`zeta` beside `zeta.json`), that name stays with the listed file: the
reference guard counts the deleted file's stem alone, since a crew, folder or
schedule naming the declared name still resolves, and the delete keeps that
name's sidecar entry (`model_managed`, `cc_model`), which is the listed
file's. So are that name's saved capabilities: the
`409 capabilities_editor_required` refusal asks about the deleted file's stem
alone then. When the name goes with the deleted file instead, its saved
capabilities refuse the delete as well, checked under the spec lock where that
is decided, so a listed file removed after the tab offered the delete cannot
let them be pruned. Another file counts only when it still holds the name once the
deleted file goes. A symlink that ends at the deleted file reads it and
dangles after the rename, so it holds nothing; when the deleted file is itself
a symlink, the regular file at its target survives and counts, and another
link to that target is taken to read through the deleted one (a hard link
never reads as a spec: the reader refuses a hardlinked inode). A markdown spec
holds the name only while every configured host reads the
markdown form (`ACP_BACKENDS_MARKDOWN_AGENT_SPECS`, judged over
`agent.acp_backend`, `agent.member_acp_backend` and each crewmate's harness
pin, an unstartable pin counting as a host that does not): the other hosts
load JSON specs alone, so on them the name would reach no spec. Beside a file
that holds nothing, the guard counts the declared name too, and a delete that
goes ahead drops that name's sidecar entry. The roster applies the same rule
(`holds_once_retired`, which the delete's `_declared_elsewhere` calls) to the
file it lists for a duplicate's name: when that file holds nothing once the
duplicate goes, the duplicate is listed as not deletable, since its confirm
says the listed file and the agent of the name stay as they are. The name
stays with the deleted file as well when `agent.spec_pins` picks it for that
name, by naming it or a symlink whose chain ends where it ends (when the
deleted file is itself a link, another link to its target counts too, as
above; a pin that does not resolve picks nothing): every
session of the name runs the pinned file whichever one the roster lists, and
deleting it would leave a pin that names no file, so every session of the name
refused. Such an entry is listed as not deletable, and its delete guards the
declared name too (a crew bound to it answers `409 template_referenced`). The delete
re-checks under the spec lock that the file is still there and still
unreadable: one that reads by then is `404`, and a spec that reads and
answers to the name landing meanwhile is `409 ambiguous_template_name`. A
create refused because such a file holds the name, by its stem or, when no
row is labelled with the name, by the name a file that reads but yields no
row declares, answers `409 name_taken` with that entry as `unlisted` and an
`error` naming the file in the agents directory it scanned (written from home
with `~` when the directory sits under home, else in full, as `KIRO_HOME` and a
pod gateway can place it) and why the list does not show it. A listed file also holds its stem when the row carries the
other name the file declares (a copy saved as `src-custom.json` that still
declares `src` is the row `src`, and `src-custom` is taken): a create of that
stem answers `409 name_taken` with `listed: {filename, name}` and an `error`
naming the file and the row. A name a row is labelled with keeps the plain
refusal, even when a hidden file's stem is that name too: freeing the hidden
file would not free a name the row still declares. The tab renders the list as **Files not shown** beneath
the template list, outside its listbox and unfiltered (and beneath the empty
state when no template is listed), each entry with its reason and either
**Delete file**, after a confirm naming the file (a duplicate's confirm also
names the listed file and the agent of its declared name, which stay as they
are, and the stem that becomes free; a `409 template_referenced`
opens the same reference dialog a row's delete opens, any other refusal is
reported beside the entries), or the instruction to rename or delete the file
by hand; the create dialog names the file that holds a refused name, and
the row it is listed as when that is set (`UnlistedSpecFiles.tsx`,
`AgentTemplatesTab.tsx`).

The delete guard's reference check and unlink are ONE off-loop critical
section under every lock the reference stores' writers take — the shape
`_unlink_copy_unless_referenced` in `dashboard/agent_admin/template_lineage.py` established. The
folder store lock is held across the whole section (`state.hold_folders`, a
snapshot-handing hold that may hop off the loop, added for this), so no folder
pin can commit between the check and the unlink; inside it, the `config.json`
advisory lock and, nested, the `config.local.json` overlay's own lock are held
through `update_config_locked` (writing nothing), which is cross-process — a
CLI `config set` or another gateway is excluded, not just this loop's
handlers — and the EFFECTIVE config (base with the overlay merged) plus the
fork sidecar (whose writers run inside the same config hold) are read under
them; the spec lock wraps the unlink itself. Nothing in the section runs on
the loop, and both mutations — the create's write and the delete's section —
run through `drained_to_thread`, so a request cancelled mid-write drains the
worker before the locks unwind: the file is never committed while the cache
refresh, the dangling-reference report and the audit row are abandoned. The
create's locked check re-scans by stem AND declared name (`_find_infos`), so
a package install landing `Pkg-foo.json` declaring `foo` after the pre-lock
probe refuses `foo.json` (`409 name_taken`) instead of writing an ambiguous
name.
Webhook tokens are read inside the section and their WRITERS commit under
the same spec lock: `hooks._commit_pinned_token` re-verifies the pinned agent
inside `agents_spec_lock` before `token_store().create` / `.update` (a re-pin;
a label or enabled change has nothing to serialize with), so a mint cannot
validate against a file the delete is about to remove — the lock order (spec
lock, then the token store's file lock) matches the delete's. Schedules are
pinned the same way, with the scheduler's OWN lock: the store's cross-process
advisory lock (`.crons.lock`, the ONE implementation `cron.cron_store_lock`,
which `CronService._file_lock` and so every store mutator delegates to) is
held from the walk that finds no dispatching job through the rename, innermost
in the delete's order (folder hold → config → overlay → spec lock → store
lock; the scheduler's writers take only the store lock, so no inversion), so a
schedule cannot be saved against the template between the check and the file
going. The hold is bounded like the mutators' (`CronStoreBusy` after the spin
budget → `503 schedule_store_busy`, nothing unlinked, retryable). A writer that
bypasses the lock (a hand edit) is still caught observably: once the file is
renamed the store is re-read, and a schedule that landed anyway is named in a
WARNING and a SEL row (`agent_templates.delete`, outcome `dangling_reference`,
the holders in `resources`), so the operator can repoint it before it fires. A
`crons.json` that is PRESENT but unreadable is
not "no schedules": `cron.dispatched_agents_from_disk` raises
`CronStoreUnreadable` and the delete answers `503 schedule_store_unreadable`
with nothing unlinked, since a repaired store brings its jobs back naming
whatever they named — but only BEFORE the unlink: once the file is gone the
post-delete re-read can only WARN (the delete has happened, and the client
must not hear "failed" about a file that is gone). The unlink itself is a
rename: the spec is retired to a one-deep tombstone beside itself,
`<name>.json.bak.<epoch>` (`_tombstone`: the rename to a fresh grave comes
first — a same-second twin gets a `.<n>` suffix — and earlier graves of the same
file go only after it succeeded, so a refused rename leaves both the live file
and the previous recovery copy in place; the sweep matches a genuine grave only,
`<name>.bak.<digits>[.<digits>]`, never a spec — a glob's `*` crosses dots, and
`foo.json.bak.5` is a legal template name written to `foo.json.bak.5.json`), a suffix discovery never reads and the agents-directory
janitor already treats as an aged backup (swept only when `agent.sweep_agents_backups`
is on, 14 days after the delete: a rename keeps the mtime the janitor ages a
backup by, so `_tombstone` stamps it just before the rename, skipping a
symlinked spec; a spec whose stamp is refused, such as another user's file we
cannot write, is renamed untouched, so its grave keeps its last-edit age), so the tab's one
irreversible action
is undoable by hand; the SEL row names the tombstone. A row's `filename` is a discovery string,
never a path: the
delete resolves it only as a plain basename to a regular file directly under
the agents directory (`_spec_file_beneath`, checked before the locks and
again under the spec lock) and answers 404 otherwise, so an edition catalog
row carrying an absolute or traversing `filename` names nothing to unlink.
A symlink loop names no regular file either (Python 3.12's pathlib reports
one with `RuntimeError`, which the check treats like `OSError`): it is listed
as `unreadable` and not deletable, and its delete answers 404.
The name is resolved the same way a PATCH resolves it — `_find_infos` walks
the raw spec files (`iter_agent_spec_files`, the walk
`_agent_detail_candidates` uses), never the deduplicated roster, and returns
EVERY file that reaches the name (by declared `name` or by stem); the delete
answers `409 ambiguous_template_name` when more than one does, never the
first hit: `foo.json` declaring `bar` beside `bar.json` declaring `baz` would
otherwise let a delete of `bar` unlink whichever file the scan listed first,
and two files both declaring `bar` — which the roster collapses to one row —
would let it unlink the survivor as if it were alone. A row pairs a name with a filename, and both are
provider strings, so under the spec lock the FILE decides: it is re-read
(`_read_agent_spec`) and classified from its own contents the way discovery and
the definition PATCH classify a file (`_global_agent_info` plus the fork
sidecar); the requested name must be one the file itself answers to (declared
name or stem, else 404), the ambiguity check is RE-RUN under the lock (the
name must still reach exactly the file about to go — a second claimant landing
after the probe, a package install say, is `409 ambiguous_template_name`, not
an unlink of the user's own file), the file must be deletable from this tab
(else `409 template_read_only` with the file's reason), and the file's own
declared name joins the aliases the reference guard evaluates. An edition row saying `rogue`
over `victim.json`, or calling a package file plain, unlinks nothing.
Create applies the same two-layer binding check before writing:
a name bound only in the overlay is refused (`409 name_bound`) like one bound
in the base, and a duplicate re-reads its SOURCE inside the spec lock (the
fork/publish shape) so a save that lands between the pre-lock probe and the
write is what gets copied. Both mutations also keep the DISPATCH snapshot
(`_materialized_kiro_agent`, what "Chat with this custom agent" and every
template-bound turn resolve through) current, not only the roster cache: a
create publishes the new name at once (`publish_materialized_agents`, a
loop-safe set union) and then schedules the off-loop rescan, so a slot created
before the rescan lands is not normalized — and durably stored — onto the
default agent; a delete AWAITS an off-loop `refresh_materialized_agents`
before answering, since a removal has no publish shortcut and a deferred
rescan would leave the deleted name bindable until it ran. A successful create or delete emits its own
operation-labelled SEL line (`agent_templates.create` / `.delete`, outcome
`ok`) beside the middleware's request-level record; the owner gate logs only
denials.

The tab groups rows as Mine / Bots with their own copy / From packages /
Built-in (`pages.overview.agentTemplatesTab.group_private_copies`; the group
carries a one-line gloss under its heading, `group_private_copies_hint`), and a
private-copy row is described in the tab's own words — "Mate X’s own copy
of Y" (`override_line`) — not the fork-written "private copy" sentence, so one
object has one name on one screen. Its read-only lead is "Mate's own copy"
(`read_only_lead_private_copy`), and Duplicate yields "Your custom agent"
(`your_template`), an editable custom agent of the user's own. The shared
`lib.templateSource` badge the crew's **Built from** pane shows for the same
file still reads "Mate override" (`lib.templateSource.private_copy` in
`lib/templateSource.ts`). The tab lets an owned template's description, model,
prompt, tools and auto-approved tools be edited as one draft saved through the
detail PATCH — sending ONLY the keys the draft changed against its baseline
(tools and their marks together), because every key the server receives is a
statement: a non-empty `model` is read as an explicit pin and flips a managed
template's `model_managed` off, so a prompt-only save must not resend the
concrete model string a managed spec carries (the definition keys are refused on a read-only spec, `409
template_read_only`; when two files claim the name EVERY PATCH — model and
skills included, since each rewrites one file — is `409
ambiguous_template_name`, checked before the locks and again under the spec
lock so a claimant landing after the scan refuses rather than overwrites the
stale match; each tool entry is capped at `MAX_TEMPLATE_TOOL_CHARS`),
and edits skills through the same `AgentSkillsEditor` the crew pane uses.
Skills save on their own and are NOT part of the draft: on each save the tab
writes the returned list into the detail cache (keyed by the name the save was
for) BEFORE invalidating the `['agent-templates']` prefix, so a second toggle
landing in the invalidate-to-refetch window starts from the saved list rather
than the stale one and cannot PATCH the first edit away; the detail query
shares that prefix, so the editor
reseeds from a refetch only while the draft is clean — a dirty draft is never
overwritten by a background refetch. Creating a template is a row switch and
is guarded like one: **New custom agent** asks before discarding a dirty draft,
and a successful create drops the previous draft and baseline BEFORE
selecting the new row, so the reseed runs and Save can never write template
A's edits under template B's name. A successful delete drops the draft and
leaves the detail pane (`closeDetail`), so on a narrow viewport the list
returns instead of an empty detail over a hidden list with no Back control,
and says "Deleted “{{name}}”." in the save bar's slot over the next row — named,
so the line cannot read as describing the row the list selects next. The
tab's own in-app links — a holder in the usage line, **Open Bot**, the
refused-delete dialog's Open — ask the shell's leave gate first
(`useGuardedLeave`, with the target so a link to the current page skips the
ask), since the layout's guard covers only the exits the shell owns; a
`beforeunload` warning is armed while the draft is dirty and only then. The
lazy tab chunk sits inside an `ErrorBoundary` in `CapabilitiesPage`, so a
stale chunk request after a deploy degrades to the tab, not the dashboard.
The read-only rule for a PATCH is decided
from the targeted FILE (its name and declared `name`, classified the way
discovery classifies a row, plus the fork sidecar), never by looking the
declared name up in the deduplicated roster: `atlas.json` beside
`SomePkg-atlas.json` keeps only the package twin there, and a lookup would let
the package file through as if it were the plain one. Resources and MCP
servers are shown read-only — as plain rows, not chips, since a chip reads as
something to click: skills are a computed view over `resources`, and
an MCP server is a capability grant with its own admission path. A detail
PATCH that carries `mcpServers` or `resources` is refused before any file is
read (`400 definition_key_read_only`, `keys` naming them), never answered 200
with the key dropped. Auto-approval
marks are advisory: the governance sanitizer still withholds an entry the
ceiling may speak to. A read-only template's banner leads with a short bold reason
(**From a package** / **Built in** / **Markdown file** / **Bot's own
copy**) so the four states read apart at a glance, carries the reason
once and **Duplicate to edit** beside it; a read-only prompt renders as a
visibly locked dashed block (padlock, `<pre>`), never a disabled textarea that
looks like a normal editor; creating (`POST /api/agents/templates`,
blank or a lineage-free copy of any installed template; a copy of a spec
Kiro Crew generates for its own use drops its owner marker, so it is the
user's own template) refuses a name an
installed spec or a crew binding already resolves, and answers `409
ambiguous_template_name` when two files declare the name — for the SOURCE
too: the pre-lock probe only chooses a path, and under the spec lock the
source name is re-resolved and must reach exactly that file (a second claimant
or a replacement landing after the probe refuses rather than copying a
definition the probe never saw). The detail header
holds two controls — **Chat with this custom agent** and an overflow menu (enroll,
duplicate, delete); **Chat with this custom agent** creates a slot with
`agent_kind: "template"` (its title says it is a one-off chat that creates
nothing; while the draft is dirty it stays enabled and asks the same discard
confirm a row switch does, rather than greying out with the reason in a
title); **Enroll as
Bot** opens a dialog (`EnrollAsBotDialog.tsx`) that does the two steps a Bot
built on a custom agent takes, because `POST /api/agents` refuses both a Bot
named after a template (`template_name_in_use`: the Bot's own file is resolved
under its name) and a create from any template but the built-in worker
(`mate_template_unsupported`). Step one asks for the Bot's name with a free one
filled in (`<agent>-bot`, then `-2`, `-3`, …, skipping every custom agent's name
and every Bot's name and display name) and creates the Bot on the built-in
worker. The form's own check on the name is a hint under the field; a create
the server refused, and a Bot list that could not be read, are each an
`ErrorNotice`. Step two is the Bot editor's
**Add abilities** pane (`WorkerKitPane`) with this agent already picked, so its
abilities are previewed and written only on confirm. Until the add has landed
the pane's own Add is the one primary button and the footer offers only
**Finish without abilities**; it becomes **Done** afterwards, and the dialog cannot
be closed while a create or an add is in flight, so a failed write is seen. The
page then says the Bot has the agent's abilities and that later changes to the
agent do not reach it. Neither that line nor the menu hint says "copy": on this
page "Bots with their own copy" counts Bots that forked the agent's file, and an
enrolled Bot is not one of them. A Bot never carries the
template's name, so the menu row is never disabled as "already enrolled"; it
says what enrolling gives (a Bot with its own
memory and the agent's abilities, which later changes to the agent do not
reach; nothing running). A created Bot invalidates `['kirocrew-agents']`
and `['kirocrewConfig']`: the QueryClient sets `staleTime: Infinity` and
`POST /api/agents` pushes no `refresh` frame, so without it the Bots tab
would keep serving a cached roster that lacks the new mate. The unsaved-changes bar names how many Bots a
save affects and says in one line what a save does and does not reach (save;
new chats use it at once; chats already running keep what they started with) —
the Customize header carries no Apply & Restart button, so nothing on the page
contradicts that line (the button lives on Connections, where MCP server
changes — the edits a running chat cannot see — are made). The save
bar wraps its buttons onto their own row below a readable text-column minimum
rather than crushing the text at a 320px viewport. A successful save is confirmed in the bar's own
place (the bar unmounts; a `role="status"` line takes its slot for a few
seconds, cleared by the next edit or a row switch), and a refused save is
reported IN that bar, in place of the instruction and beside the Save button
that produced it (an
inline `ErrorNotice`, per `errors-use-error-notice`, with the no-hand-off
comment naming the unsaved draft;
cleared by Discard — which, while the draft is dirty, asks the same
"Discard unsaved changes?" a row switch does, so one click cannot erase a long
prompt edit for good — a later success or a row switch): the pane above scrolls
and the bar does not, so a notice at the top of the pane would be off-screen
for anyone who was editing the prompt or tools. A rejected detail read
renders its `ErrorNotice` ahead of the loading state (the draft stays null on a
rejection, so a draft-gated loading branch would mask the error); MCP server
rows render only string-valued `url` / `command` / `type` fields, since a spec
is a hand-editable file. The skills editor carries its own heading, so the tab
adds none over it. A tool pill is three legible parts — the name, a worded
state tag (`auto-approve ✓` / `asks first`, with a switch glyph and the
shared button recipe — strong border, shadow, press scale — so it reads as a
control before hover) that IS the auto-approval toggle, and a
divider-separated remove control — so neither click can be mistaken for the
other without reading the caption; the caption still says, in visible text,
that clicking a tag switches the tool and that removing or toggling changes
nothing until saved, for the reader who does not try or hover — on a read-only
template, whose tags are inert spans, the caption says "read-only here" instead
(like Resources), never an instruction to click. The list badges say what a count is ("Runs 2 mates" / "1 Bot
with its own copy" — the same words as the group heading and the banner, so one fact is
not phrased three ways), not only how many, and the usage line uses the same words for the same fact ("Runs 2 mates", not "Runs as"), and both counts wear the same muted pill as the model (a normal state, not a caution — and a colored pill worded like the usage line's link would read as a second control); the read-only reasons and the missing-prompt note say outcomes ("{{product}}
replaces this file when it updates"; "{{product}} supplies it when the
agent runs — duplicate it to write your own") rather than mechanism. (`RestartButton`,
the Apply & Restart control with its confirm that names what a relaunch keeps
and stops, is mounted in the Connections page header — right of its
Services / MCP servers tablist, outside the `tablist` role — not on Customize:
a saved custom-agent edit reaches new chats without it, whereas a newly enabled
MCP server reaches an already-running chat only after a relaunch.) The MCP servers heading carries a plain-word gloss beside
the acronym ("external tool connections"). The Add tool
input keeps the words "Add tool" visible as its label while open (one control
in two states, not two controls), is wide enough for its example placeholder (`fs_write or @github/…`)
and offers a datalist of kiro-cli's native tool names, Kiro Crew's
background-subagent tools (`@kirocrew-core/spawn_run`, `spawn_list`,
`spawn_status`, `spawn_steer`, `spawn_continue`, `spawn_release`, `spawn_stop`), plus every name the
template already grants (offered, not enforced). Until an editable template
gets the whole spawn family (it grants `@kirocrew-core`, or `*` with
`kirocrew-core` declared, or all seven refs), a muted line under the
tools says what background agents give it (`spawn_tool_hint`) beside a one-click
**Allow background agents** button that adds every spawn ref the draft still
lacks (`spawn_tool_add`, with `@kirocrew-core/spawn_*` as its tooltip rather than
in the label), so
`spawn_status` and `spawn_release` come with `spawn_run`. A tools save that names a
Crew control-plane server (`kirocrew-core`, `kirocrew-cron`) by an explicit
`@server` or `@server/tool` ref -- with or without `*` beside it -- that the spec
does not declare also writes that server's managed `mcpServers` entry
(`agent_templates.control_plane_declarations`, added to the spec re-read
under the spec lock so a concurrent `mcpServers` edit survives): kiro-cli mounts a server
only when the spec both grants and declares it, so the grant alone would mount
nothing, and with both a custom agent's `spawn_run` is the same native
session-attached spawn the built-in agent has (inline task box with Stop, an
explicit `agent` / `crew` pin, completion delivered to the chat). The entry
carries `"type": "registry"` while `agent.mcp_registry_mode` is on, because a
registry-mode client drops every unmarked entry. Only the
control plane is declared this way, because its launch is re-derived from the
managed source at every session start; a third-party or opt-in server keeps
its own admission path, `*` alone declares nothing, an existing declaration is
never replaced, and removing the grant leaves the declaration in place
(ungranted, it mounts nothing). A save whose named server cannot be declared --
`mcpServers` is not an object, or the install cannot resolve the managed launch
-- is refused `409 control_plane_not_declarable` with a sentence naming the
server and the fix, shown in the save bar, and nothing is written (the check
runs before the model sidecar is touched): a grant that mounts nothing is never
saved silently. The grant
is a mount, not an auto-approval: each spawn still asks unless the author ticks it. The enroll row says where
the result lands (under Bots); the save bar's two buttons never wrap or
shrink, and its instruction names the button by its label ("Save custom agent"). A private copy is never a dead end: its
banner offers **Open Bot** (the crew's **Built from** pane, where the copy is
edited, reset or published) instead of Duplicate to edit, and the refused-
delete dialog names the copy with its crew as a gloss and links to the same
pane, and its usage line says what it is ("Mate X’s override of Y")
rather than that nobody enrolled it; its banner ends "open the Bot to
edit it", the same words as the button beside it, not a fourth surface name.
A list row's model badge with no stored model carries the editor's "auto
(backend default)" wording as its title, so `auto` is not read as a model
name. The create dialog opened from a Duplicate
affordance hides the blank/duplicate choice. A list row's package provenance
is plain text ("Package X"), not a pill, and its padlock carries the read-only
reason as a title; the per-template box carries the shared-edit warning and
the tab has no glossary — the rail tab's description ("What a Bot is built
from. Pick one when you add a mate.") is the one definition, and the
override is defined under its own group.
The delete confirm states the blast radius the guard already knows (nothing
points at it; only the file goes; chats keep their history) rather than a
bare file-removal warning — and is asked only when the row shows no holder:
when `used_by` is non-empty the claim would be false and the server would
refuse anyway, so Delete opens the reference list directly with the holders in
hand, no confirm and no request (a holder that lands later still surfaces
through the server's own refusal). A read-only template
with no stored prompt shows a note that the runtime supplies it, not an empty
disabled editor, and no "0 characters" count beside it. Nothing on this tab enrols a member as a side effect.
The usage line under the header
names every holder kind the guard counts (Bots, default agent, conductor
mode, schedules, chat folders, webhooks, private copies), so nothing is first heard of when a
delete is refused; **Create and edit** refetches the roster before selecting
the new row, since the auto-select effect replaces a selection the roster does
not list; the create dialog is titled **Duplicate <name>** when opened from a
Duplicate affordance, so the three duplicate entry points read as one flow.

## Crew names a proxy would mangle

A crew name with a character that needs percent-encoding (a space becomes
`%20`) never rides a URL path from the dashboard. A path-normalising reverse
proxy decodes `%20` back to a bare space, the request-line delimiter, and
answers 502 before the gateway sees the request. The record update
takes the name in the body instead (`PUT /api/agents`). Every other
crew route that names the crew in its path also answers under a base64url
twin, `/api/agents/b64/{name_b64}...`, whose segment uses only
`[A-Za-z0-9_-]`: `DELETE`, `GET`/`POST .../avatar`,
`GET`/`PUT .../capabilities`, `POST .../capabilities/preview`,
`POST .../capabilities/detach`, `GET`/`PUT .../worker-kit` and
`POST .../worker-kit/preview`.

- **Encoding** (`kiro_crew/agent_url_path.py`): unpadded base64url of the
  UTF-8 bytes. A segment that does not re-encode to itself (padding, spare
  bits set, not UTF-8) is refused `400 name_segment_invalid`, so one name has
  one spelling. The dashboard's `website/src/api/agentPath.ts` builds the same
  spelling and keeps a plain name in path form.
- **Same handler, same gate.** Each twin is registered to the handler of its
  path-form route, so the owner check runs first and nothing after it changes
  (`dashboard/agent_name_segment.py`, `agent_route_name`). No twin shares a
  method and segment pattern with a path-form route, so a crew named `b64`
  keeps its own routes; aiohttp tries the longer static prefix first, so
  registration order alone would not guarantee it.
- **Change cards.** A card's plan uses the same spelling (`agent_path`,
  `agent_record_write`). The hook reads a twin as its path-form template
  (`change_cards.route_key`, `B64_ROUTE_ALIASES`) and decodes the name for the
  memory line (`route_match_info`), so a step, its memory line and its undo
  guard see one route whichever spelling arrived.

## Owner-reviewed capability inheritance

**Dashboard surface.** The Bot editor (`CrewEditorNextDialog`) shows a
two-band **capabilities view** (Comes with / Added to) in its **Abilities**
section; Comes with is read-only, and an added tool / MCP server / skill /
resource can be removed (the capabilities `remove` op). Its **Approvals** section
(`CrewApprovalsEditor`) is the writer for auto-run grants. **Add abilities**
(`WorkerKitPane`), on the same page as the bands, adds abilities from
another agent — connections, skills, resources and auto-approvals are additive,
previewed as added vs. already-present (skipped). An agent with behavior directions
replaces the Bot's one directions slot; an agent without directions leaves it
alone. No dashboard surface edits enrollment,
Stop following the parent, per-member MCP or skill rows, or a private copy's
template: the classic `CrewCapabilitiesPane` and template pane that did are
retired, and agent config is edited on the **Custom agents** tab. The routes and
their refusal codes below are unchanged.
The section shows a spinner until its two reads, `GET .../capabilities` and
`GET .../worker-kit`, settle, and both read files that can block in the kernel
as long as a hung mount does. Each GET gives up on its read after 20 s
(`GET_TIMEOUT_SECS`, `dashboard/handlers/_bounded_read.py`) and answers
`503 capabilities_unavailable` with `reason: "timed_out"`, leaving the blocked
read to its thread because a GET mutates nothing. That thread is one of the
reads' own pool (`capability_read_executor`, threads `mc-capread`, sized like the
default executor), so reads a hung mount holds never take the loop's default
executor from the rest of the gateway. A Bot with three reads not yet done gets
the same 503 at once, without another read, so one hung Bot cannot fill that
pool; a read that finds every worker held waits out its 20 s in that pool's
queue and answers the same 503. The gateway log records both
ends with the Bot's name: a warning when the GET gives up (or answers without a
read because three are not yet done), and one with the real duration when the
read finishes past the limit; any other unreadable-read 503
logs the error's type only, never its text. The dashboard bounds
both reads at 30 s (`ABILITIES_READ_TIMEOUT_MS`, `api/crewCapabilities.ts`, on
the transport's `getWithSignal`), so a gateway that never answers ends the wait
too. Either failure shows the pane's load error (`crewEditorNext.load_error`)
as a block notice, never as the code or as `deadline exceeded`. A read past
either deadline says it ran out of time and names the likely causes, many added
abilities or a slow or unreachable drive (`load_error_timed_out`); any other
`capabilities_unavailable` points at the gateway log (`load_error_details`);
any other refusal reads as the sentence Add abilities shows for the same code
(`workerKitErrors.ts`), so a Bot file that no longer parses (`invalid_spec`)
says to fix or restore that file. When one field has the wrong type, the refusal's
`detail` names it (`mcpServers.tickets.autoApprove`, `tools`), and the sentence
says to fix that field (`error_invalid_spec_field`). A bad field in a follower's parent template is another file, so it stays a plain `invalid_spec` with no field named (`agent_capabilities._parent_rows`). For a Bot the refusal's `file`
also says where its file is, as `~/` and the path under the home folder (the file
name alone outside it), and the sentence names it (`error_invalid_spec_field_file`;
`agent_capabilities_fields.shown_file`). The rows never read such a
field into another shape: an `autoApprove` that is text, an object, a number,
`true` or `null` is refused, not split into letters or keys, so a save of another
server cannot turn it into approvals (`agent_capabilities_fields`). Add abilities (`mate_worker_kit`) runs the same check on the file as written before it cleans or merges anything, and on the file it would write, so its preview and its save refuse such a field with the same `409 invalid_spec` and leave the file as it was. A field of the wrong type in the added agent's server is refused as `409 template_unreadable`, naming the field and no Bot file. Its view still reads such a file. A top-level
`skills` that is not a list is not a row, and a save copies it through as written.
The
notice carries **Try again**, which reads the capabilities again, and **Ask the
agent**, which runs through the editor's leave guard (`leaveGate`): over unsaved
panes it raises the editor's discard confirm and hands off only once the user
discards, and with nothing unsaved it goes through the host's `useGuardedLeave`.
The guide tool `get_member_capabilities` reads the same
view through `GET /api/cards/agent/capabilities` under the same 20 s deadline and
waits 30 s for it, so a timed-out read reaches the model as an explanation it can
relay (`timed_out_for_model`), not as a transport timeout.
Where a paragraph below says "the pane", it records the copy that pane showed,
kept as the contract the refusal codes were designed against; it is not a
rendered surface.

`agent_capabilities.py` resolves one verified Parent and explicit per-item
`set`, `remove` and `inherit` intent. The owner-only GET, POST preview and PUT
routes at `/api/agents/{name}/capabilities` use schema version 1. Preview ends
in `/preview`; PUT requires its opaque preview token and the GET revision.
Unknown fields, null sets, stale sources and ambiguous names are refused.
Following is reversible: POST `/detach` with only the GET revision drops the
inheritance intent and leaves the member on its private copy
(`legacy_snapshot`), whose bytes are the saved effective spec, unchanged, so
no value is dropped or loosened and later Parent changes stop reaching it.
It works with the Parent missing, and refuses `not_inherited`, a stale
revision, a pending save (`materialization_pending`) and a hand-edited file
(`materialization_changed`), so only reviewed bytes become the member's own.
It also refuses a setup an independent copy cannot keep:
`detach_tool_limits_unkept` when a launched server turns single tools off
(chat start checks that against the backend only for a saved setup), and
`detach_removal_unkept` when the Parent is a template Crew owns and the
member removed something (the fork refresh re-applies that template's
plumbing). Owned is judged the way the fork refresh judges it
(`fork_origin_is_owned`: the lineage's origin NAME, whatever scope the
Parent came from), not only by the global-scope parent check, so a
project-scoped Parent at an owned name is refused too. A copy that still reads the global mcp.json (`includeMcpJson` unset) needs the owner's confirmation (`accept_mcp_json` in the request; without it
`detach_mcp_json_unkept`), because the refresh pins that merge off once no
intent is saved; the view reports it as `detach_mcp_json_loss` and the confirm
dialog says so. The view carries the refusal that
would apply as `detach_blocked`, so the pane disables the button and shows the reason before the dialog opens. The pane renders
these refusals as the save that clears them (drop the limit, or set the
removed rows back to Inherited, save, then stop), not as draft advice: no
draft can be open when stopping is offered. The only write is the sidecar
entry (the spec file is never touched), so a failed write leaves the intent
and the reviewed bytes in place. A governance answer newer than the save is
not refused, since a member whose Parent is gone could never reconcile it:
the fork refresh that follows governs the kept copy like any private copy
without a saved intent, and fails closed if it cannot. The spawn gate
(`hold_spawn_gate`) is held from before the write until that refresh ends, so
a fork-backed session cannot start on grants the refresh has not re-filtered. For a copy of an
owned template that still tracks the shipped model and chose its own, the
same write turns that tracking off so the refresh keeps the chosen model.
The pane's **Stop following the parent** button
sits beside the mode badge while a member follows, with a confirm dialog that
names the crew editor's template pane as where the kept copy is edited (this
pane shows an independent member read-only); enrolling again keeps every
local choice, as a legacy enrollment does.
The pane shows its stale notice ("The saved version changed ... Reload from
server") only for the 409 codes a reload can resolve, which the backend names
`stale_*` or `*_changed` (`stale_revision`, `stale_binding`,
`parent_identity_changed`, `materialization_changed`, ...).
Any other 409 refuses the draft itself and repeats on reload, so the pane
names it instead: `alternate_permissions_require_review` (an approval edit on
an agent file whose permission settings Crew did not derive) gets its own
copy, and every other code is shown by name with the draft kept.
A Review or Save 400 with a code is a refusal of the draft's own shape and
also repeats on reload, so it gets the same named-code copy;
`invalid_approval_ref` has its own copy naming the refused entry, which the
400 body carries as `ref`.
Only a Review or Save 409 or 400 gets that draft-refusal copy. A 409 on the load
itself (`parent_missing`, `foreign_private_copy`, `private_template_shadowed`,
`source_unreadable`) can arrive with no draft at all, so it keeps the load
notice.

The preview view carries `withheld_approvals`: each `allowedTools` or
`autoApprove` entry the draft sets to Override that the projected spec will not
carry, as `{section, id, reason}`. `reason` is `governed` (the governance
filter left a remove tombstone), `not_connected` (the projected spec has no
enabled MCP entry for that server: missing or `disabled`), `managed` (a
`MEMBER_PLATFORM_SERVERS` server, whose transport is rebuilt without
approvals) or `unexplained` (none of those). The pane lists them first in the
review; when any is `not_connected` it offers a button that opens the MCP
Servers tab with the draft kept.

The GET, preview and PUT views carry `backend_warning`: `null`, or
`{code, backend, setting}` when a member chat on the backend that setting
resolves to would refuse the saved (or previewed) spec. Two settings are read,
as `members.select_provider_backend` resolves them: `agent.member_acp_backend`
(member DMs) first, then `agent.acp_backend` (the member's Slack threads, cron
jobs and spawned sessions, which reach the same gate through
`resolve_crew_identity`). A spawn with an explicit backend override is chosen
per call and is not covered.
`harness_unsupported` means the backend is outside
`ACP_BACKENDS_MEMBER_CAPABILITIES`; `tool_limits_unsupported` means the spec
turns off single MCP tools (`servers` lists them) and the backend is outside
`ACP_BACKENDS_MEMBER_TOOL_LIMITS` (Kiro, KAS, claude); `servers` is present whenever the spec has
such servers, a harness refusal included. `member_backend_gap` is the rule, read from
the same sets as the chat-start refusals, and `tool_limited_servers` is the one
definition `prepare_member_capabilities` also uses. It is a warning only: the
save still lands, because the settings can change afterwards, and the copy says
so first. An unenrolled member gets none, since chat start gates only a saved
spec. The pane shows it on the Review section and on the saved state, in three
forms. `harness_unsupported` on `agent.member_acp_backend` shows the
`config set agent.member_acp_backend kas` command on its own line with a copy
button, since no dashboard page edits that setting and kas (the member default)
loads saved capabilities and honours `servers`' single-tool limits. It never suggests `kiro`, which a member
setting reads as KAS. A member DM's `kiro` reads as KAS at config load, so the
warning names `kas` as its backend and its refusals follow KAS. `harness_unsupported` on `agent.acp_backend` names
the affected entry points (Slack threads, scheduled jobs, spawned tasks), says
member chats are unaffected, and offers no one-line switch, because that setting
moves every session. `tool_limits_unsupported` names the same entry points when
its setting is `agent.acp_backend`, and in both forms carries a button that opens
the MCP Servers tab of the same pane. Every form opens "Saving works", which is
true on the Review section and on the saved state alike.

Enrollment is explicit. Shared members follow their selected Parent; a legacy
private snapshot starts with every existing row local and every absent Parent
row removed. Restoring one row leaves all other overrides intact. MCP transport
replacement is whole-value; autoApprove is separate. Skills preserve manual
resources and cannot change tool or approval lists. An exclusion still covered
by a wildcard or another approval list is refused instead of claimed effective.
Ordinary upstream changes reconcile through the same resolver. New capabilities,
transport changes and broader approvals stay pending owner acceptance. Local
conflicts retain their usable values: accepting a Parent row moves only the
accepted Parent baseline, an explicit local override on that row keeps applying
on top of it, and an `inherit` or restore on that row adopts the current
Parent value and advances that row's accepted baseline. Selected Parent rows can be accepted for
several already-enrolled members of the same exact Parent in one request; the
backend alone decides eligibility and answers `member_parent_mismatch` for a
member outside this exact Parent. The bot editor's Abilities section lists the
rows still waiting under "Updates from <template>": each change that needs
acceptance and has no local override. A changed MCP server is left out only
when the bot's own copy already runs every changed field as the template has
it now (Kiro Crew keeps a managed or app server's plumbing current itself),
and a changed field holding a hidden value the masked view cannot compare
still waits. Each row names the ability and says New, Changed, or "Settings
changed" with the changed field names and the field whose hidden value
changed or may have changed; it never prints a value. An approval row, like
its confirm, says the bot then runs it without asking, and is listed under
"Auto-run". Its own Accept confirms, in a confirm not styled as destructive,
then previews and saves that one row for this member alone; a row not
accepted stays pending. Accept is unavailable while another save in the editor
runs, and while an Approvals change is unsaved, when the box says to save or
discard it. The
pane's mode badge names the persisted following mode without a `Saved:` prefix;
the separate Saved/"Unsaved draft" badge reports draft state, using the same
"draft" word as the footer, its confirmation and the stale notice. Ticking
Follow changes the draft, not that persisted mode badge. One muted legend above
the row list, rendered once rather than per row, defines the source select's
three states: Inherited follows the parent's accepted value, Override sets this
member's own value, Removed drops it for this member. A shared-reference row
says it references a shared skill or resource with no private copy; it promises
no propagation to running members. The locked **Built from** pane's navigation
button reads "Edit in Capabilities"; the pane title stays "Capabilities".
The preview lists every member the reviewed request covers, the current
member first, and states "no effective value changes" when the effective values
are unchanged, without implying that inheritance metadata is unchanged. The shared
mode says the member runs the parent template as-is with no overrides, since it
runs the Parent's own file and has no intent; the legacy mode says "Not following
parent" with an own-copy qualifier. The visible `local` state label is
Override; its API value remains `local`.
The Follow checkbox places the unchanged-until-save and value/empty-field
preservation guarantee beside the control; one helper names checking the box as
the way to follow the parent and add the member's own overrides on top, and says
the fields below stay read-only while it is unchecked, replacing the duplicate
enrollment callout.
Both are accessible descriptions while the
checkbox's accessible name stays stable. The label explicitly targets the native
checkbox id, so clicking its text toggles enrollment. Conflict and receipt prose wraps at
word boundaries; long code references can break anywhere. The transport option
is "Command (local process)"; the conflict badge says "Conflicts with your
override", distinct from the Override row state. Reload retrieves the server view
without moving the draft's revision; "Use the new version for this draft" moves
that revision and invalidates a prior preview, but does not review or save.
Review and atomic save remain separate steps. Receipt counts use registered
locale-specific plural forms. The approval helper states that
making a tool available does not auto-approve it. A short live helper under the
list selector states where the selected list is stored and which references it
matches; the select and section labels stay short. Empty approval
section headings are hidden, but their selector choices and draft additions
remain available. Hidden transport leaves keep short placeholders; a separate
hint explains that typing changes only the draft, saved hidden values remain
until a replacement is saved, and discarding keeps the original. The footer's
Discard draft opens a nested, always-mounted Radix confirmation rather than
immediately clearing the draft. Cancelling keeps edits and the signed preview;
confirming clears the draft and preview without closing the editor or calling
the server. The editor's separate close guard states in its title that it closes
the editor, names the member whose edits are unsaved, and says no other member
is affected, since one editor holds one draft.

Each owner save writes new private spec identities and switches all selected
bindings through one config-delta publication. This includes changes to accepted
Parent baselines or local intent whose effective values stay unchanged; only a
save with unchanged spec and intent keeps its generation. Failed spec or config
publication keeps the prior bindings, specs, accepted baselines and local choices;
old generations may be marked pending, but staged choices remain private on new
generations. Reconciliation can clear that pending marker without accepting the
failed batch; the owner can review and retry the same selection. After binding
publication, a failed final receipt leaves all selected new generations pending;
reconciliation verifies them without minting replacements. Preview
values redact credential containers. The existing governance sanitizer still
runs at publication. Withheld shortcuts become tombstones, so a later policy
relaxation does not resurrect them automatically.

`prepare_member_capabilities(member, project_dir)` verifies the saved spec and
Parent identity without claiming that a provider loaded it. API runtime state
remains pending or unverified until runtime integration supplies observations.
The existing fork refresh delegates enrolled definitions to this resolver.
Legacy PATCH and direct rebind refuse an enrolled definition rather than
bypassing its intent. Unreadable authoritative state returns bounded
`503 capabilities_unavailable`; the final PATCH guard runs under the spec lock
before bookkeeping. A late legacy publish rebind refusal retains the old binding
and rolls back its staged destination, not a claim that no writes occurred.
Runtime views are projected from allocation-owned state through the public
`SessionManager.capability_runtime_view` facade; response rows expose no mutable
registry dictionaries. The existing whole-reset button explicitly restores the
verified current Parent through the capability transaction. Publish flattens
only the saved valid snapshot, without accepting pending Parent expansions or
exporting inheritance metadata. Publish records its member, source and target
snapshot identities in the existing sidecar before creating the destination or
committing the binding. The destination stays private until a second
config-first transaction verifies its binding, ownership, bytes and current
governance and clears only the temporary lineage. A failed final write returns
the committed template with `warning: publish_incomplete`, matching legacy
publish behavior. Retrying the same name completes that transition, including
after restart or a lost response; changed source/target bytes, a newer binding
or foreign ownership refuse without overwriting anything. Completed receipts
remain for idempotent retries and never enter the shared agent JSON.

Native permission policies that exactly match
the existing allowedTools derivation follow owner approval edits. Custom
permission policies and alternate toolsSettings shortcuts require a separate
review and are refused rather than silently bypassed. Cleanup of superseded
private generations is not implemented by this backend checkpoint, and no
generation is deleted today. A future cleanup must retain every generation that
a member binding names, that a live session's `LoadedCapabilities` stamp names,
that a `CapabilityPreparation` returned by `prepare_runtime` still references
between preparation and the loaded stamp, that a persisted resume record could
lead back to, or that a retained publish receipt names as source or target.
Because a preparation exists before any stamp and holds no registry entry, the
three visible references (binding, stamp, receipt) do not prove a generation
unreferenced. Deletion therefore requires a shared lock or explicit allocation
lease taken by the reconciliation seam that mints generations, plus an audit of
persisted resume references, and it fails closed: a generation whose absence of
references cannot be proven is kept. Binding
updates preserve config.local member overrides and write a narrow delta in the
active layer under base-then-overlay locks. A batch spanning both layers uses
one atomic overlay delta. Enrollment preserves absent fields, null prompt/model
values, custom hooks/settings and the original includeMcpJson choice. Removing
capabilities while provider-global MCP inclusion remains enabled is refused as
unrepresentable; enrollment alone never silently disables that existing source.

Parent selection reuses `agent_spec_path` with an explicit scope directory.
Unrelated malformed files are skipped; duplicate names, a broken exact-name
project claim and a changed pinned source still refuse resolution. Safe response
projection retains arrays and maps and masks credential values. URL userinfo
is masked from parsed username or password on every scheme, without relying on
the shared redactor's known-scheme patterns; revision-bound URL retention still
preserves the exact original bytes. Complete sensitive
`NAME=VALUE` argument assignments are recognized on both sides of `--`; that
terminator stops option inference, not assignment scanning. Retention preserves
the entire original argument, including additional equals signs in its value. The
`agent_capabilities_masking.py` response boundary is registered in the security posture
redaction inventory, so the omission gate checks it with the other outputs. A
Bot that owns its file takes the in-place path (`mate_capabilities`), and its
GET, preview and PUT responses pass the same `safe_view`; its MCP `set` applies the
same `retain_paths` rules against the transport stored in the file, under the file's
optimistic lock, and refuses an unretained mask as `redacted_value_not_writable`.
The one exception is a server the file lacks whose value masks an env or
header value: it is written as the gateway's own switched-on entry when that
entry, masked, equals the value, and refused `409 entry_changed` otherwise (the
`request_capabilities` card, below).
MCP `set`
accepts `retain_paths`, RFC6901 pointers into the complete replacement value.
Each pointer must address exactly `[REDACTED]` and the same redacted scalar leaf
in the current member transport. Empty/root, malformed, overlapping, duplicate
and out-of-range pointers refuse the whole request; any unretained placeholder
also refuses. Omitted fields are removed, not deep-merged. Retained bytes stay
server-side and are covered by preview/revision checks. MCP rows carry an
explicit `managed` flag; absent prompt/model rows remain editable. Rows do not
carry constant `editable` or redundant `locked_reason` fields: managed transport
fields stay read-only while Source and Enabled remain available. Runtime status
is one of pending, unverified, applied or failed; the separate Saved configuration
badge describes persisted configuration, not provider application.

Both saves of a Bot's file (the page's PUT and Add abilities, previews included)
write back only what the request changes (`agent_capabilities_write_back`). Every
other key keeps its value and its place, and a list keeps its entries. Adding to a
field that is not a list (`null`, text, an object) answers `409 invalid_spec`
naming it, and leaves the file as it is. A key written twice reads as its last
value, so only that one is kept.

Owned Parents retain the existing dynamic command, hooks and data-home refresh.
That pass cannot add omitted servers or tools and preserves local prompt/model
and resource choices. App namespace transports require a current enabled app's
exact declaration and use its authoritative transport. Safe ordinary Parent
fields (description, welcomeMessage and keyboardShortcut) follow updates; legacy
snapshots retain their explicit local baseline for these fields.

Reconciliation publishes changed bytes under a new private name and atomically
switches the member binding, leaving the old runtime's file unchanged. A no-op
keeps its generation. Failed writes retain pending intent; retry completes it
without modifying an earlier generation. Already-published pending receipts can
finish without another generation. Public revisions are random version ids;
source-content digests remain internal. The prepare seam refuses pending work
and never reports provider application from a successful save. Enrollment
intent lives in the shared `agent_model_state.json`, so an unreadable sidecar
cannot prove any declared member unenrolled: `prepare_runtime` refuses every
crew-member cold start with the closed code `capability_state_unreadable` (the
capabilities API answers `503 capabilities_unavailable`) rather than inferring
legacy mode, and a session that resolves to no crew never reads the sidecar.
An explicit `crew_agent` claim naming no `config.agents` entry refuses with
`capability_member_missing`; an implicit name outside the crew namespace
resolves to no crew and is unaffected.

A member agent file that changed since its last review (its digest no longer
matches the stamped `materialized`) makes `prepare_member_capabilities` raise
`materialization_changed`. That check runs before the governance-generation
check: only a save stamps the generation, and the fork refresh never saves a
changed file, so a changed file with a stale generation still reads
`materialization_changed`, never `governance_reconciliation_pending`. An outside
edit that adds an approval leaves the `permissions` block Crew derived for the
reviewed approvals; `_align_permissions` accepts a block equal to the one the
review is about to write, and still refuses one that is neither derivation
(`alternate_permissions_require_review`). The chat error row carries
`materialization_changed` and the
member, withholds Resume (a retry repeats the same check), and offers a fix
that opens `/capabilities?tab=crews&crew=<member>&pane=capabilities`, which
opens that Bot's editor on its **Approvals** section
(`CrewApprovalsEditor`). There, Review and Save with an empty draft restamps the file when every changed key is
one the review can vouch for (`_unvouched`); a changed key the review cannot
show refuses with `409 unreviewable_drift`, naming the file
(`_stamp_reviewed`). Every stamp also records the file's top-level keys as
`reviewed_keys` on the intent, and `_unvouched` compares those too, so a key
removed from both the file and its parent since the last review is drift
rather than invisible.

Four sibling start refusals get the same row treatment, each with its own fix.
`parent_identity_changed` and `foreign_private_copy` open the member editor at
`/capabilities?tab=crews&crew=<member>`, where Built from picks a different
agent; the `parent_identity_changed` copy also offers putting the parent back,
since no dashboard surface stops following it. A `project_identity_changed`
row offers one button: "Switch to {{folder}}" (`components.folderProjectHint.use_folder_project`)
moves this chat to `meta.project`, and when the row names no project, "Choose
project" (`pages.chat.errorCard.choose_project`) opens the chat's project
picker. The button shows only on the newest unresolved refusal
(`capabilityRefusalIsNewest`), and never in an embedded or popout chat, a
project-locked chat, a remote-bound chat, or one not yet confirmed to run on
this machine (`useSlotRunsHere`); the copy still names the fix there. A chat
pane (`ChatPane`: a Split View pane, and the chat on the Members page) offers
it through its own project picker. It is withheld in a project-locked,
remote-bound or not-yet-confirmed-local pane (`useSlotRunsHere`), and also on a
surface without Kiro Crew's sign-in (`noSignIn`). A `private_template_shadowed`
row offers Open file for `<meta.project>/.kiro/agents/<meta.file>` when
`meta.project` is absolute; the fix is to move the file out of .kiro/agents or
remove it, then send the message again. A
`project_identity_changed` row carries `meta.project`, the saved project to go
to; when the member was saved with no project, the copy says "another project".
A `private_template_shadowed` row carries `meta.file`, the basename of the
project file that hides the member's own agent file, and `meta.project`, the
project whose `.kiro/agents` holds that file. Each of these rows also
withholds the composer's Resume through `newestErrorOwnsRecovery`.

## Crew records and binding

A crew lives only in `config.json` under `agents.<name>`. It is not a kiro-cli
agent file: `kiro_agent` points at one. A **session** is started from three
things -- a template, a folder and a memory store -- and a Bot pick is the
shorthand that fills all three from its row. `resolve_agent_bindings` turns the
selection into `ResolvedBindings`, in this order:

1. the named crew, when it is a key of `config.agents` and the stated namespace
   is not `template`: its template, workspace, memory store and model pin;
2. otherwise a **template session** on `default_workspace` and Global Memory V1,
   with no Bot model pin and an empty `resolved_alias`: the **materialized**
   kiro agent the name declares (an app-registered agent under the user's
   `~/.kiro/agents/`, or a project agent), else the **default template**
   (`default_template(config)`: `agent.default_agent`, `kirocrew` when unset).
   A name that matched neither sets `requested_resolved` False so a caller never
   advertises a binding that is not running; the default template itself always
   resolves, even on a cold materialized snapshot.

A plain session -- no name at all -- is therefore the default template, never
the `default` Bot: that row is one Bot among the others, talked to in
its DM thread, and may bind a different template than `agent.default_agent`.
The top-level `default_agent` alias names the roster's default Bot and is
not consulted for a session that picked nobody; an agent-less slot create and an
empty `/agent` switch stamp the default template in the `template` namespace.
An unresolvable workspace falls back to `default_workspace`. Memory identity
resolves exactly: the reserved `default` assistant uses Global Memory V1;
existing V1 members keep their declared V1 binding.

A new crew gets a **workspace of its own**, the way it gets its own member memory
(`member_workspace.py`). A create that names no workspace (`POST /api/agents` with
`workspace` absent or `""`; `kirocrew agent create` without `--workspace`) binds
the crew to a fresh `member-<slug>` workspace whose directory is
`<data home>/workspace-member-<slug>`; a same-slug collision takes a numeric suffix.
Naming a workspace is the explicit opt-in to share one, stored as given the way
every create path always stored it (an undeclared name resolves to the base
directory at use, per the fall-through above). An undeclared name other than
`default` or the configured `default_workspace` is still stored, and the caller is
told: `POST /api/agents` answers it, and a repeat of the same request, with
`warnings: ["workspace '<name>' is not configured; the crew shares a fallback
workspace directory"]`, the line `PUT /api/agents/{name}` answers and
`kirocrew agent create` prints. `provision_member_workspace` records
the allocation on the caller's config snapshot only; `persist_member_config(create=True,
new_workspace=<name>)` publishes it in the SAME locked mutation as the record,
re-checking the name and directory against the document under the lock
(`workspace_exists` / `workspace_dir_in_use`, 409), making the directory through
`materialize_workspace_dir` and tightening it to owner-only like everything else a
boot step creates under the data home. A create that fails afterwards calls
`retire_unpublished_workspace`, which restores the snapshot; a directory the locked
step already made is left in place by the same rule as every other workspace
create. Every create path takes these steps: the dashboard, the CLI, the first
Bot, an app's `ensure_team` and an app's `ctx.members.create`
([app-kit-platform](app-kit-platform.md) §54), which also writes the Bot's own file
before the binding that names it, as the dashboard's create does. Crews created before
this rule keep the
binding they have; deleting a crew leaves its workspace, like its memory store,
on disk and in `workspaces`. The workspace is the crew's own data directory; it
does not become the `project` of the crew's sessions. Its pinned thread's
`session_map.json` entries do not stay: the dashboard delete and both prunes destroy
`dashboard:member-<slug>`, the current store's `dashboard:member-<slug>.memory-<store>`
and each earlier store's that still maps a session, through the gateway's session
manager (`crew_removal._destroy_member_thread_sessions`),
which also ends a live process for the thread, unless another live crew still
derives the slug. `kirocrew agent delete` leaves them: it has no session manager,
and the map is the gateway's to rewrite.
The same deletes drop a paused Bot's pause record for those thread keys under the same
conditions (`crew_removal._remove_member_leftovers`, `crew_pause.forget_root`),
continuing nothing, so a Bot re-made under that slug does not start paused;
`kirocrew agent delete` leaves it, as it leaves the map, since the gateway holds the
pause state in memory.
They also remove each AutoNudge loop on the Bot's own chat (`member-<slug>` and every
`member-<slug>.memory-<store>`), the conductor patrol included, with stop reason
`bot_deleted` (`crew_removal._remove_member_leftovers`), under the same live-crew
condition. The thread slot outlives the delete, so a loop left there would keep
firing, each cycle failing with `memory_unavailable`. A structured monitor is not
removed: a finished one keeps its outcome, and a running one is retired
(`retire_monitor_for_session_close`, outcome `session_close`) and keeps its record.
With no live AutoNudge service (the startup prune runs before it starts, or
AutoNudge is off) the saved store is swept through
`AutoNudgeService.maintenance_service()`, serialized with startup; its `remove`
takes no stop reason, and its `retire_monitor_for_session_close` arms no completion
timer, since an unstarted service has accepted no monitor turn. A loop whose removal
fails or is refused is reported and the rest are still removed. `kirocrew agent
delete` leaves the loops, as it leaves the pause state.
The dashboard delete, an app's `ctx.members.retire` and the `POST /api/agents/sync`
prune also close the open sessions each open thread of the Bot (`member-<slug>` and
every `member-<slug>.memory-<store>`) still manages, by the managed close a tab close
runs (`crew_removal._close_member_thread_workers`, through
`conductor_close._close_managed`), under the same live-crew condition; an app retiring
its own Bot takes that Bot's workers too (the startup prune of never-used Bots runs
the same teardown, and finds none). They close in that teardown, after the thread
sessions and pause records and before the worktree sweep (`remove_for_deleted_bot`,
below). The sweep starts once the close cleanup of each closed worker with no start
still running in its worktree, and any start already queued behind that cleanup, have
given up the worker's key, or after 10 s (`_CLOSED_WORKER_CLEANUP_WAIT_SECS`), so a
worker the delete closed counts as closed there and the Bot's shared worktree is not kept
for it; a worker still held at 10 s keeps its worktrees, with one warning naming it.
Right before it reads which workers are live, with no await in
between, the delete takes a place in the key line of each worker it closed
(`crewmate_worktree_scope.fence_deleted_bot_workers`) and, holding the key from that
place, marks the worker as closed: every slot of that worker that left the slot map
since the last such mark, an archived one included, counts as closed from then on. With
the key free the mark is made at once, before the read, and the place is given up, so
the place does not keep the worker live there (a start still running in its worktree
does); otherwise it is made right after the cleanup or start that holds or waits for
the key, and the place keeps the worker live at the read. A
side chat, thread reply or eager spawn on such a slot that had not asked for the key by
then is refused (`settle_worker_project`) and its side queue starts nothing
(`is_closed_worker`), so no start on a slot the delete closed runs in a worktree the
sweep removes. A worker resumed
from History after that read gets a new, open slot, which this does not cover: it can
still lose its shared worktree to the sweep. The delete and the sync
prune hold the config lock through the closes and this wait, the prune once per Bot it
prunes. The thread slot itself stays open until a same-name adopt retires it.
A template has no workspace of its own, so a worker template a crew opens with
`session_create` (`agent="kirocrew-worker"`) inherits the crew's workspace along
with its store; naming another crew bound elsewhere stays refused
(`agent_workspace_mismatch`, see session-control.md's refusal table).
The first Bot (config key `mate`, `agent_files.ASSISTANT_MEMBER_NAME`,
shown as Bot while its `display_name` is empty) is an ordinary mate. Every
install, fresh or upgraded, creates it once (`agent_materialization/first_crewmate.create_first_crewmate_once`,
called from `rebuild_agent_config`) bound to the same template a user-created Bot
gets (the configured `agent.default_agent`, else `kirocrew`), with its own private V2
store and its own workspace from the start: the row is built in memory, given a store by
`provision_member_memory` (the ordinary, collision-reserving identity: a deleted
predecessor's retained DM binding or another legacy member's slug is never inherited),
a workspace by `provision_member_workspace`, and
published by `persist_member_config(create=True, new_workspace=…)`, the steps every explicit member
creation takes. It is never written on Global memory. A creation that fails leaves no
row, no store and no sidecar, so the next start tries again. It carries no tool, Global-memory access, template or prompt of its own:
its identity block is the ordinary member identity, and it can be renamed, rebound to
another template and deleted through every ordinary path (`DELETE /api/agents/{name}`,
`kirocrew agent delete`, a change card's undo), and its key and label are free for another
Bot to use. The `mate_member_created.json` sidecar records the attempt and
whether it created the row (`created`), so a deleted first Bot is never
re-created. The creation is skipped when the key already
exists in `config.json` or the `config.local.json` overlay, in any case (`Mate` counts, as
the locked create refuses it), or when the overlay supplies the
whole roster; an empty base roster is seeded with the same `default` row the loader's
migration writes, so the implicit default member survives. The reserved `default` member
is never changed.

No row, template or spec file other than
the one it creates is read or rewritten on its account: a member or a template under any other name is an
ordinary member or a foreign template.

The only thing that sets the first Bot apart is its first welcome (see the
first-welcome paragraph below), and it is the Bot the Bots page opens when there
is no previously used conversation.

Guides, change cards, `find_ui` and `search_docs` are platform capabilities of the
default `kirocrew` template, every Bot built from it, the worker derived from it, and
every dashboard session on them, on the always-mounted `kirocrew-guide` server
([MCP architecture](../../architecture/mcp.md)). The conductor and background templates
keep their own narrow server sets and do not mount it. The guide and card tools answer
only a turn the user sent from the dashboard; a message from Slack or another channel is
refused even when its conversation is mirrored into a dashboard slot, and a turn the person
did not send (a loop wake, a schedule, `session_send`, a subagent completion) cannot start a
guide or propose a card. The rules an answer through them depends
on travel in the tool descriptions and in each result's `next` line, not in any agent's
prompt: call `find_ui` first for a where-is question and quote only what it returns; on
`no_match`, search again with the control's own words before saying a control does not
exist; never say a guide or card is shown unless the tool returned one; answer a control
that decides what an agent may do without asking (Settings → Security, approvals, the
Approval mode picker, Computer Use, Secrets) in words, without a guide; describe what a
removal deletes only from the page's own `caution_text`; and propose a denied-command,
approval or secret change only when the user asked for that exact change. The operating
contract every session receives (`config/prompt.md`, section `KiroCrew Capabilities`) carries one
line pointing at these tools.
In a dashboard turn, a change to Kiro Crew itself that the user asked for (settings,
schedules, Bots and their capabilities, templates, MCP servers, connections, secrets,
app trust, denied-command rules) is preferably offered as a change card, which the user
confirms; a card is never a way around a denial. No kind lifts a built-in denied-command
rule (`denied_command` adds a user rule or toggles one), so an agent never offers the user
a card, or a suggested reply asking for one, to run a refused command; a Bot chat
drops such a chip ([A Bot's chat](#a-bots-chat)). Cards do not replace the direct tools:
an agent that schedules its own work, a conductor or a scheduled run keeps using
`cron_add` and the other tools it is granted, under their own approvals. An agent proposes
one registered kind with `propose_change`, after
`list_change_kinds` when the kind is unclear, `find_setting` for a setting, and
`get_member_capabilities` for a Bot's tools and approvals; `get_change_status` reads
an outcome. The card's `risk` (`normal`/`tighten`/`widen`/`code_exec`) is the single
badge label, but the "runs without asking" acknowledgement rides a separate `widen` flag,
so a capabilities card that both launches code and expands auto-approval reads `code_exec`
and still requires the acknowledgement; an old signed record missing the flag derives it
from its capability impact. A setting whose value is a command this machine runs
(`dashboard.terminal.shell`), or that picks the harness program every session runs
(`agent.acp_backend`), or the agent spec a warm-pool session starts with
(`session.pool_agent`), is `code_exec` whatever its before/after. Every card-editable config
path (`_EDITABLE_CONFIG`) is in exactly one of `change_card_catalog._SETTING_ORDER` (values
ordered tightest to widest, so a move toward the end is `widen`), `_CODE_EXEC_SETTINGS` or
`_CANNOT_WIDEN_SETTINGS`, and `test/test_change_card_setting_classes.py` fails on a new path
until it is placed in one. `skills.extra_paths` (a `str_list`) sits in `_CANNOT_WIDEN_SETTINGS` only for that exactly-one completeness: no card can reach it today, because a card carries no config-list value (`setting.change.value` is scalar-only and `op`/`item` is confined to the dashboard-store list controls), and `resolve_setting` refuses every `str_list` config key `no_write_path` before any value is read, so `find_setting` answers it not writable. A list of skill directories can widen what an agent loads, so if cards ever carry list values it must move to a widening class with a type-guarded list comparator; `test_change_cards_settings.py` keeps the list `value` rejected, both card routes refused `no_write_path` and the catalog's own `op`/`item` refusal, so that extension fails loudly rather than being silently classified. `dashboard.tailscale.pin_scope`, which the route takes as any short string, is ranked on
the value the loader applies (`config.sections.effective_pin_scope`: case, spaces,
fallback to `node`). A stored card whose `risk` differs from the one its kind and params
now derive, because a setting was reclassified, keeps loading with the newly derived
`risk` rather than being dropped; every other derived field must still match. A reminder that runs once is a `schedule.create` card with `at` (a local
ISO-8601 date-time, no offset) instead of `cron_expr`. `search_docs` searches and pages
through `kiro_crew/docs/*.md` only, by the directory's own listing, and `find_ui` searches
the packaged dashboard location index
([mcp](../../architecture/mcp.md#find_ui-and-the-ui-location-index)); its labels follow the
language the user's dashboard renders (the tab's `X-UI-Lang`, read back through
`GET /api/guide/agent/language`), not the conversation's, and `find_setting` rows carry the
on-screen label the same way. A result's `guide_ref` (`settings.show`, `mcp.open_add` or
the generic `ui.show`) is offered as is with `guide_start`; a new offer replaces the chat's
unfinished guide by itself. `diagnose_settings` returns read-only symptom probes from
`diagnose_probes.py` (`findings`, each `{id, status: ok|warn|problem|unknown, summary,
evidence, fix?}` where `fix` is a change card to propose or steps to tell the user), then
every config and dashboard-config key whose value differs from its dataclass default,
joined to its Settings entry (credential-like keys report only whether they are set), plus
the newest 50 "Dashboard: ..." lines from Global memory history; an optional `topic`
keeps matching rows, returning the unfiltered result with `topic_matched: false` when
nothing matches. The card renders in the proposing chat as a row of the conversation, and
only the owner's click applies it through the existing settings route, verified by the
card hook. A secret's value is typed into the card and never passes through the agent.
Card outcomes reach the agent's next turn as a `[CHANGE CARD RESULTS]` block. In any chat
but a Bot's own thread a person's Apply, failed Apply or Undo starts that turn once the
chat is idle ([learn-cron-dashboard](learn-cron-dashboard.md), "A card's outcome continues
the asking chat"). A turn that starts while a card of its slot is still open (an automation
turn right after the card reply) gets the block with a line saying so and naming
`get_change_status`, because a press during that turn reaches neither the block nor the
model it runs on; a card raised in a Bot's own thread also starts one `[User action]`
turn there when the user applies, declines or undoes it ("The user's answer reaches the
Bot"). Every owner change through those routes, card or manual, is a
names-only "Dashboard: ..." line in Global memory history.
An Undo never overwrites a change another tab made after this card wrote. A card's
Undo baseline is the value the card itself wrote, read back at the revision the write
reported, never whatever the post-apply read happens to find. For a `crewmate.capabilities`
card the apply plan is a preview `POST` followed by a `PUT`, and only the `PUT` writes:
a `PUT` that never landed (for example `stale_revision`, because another tab edited after
the preview) counts as nothing applied and leaves no Undo, and a successful `PUT` binds the
inverse to the revision that `PUT` returned. If the post-apply read is at a different
revision than the `PUT` returned, another tab wrote after this card and there is no Undo
(`changed_since_apply`). The reads inside one step (the card's check and the preview,
or the `PUT` and the post-apply read) share one walk of the skill catalog
(`handlers/agent_capabilities.one_catalog_walk`, opened by the card hook for each step).
Each read still reads the Bot's file, and the next step, each Undo step and every
other request walk the catalog again. A `schedule.create` card's Undo deletes the schedule it made as a
compare-and-delete under the cron store lock (see
[Cron Service](learn-cron-dashboard.md#cron-service-cronpy)): the live job is re-fingerprinted
and removed only while it still matches what the card left, so an edit another tab lands
between the pre-delete snapshot check and the delete is refused rather than clobbered.
A `crewmate.create` card's Undo is two destructive deletes guarded the same way. Its
schedule DELETE compares `after.schedule` under the cron store lock exactly as a
`schedule.create` Undo does, and a cron DELETE in an Undo with no recorded fingerprint
fails closed rather than deleting unconditionally. Its Bot DELETE is name-scoped,
so it compares the immutable `member_id` the card's own create returned against the live
crew's own, re-read inside the config deletion lock before the row is removed: an owner
who deleted and recreated the same name between apply and Undo leaves a different Bot
wearing it, so the Undo answers `409 changed_since_apply` and keeps the replacement and
its crew log rather than erasing it. A `trust.app` (revoke), a `denied_command` add (rule
delete), a `workflow.save` (remove) and a `hook.create` (delete) Undo is a delete guarded
by the fingerprint the post-apply read recorded (`change_card_undo_plans`,
`dashboard/guarded_undo_readers.py`): the route recomputes it under the lock it deletes
under and answers `409 changed_since_apply`, deleting nothing, when the grant, rule,
workflow or hook changed since the apply, and a step with no recorded fingerprint fails
closed. A `schedule.update` Undo is a cron `PATCH` of the old fields pinned to the
`after.revision` its apply read, compared under the cron store's lock, so another tab's
edit since is kept. The remaining destructive reverses get no Undo at all: an
`mcp.install` or `mcp.add_custom` (uninstall) and a `connection.connect` (disconnect)
delete by name through writes that check no revision under their lock, so an Undo could
not tell the entry the card wrote from one the owner put back under the same name. Those
cards still apply; their preview and result carry `undo_unavailable_reason:
no_identity_check` (`change_card_catalog.offers_no_undo`), and the change is reversed
from its settings page. A `denied_command` toggle keeps its Undo, which is a `PATCH`
rather than a delete. A
`crewmate.update` Undo is a `PUT` of the old fields armed with the `member_id` its apply
snapshot recorded; the update route compares it with the live crew's under its config lock
and answers `409 changed_since_apply` when the name now belongs to a different mate.
Its title and scope line name the Bot by the label `read_context` resolved
(`change_cards._crewmate_label`: the display name, else the key), so a card raised in the
Bot's own chat names the Bot the user knows; the key stays the identity in the
plan's path, and the label rides in the context, not the compared snapshot, so a rename
between propose and apply is not a conflict. The `crewmate.capabilities` card does the same.
Its rows name their `field` so the dashboard labels them and their values in the user's
words (`CardChanges.FIELD_LABELS`; an `approval_mode` value reads as the picker's word for
it, with a one-line hint of what that mode means under the value,
`CardChanges.changeHint`), and a record that pins no approval mode is read as the mode its thread opens in
(`config.sections.MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE`, the value the profile's picker
shows): the card's before column says that mode, and asking for it is refused `no_change`.
An `approval_mode` move is ranked like `agent.approval_mode` (`MEMBER_APPROVAL_MODES`,
tightest first, through `_order_risk`): toward `trust` the card's `risk` is `widen` and the
dashboard requires the widening acknowledgement, toward `normal` it is `tighten`.
An `approval_mode` write is a permission, so both the card's apply and its Undo are
compare-and-set at the update route (`change_card_catalog._crewmate_put_body`): the apply
sends `expected_approval_mode` = the stored mode its snapshot read (`""` for unset), the
Undo sends the mode the card wrote, and a profile save that landed in between answers
`409 approval_mode_conflict` under the config lock rather than being overwritten. An Undo
of a card made from an unset mode restores the unset-effective mode explicitly, since the
route accepts no `""`.
Bot proposals are
`crewmate.create` cards; the card builds the Bot from `kirocrew`
(`change_card_catalog.DEFAULT_CREWMATE_TEMPLATE`, the Bots page's own default)
and sends `first_greeting`, so the Bot opens its chat by asking about the
proposed goal exactly as one created on the Bots page does (see the goal
welcome below); the `/members?create=1&name=<encoded-name>&goal=<encoded-goal>`
link to an editable UI draft remains for a user who wants to fill it in; opening a draft
never creates a member or starts a schedule.
A Bot made from a Bot file (a `.kirobot` file, an older `.crewjam` or `.crewmate` one, or an app's bundle) is a `crewmate.import` card: an app raises one only through `ctx.crewmate` ([app-kit-platform §8a](app-kit-platform.md#8a-ctxcrewmate-proposes-only-the-owners-press-creates)), and the owner raises one with Import from file or with Make a copy on a Bot's Profile card, which hands that Bot's export straight to the same import. Its create pins `approval_mode: "normal"` in the same write and sends no `first_greeting`; its evidence and Undo are `crewmate.create`'s (`change_card_catalog.CREWMATE_CREATING_KINDS`).
Creating a Bot is never a first-run chapter: neither the end of the tour nor
a Bots visit opens anything by itself, and the page's New Bot card is
the one place a Bot is created on the Bots page.
Explicitly created members own unique V2 stores identified by an immutable persisted `member_id`, independent of their editable label.
Automatically discovered agents start on Global V1 without member allocation.
Missing, unreadable, shared or mismatched member identity makes memory operations
unavailable without choosing Global. Rules and briefing remain usable without
the learned database. Member isolation is routing for built-in tools, not secrecy
against arbitrary code running as the same OS user.
Selecting a member as `default_agent` preserves that member's memory version and
binding for its own DM thread and explicit picks. With no agents configured, the
resolver returns the template session above.

Member creation automatically provisions empty member memory. Members cannot
choose a shared store or rebind their member store. Legacy members may continue
using V1; member updates never initialize a V2 database. Global and named V1
contents remain untouched. Config fields, exclusive database creation, immutable database identity and
recovery semantics are owned by [config](config.md#named-memory-stores-memory_storespy).

A member DM has no project concept. The slot's `project` field is only where
the dashboard (Files tab, terminal cwd, project essentials) and the provider
cwd read a directory from, and for a member thread that directory IS the
member's configured workspace, falling back to `default_workspace` when that
name is undeclared, through the shared `default_project_dir` validation. It is
derived from the crew's binding in config on EVERY open of
`POST /api/members/{slug}/thread` (the only creator and repairer of member
slots), never a per-thread choice read back from the transcript: a fresh mint
resolves before publishing the slot, so the first slot broadcast carries the
directory, and a live or rehydrated thread is re-pointed at the binding (off
the event loop; compare-and-set, so an already-bound thread is neither
re-marked dirty nor re-pushed; a changed binding reaches disk through the
periodic flush and the client through a push). This is what makes a thread
written before member slots carried the directory -- restored with an empty
`project`, so its pinned Files tab read "no project directory" -- converge on
the right one, and what makes a crew whose binding is later edited follow it.
When the directory changes -- including from empty to bound, since a thread
that ran while its workspace directory was missing has a provider warm in the
fallback work dir -- the open arms the deferred provider reset every other
`slot.project` writer arms: a warm provider keeps the cwd it was spawned in,
the reset never tears down an active turn, and the next message cold-starts in
the new directory. An unresolvable
binding (workspace directory missing or fenced) leaves the thread as it is
rather than clearing a directory the user can see. A concurrent opener's
existing slot is preserved; both openers derive the same binding.

A newly created V2 member starts a fresh conversation. Existing V1 conversation
and native provider context cannot acquire member memory by changing a label.
The session execution record binds its member ID and store ID across later opens
and restarts. Old schedules and child runs retain their captured member/store.
A provider-side template switch changes persona behavior without selecting a
new memory owner, and so does the startup Bot migration's thread repoint
(below), which moves a moved Bot's pre-upgrade DM threads onto its conductor
by rewriting `template_id` alone. Ordinary owner/app, capability, native-history and governance
checks still apply to selection changes; see [session](session.md#agent-selection-provenance).

The crew editor links to
`/settings/memory?store=<name>`. The member memory workspace has
Memories, Profile and Recovery tabs: browsing/search/correction/copy stay in
Memories, preferences and project anchors stay in Profile, and backups plus
retired experiences stay in Recovery. Advanced facet analysis is collapsed.
Profile and Recovery load on first visit; visited Profile stays mounted so tab
changes cannot discard its drafts. Changing the selected member requires explicit
discard while a profile draft or memory mutation dialog is open. Source references
are rendered as origin labels and item references rather than JSON payloads.

The workspace header, store picker and copy-source picker reuse the owning
member's exact avatar descriptor and name, including uploaded pictures. Returning
from the member editor refreshes that identity. Empty memory can open
`/members?member=<exact-name>` directly; this link selects the member by name,
then uses the existing verified thread-opening endpoint. A failed thread open
retains its localized error heading and structured diagnostic report. Details
reveals the redacted reason on demand; Ask the agent receives the same report
when navigation permits. The cached conversation and its drafts remain available.

The Bots page (`/members`, titled "Bots", `pages.membersPage.title`) creates a Bot in place.
Landing rule: with no Bots the page
shows a single empty-state hero (ghost avatar, "No bots yet", one line,
"New bot", `pages.membersPage.add_member`) in place of a roster call to action and a "pick a member" pane;
a roster containing only the first Bot (`mate`) is not an empty state.
With Bots and no `?member=`, the page opens like a messages app: Bot, the
first Bot (key `mate`), while no message has been exchanged with it
(`resolveMateLanding`, at most once per page mount, at every width, so its
welcome is the first look at the page); else the Bot the user last OPENED
in this browser (`mc-members-last-member`, written on every open the user made
-- click, link, or the page's own default open; sending a message is not
required) if it is still on the roster, hidden rows included;
else the conversation holding the newest message (greatest `last_active_ts`,
whoever sent that message; ties keep roster order; a roster with no stamps keeps
its first row). The built-in `default` Bot is a row like any other here. A
roster holding only `default` still shows the hero. The first Bot's key,
thread and private V2 memory store are its own, and an explicitly configured
display name takes precedence over the label Mate. Explicit member and team
links take precedence. While a create's follow-up is opening the Bot it
just made (`openCreated`), the fallback stands aside, so a roster whose other
threads hold messages does not land on one of them first. Below md nothing
auto-opens -- the roster is the page -- except Bot's first-visit landing, so
the thread's Back returns to the roster and stays there. A `?member=` naming a
Bot that is gone falls back the same way, under the existing swap notice.
Loading, a failed roster read and a genuinely empty roster remain distinct. The
page's copy says Bot / Bots and "Built from"; the crew record, its API
and its identifiers are unchanged.

Customize > Bots lists Bot as a card like any other Bot: its row
carries `member_id: "mate"`, so it is not a legacy binding
(`mate_worker.is_legacy_binding`) and the pickers list it unchatted.

Bot's chat has no static welcome card. Bot speaks first instead: once the thread
endpoint has confirmed Bot's pinned thread, the page
calls `POST /api/members/{slug}/greet` (owner-only; app tokens get 404), once per
thread per tab (`pages/members/useFirstGreeting.ts`). A failed request shows
nothing: the chat works without the greeting, and the next open of the thread asks
again. A Bot the user creates on the Bots page's New Bot card
greets through the same route and the same dispatch (see the goal welcome below),
and the page asks for it on every dashboard-created row (`dashboard_created`), so
each create path has one greeting. The server (`dashboard/mate_welcome.py`) starts a welcome only
when the slug's DM binding names a configured Bot other than the reserved
`default` member, the live slot is that member's pinned (`mode="member"`) local
thread, it holds no rows or queued entries, no turn is running, and the member owes a
welcome. Two creations record that debt, at creation, in
`members/<slug>/welcome_owed.json` (`members.mark_welcome_owed`, naming the member):
the first-crewmate creation (Bot's welcome, no `kind`), and a `POST /api/agents`
whose body carries `first_greeting: true` (exactly `true`; any other value owes
nothing), which records `kind: "goal"` after the record is published. The
Bots page's New Bot card sends it, and so does an applied
`crewmate.create` change card. A member
that reached the roster any other way (the crew manager's create, the CLI,
discovery, an import, an app, a hand edit) has no record and never greets here
(`not_owed`), and neither does a record whose `kind` this gateway does not know.
A failed record write is logged and leaves the create successful, with a chat
that simply opens empty. It
then claims the once-only marker `members/<slug>/welcome_claimed.json` with
`O_CREAT|O_EXCL` before dispatch, so two tabs, a reload or a retry after a failed
turn never greet twice; a declined request leaves the marker unclaimed. The welcome
is one real turn of that Bot: `_run_chat` with a hidden kickoff
(`_synthetic_payload=True`, actor `gateway`) and NO transcript row for it, so the
user sees only the Bot's own reply, which stays in its session context. The
kickoff carries the whole welcome, since no system prompt explains it
(`mate_welcome.welcome_kickoff`, wording in one place). Its first sentence asks what
the user would like to call it (the name in question is the Bot's own). It then
says what a Bot is, in everyday words with no developer terms: always on, handed a
whole area of the user's work rather than one task, keeping track of the goals it is
given and following up unasked, and learning how the user likes things done. It says
it is the user's first Bot (`FIRST_WELCOME`), or one more Bot on their crew when
the roster already holds a Bot besides Bot and `default` (`FIRST_WELCOME_WITH_CREW`).
It ends by saying that once it has a name it will show the user how to work with it
and then suggest something for it to own. It never offers to set up or fix Kiro Crew
and lists no features. The kickoff is written as plain principles, and the greeting
itself is the model's own words; because the kickoff stays in the session context,
its instructions for the next turns carry over to them. The introduction comes
first and choosing a goal comes last. In the reply to the name, the Bot says how to
work with it (talk to it here any time; it takes a whole area and keeps at it,
handing hands-on parts to helpers and reporting back) and shows the user around with
one `guide_start` whose three `ui.show` steps the kickoff names by id: the profile
card's Profile (`members.profile-tab`), Schedules (`members.schedule-tab`) and Goals
(`members.goals-tab`) tabs, each with a note that is one whole first-person sentence
(the kickoff gives one per tab to echo), because a tour stop's card shows that note
as its only line. The Dashboard, the side panel's first tab, it still names
in words (changing the kickoff's wording is separate work); the tab itself is guidable
as `members.dashboard-tab`, through the panel's opener `members.details`. That reply ends by asking whether to look at the user's recent work.
When the user agrees, the Bot reads its memory, the user's recent sessions and chat
history, names two or three areas of what it saw that it could own, and asks which
to track as its goal (or, with nothing to go on, what part of their work to hand
it), naming only work it saw. On a pick it proposes the goal with `set_goal`, whose
card carries the Heartbeat checkbox (checked by default) while the Heartbeat is off,
so setting the goal and keeping it moving is one press. Saving the goal starts the
ordinary goal setup, whose `[Goal set]` turn asks nothing more about the Heartbeat
after a goal card, and then hands the milestone research to a worker (see the
goal-setup nudge below).
When the user answers with a name, that later turn says plainly that the Bot now
goes by it and calls the `kirocrew-mate` tool `update_self` with `display_name`
(`POST /api/member/self/update`, `handlers/member_self.py`), which renames ONLY the calling
Bot -- the member is derived from the caller's own pinned thread, never from an
argument -- and only from a turn the user sent in the dashboard (`_turn_user_sent`,
so the hidden welcome kickoff, a wake or a cron turn is refused 403
`not_user_turn`). The name is cleaned (control and format characters dropped, an emoji-block
code point this Python's table leaves unassigned kept, spaces collapsed, refused when empty
or credential-shaped once that code point is out too) and checked by `validate_member_name`
(`MEMBER_NAME_MAX_CHARS`); the reserved `default` member and the configured default
crew are refused, and so is a name `members.check_crew_label` refuses: one another crew
already shows (`400 name_taken`) or a credential-shaped one (`400 invalid_name`). The rename is a `member/config` event, so the open chat header,
the roster and the switcher show the new name at once through the roster projection,
with no reload and no confirm card. The `update_self` tool's answer names in `warnings` each
control, joiner or bidi control taken out of a name or a description, by code point, as a
`key_result_progress` answer does for a reading (`mcp_mate._cleaning_warnings`). It reads
them from the arguments as the Bot wrote them: the tool's argument pass drops most of them
before the gateway sees the text. The kickoff says the user has typed nothing,
frames it as the Bot's first conversation with the user, so it greets as someone it is meeting for the first time, and allows a user name only when the User Preferences block
or a memory result states one, never one inferred from a username, home path, email
or host name. The kickoff carries exactly one language sentence: the preamble's
"`[UI LANGUAGE]` when shown, else English" is swapped for one naming the tag to write
in -- the configured `dashboard.language`, else the tab's `X-UI-Lang` header that
`api.memberGreet` sends -- and left as it is for English or no usable tag
(`mate_welcome.hidden_turn_language`, `with_language`;
[config](config.md#the-tag-also-writes-a-bots-hidden-turns)); a goal check-in's
`wake.preamble` sentence is swapped the same way, telling it to follow the user's
language in the thread, and so is a `[Worker report]` or `[User action]` turn's.
The route answers `{"outcome": ...}` (`started`, `already_greeted`,
`not_empty`, `busy`, `not_crewmate`, `no_thread`, `not_owed`). A welcome turn that
fails surfaces through the ordinary turn error path once; the marker is already
claimed, so it never loops, and the composer stays usable.

**The first Bot's entrance.** The one tab whose greet request is answered
`started` -- and only that answer: `already_greeted`, `not_empty`, an error and
every other outcome show nothing -- introduces Bot itself before the greeting
(`pages/members/MateEntrance.tsx`, driven from `useMembersPageThread` through
`useFirstGreeting`'s `onStarted`). The header pill's face slot, Bot's roster
row and its face in the folded roster's switcher chip hold their face unpainted
(box kept, so nothing shifts); Bot's face appears
large (150px) at the centre of the thread column with a one-line speech bubble --
"Hi! I'm your first Mate." while Bot is the only Bot on the roster, "Hi! I'm
{{name}}." once others exist, the same split the kickoff makes -- and the chat
pane under it is veiled. After about 1.5 s the face flies into the pill's face
slot (0.9 s, a portaled copy above every surface, as the Profile face flight is),
the slot's own face and the roster row's fill with a small pop and a ring, the
pane fades back, and the greeting turn's row streams in as above. Bot only: a
Bot created on the New Bot card already showed the person the face and name
they chose, so its goal welcome opens with no entrance. Once per thread by
construction -- the server's `O_EXCL` claim decides which single request ever
hears `started`, so a reload, a second tab or a failed turn never replays it, and
no second marker exists. Leaving the thread mid-entrance ends it for good. Under
`prefers-reduced-motion` the faces stay painted from the start, only the bubble
is shown, static, for the same 1.5 s, and nothing flies.

**Fresh start.** A quiet "Fresh start" pill under the Bot's name, in the Profile
card's head (on every screen width; the DM header carries no button; no danger colour;
the label is the action alone, with no ellipsis and no sub line -- the confirm says that the
current reply stops, that workers the Bot started keep going, and that the messages stay)
asks once in the page's themed confirm.
The action has ONE name in every place it appears -- the pill, the confirm's own button and
the fold divider all read "Fresh start", in each locale its own single wording -- so the
divider names the same thing the user pressed rather than a third phrasing of it. It
closes the card, then calls `POST /api/members/{slug}/fresh-start` (owner-only, app
tokens get 404, same gates as the greet route). The route resolves the slot through the
DM binding and never makes one, so the slot key, its monitor loops, the work ledger and
the crew log stay bound. A thread with queued messages or unconsumed steers (a steer held
for the turn's next tool boundary counts) answers 409
`slot_queue_pending` before anything is stopped, and again if one arrives during a stop
wait: a soft stop keeps them, and they would then run on the old conversation.
A held entry (`is_held_queue_entry`: restored after a restart and not chosen) does not
refuse it, because it never runs on its own; a restored entry the person chose still
does. After a `cleared` outcome the route drops each held entry whose user row is
already in the transcript (`row_already_written`), since its cancel is refused and
nothing else removes it; the row stays, and the `queue_cancel` frame carries no content.
A `queued` clear drops nothing, and a held entry with no written row stays queued.
Otherwise it runs existing paths in order: `stop_slot_turn` on a running turn, a second
`stop_slot_turn` when the turn has not ended within the wait (its hard-kill escalation,
which frees a stuck process), then the typed `/clear` path
(`_answer_slash_without_channel`): the discard with replay off, the plan dropped, the
eager respawn, and its transcript line saying the agent no longer remembers what is
above it. A turn that outlives both stops answers 409 `turn_in_flight` and nothing is
cleared; a session that still refuses the discard keeps it queued, as `/clear` does;
the route passes on the outcome `/clear` returns, and the reply says
`outcome: "queued"`. The reply carries `reset_at`; on `cleared` the pane folds rows
written before it under one closed divider that names the reset time and the count
("Fresh start at … · Show earlier messages (N)") and opens them again ("… · Hide
earlier messages (no longer remembered)"). On `cleared` the route also appends
`member/reset {reset_at}` to the Bot's own event log (best-effort, off the
response path), which the roster projection folds into `reset_at`; `GET /api/members`
serves it back on every row, and `MembersPage` reads it into `foldBefore` on load, so
the fold survives a reload instead of living only in page state -- a queued reset that
has not actually cleared yet folds nothing. The reply says whether that append landed,
as `reset_persisted`; a `cleared` reset whose append failed still folds for the session
and shows the page's own `ErrorNotice`. That notice speaks in the confirm dialog's own
words -- the Bot forgot the conversation and the messages are folded away -- rather
than calling the conversation cleared, which would contradict the dialog's promise that
the messages stay; what it reports is the one thing that went wrong, that the fold time
was not saved, so the messages unfold again after a reload. The `/clear` is
not retried for that fault: the conversation is already cleared and only the record is
missing. A refused press shows a notice by cause:
`slot_queue_pending` says to wait, `turn_in_flight` says to stop the turn first.

**What Resume runs first.** Resume all owes each session the turn the pause stopped.
Until that turn is handed back, whatever starts or queues without a person (a loop, a
finished terminal command, another chat's or an app's message, a job's or a sub-agent's
report) waits behind it and then runs once, in order. All of them ask one question,
`crew_pause.holds_automatic` (`holds_queue` for a queue). A person's own words run first,
and carry the thread on in place of a Continue. A session
whose turn or job the pause stopped is then told so in that message's prompt: one line says
the pause cut its last turn and background commands, and to answer and then carry on unless
the message changes that (`dashboard/pause_cut_note.py`). The line is added only when the
message starts a turn, stays owed while the model has not read it, and a person's Stop takes
it back. The pause also cancels a retry the stopped
turn had queued for itself, so the turn is continued in its place, by Resume all and by the
member's own Continue (`handlers/crew_pause.py::continues_first`), which runs it before what
queued without a person, as Resume all does. A person's Stop ends what is owed, before,
during or after the pause (`crew_pause.stop_for_person`, `note_idle_stop` for a session
already idle). It names that one turn: Pause all still records a later one it stops. An
accepted Stop is stored before it answers (`crew_pause.save_stops`, the record's `ended`,
which a version without it ignores), after everything the Stop cancels is cancelled, so a
restart does not bring the turn back. The session stays held and among the stopped ones, so
the Board and the chat still offer its own Continue, which runs that turn. Every write of the
pause file reads the Stops accepted so far (`crew_pause._with_stops`), so none under way
undoes one. When the disk or the size cap refuses it, or the file cannot be read, the Stop
still holds until a restart, the chat says that it is not saved, and another Stop tries
again. The debt ends with the Resume however that ends; a session whose Continue is refused
(live sub-agents, say) stays paused with its queue kept. While memory is still being prepared,
Resume all waits for it, and answers `memory_preparing` when it is not ready in time, only if
a turn is still owed (`stopped` without `ended`); a crew that owes none resumes at once.

**What Pause all stops.** Each session's turn, and the commands it runs in the background
(`crew_pause_jobs.py`): a command that runs past about a minute outlives its turn, so a
session can work with no turn at all. `pause_stops` is the one answer to "does Pause all stop
this session". The pause asks it, and the worker list carries it on each live row
(`pause_stops`), so the confirm dialog counts what stops, not every worker that reads as
Working: one that only waits for its sub-agents is not counted, and those run on. The model
is told, before the stop, that a pause is stopping its command: to use the result of one that
ended by itself in that moment, and to look first how far it got where a second run would
double a change (a deploy, a send). The session is then among the stopped ones, so
Resume all continues it once, as it does a stopped turn, and the command runs again if the
work still needs it. A command the engine did not stop, or whose end it could not confirm,
leaves its session out of the count (`not_stopped`). A person's Stop of the session's last turn still ends what is owed: the
command stops, and only the session's own Continue goes on. The engine starts a turn for a
command's end by itself; under the pause that turn is cancelled at the engine at its first
event (`turn_dispatch_gates`), and the session is owed a Continue (`crew_pause.owe_turn`,
`asked=False`). A Bot session whose last turn answered a command's end keeps its command:
nothing would continue it (see the Bot rules below).

**Pause.** A Bot's pause IS conductor mode's Pause all with the Bot's own pinned
thread as the root: one record in `crew_pause.py`, no store of its own
(decision 2026-12-01). A quiet **Pause** pill sits beside Fresh start in the
Profile card head (`CrewBotPauseControl.tsx`), in the same pill grammar, for a Bot
this gateway holds (none while the slug's thread belongs to another crew), shown to
the owner only, as Make a copy is: the routes are owner-only, so a teammate's card
draws no pill or paused line and its pause read does not start (the Sessions tab's
worker list still reads the same route). Pressing
it opens the page's themed confirm, which says it stops the Bot's current turn and
the N running workers now (N from the worker-list read for the thread), that its
Heartbeat, check-ins and own schedules skip and messages wait until Resume, and
what is not held: a scheduled run already going, a schedule that runs several agents
in turn, and chats that run the Bot elsewhere. A thread not open yet is opened first
with `POST /api/members/{slug}/thread`; the pill then calls
`POST /api/chat/slots/{key}/crew-workers/pause` for the returned key. While paused
the head reads **Paused** with a **Resume** pill (`.../resume`), one pill whose word
changes; the state is the worker-list query's `paused`, re-read after each press,
and a failure renders through `ErrorNotice` under the pills. A failed read whose last
answer did not say paused offers no pill and says the state could not be checked;
the read polls again on its own. The Schedules tab shows one muted line above its lists while
the root's own pause stands (`useBotPaused`: the answer's `paused` less one with
`root_released`, as `crew_pause.root_paused` reads it; the head keeps Resume while
a resumed Bot still holds a worker), and each schedule the pause skips
(`CrewScheduleList`'s `botPaused`: a listed job whose agent sequence does not run
several agents; a script or command job ignores its sequence) reads **Paused**
with no next run and is never Up next; a running one keeps **Running**.
The Bots page row (`CrewmateRowBody`, roster and switcher) shows a **Paused** chip
where the Stopped chip sits, from the row's `paused: true` (`GET /api/members`, in
memory, omitted otherwise). The notice row Pause writes on the thread carries
`meta.bot`, and its fallback text (for a linked channel's mirror and SSE readers)
says "You paused this bot ... Resume from its profile."; `CrewPausedNoticeCard`
draws the Bot string from that meta wherever notice rows are drawn. The Bot's own
chat draws none (`isCrewmateChatRow`, decision 2026-10-09 "the crewmate chat draws messages
only"), so there the card head, the roster chip and the identity pill's second line
(in place of "Idle") say it is paused. A message sent to it draws no typing bubble and
no Stop (`CrewmateIdentity.paused`): it waits for Resume. A conductor chat Pause all
holds stays idle the same way once its send is only queued (`composerSend.ts`). Each
`crew_paused` refusal on a Bot's chat or one of its workers names the Bot's profile
instead of the Board (`bot_pause.paused_text`).

What it holds, beyond the conductor mode hold (the turn and every running worker at
every depth stopped with the Stop mechanism, a turn waiting on the person left as it
is, sends queued, no new session): the Bot's thread is held by its own slot mode
(`crew_pause.slot_is_pause_root`, the `mode == "member"` rule of
`crew_mode._row_is_mate_root`), never by the memory-only `known_mate_roots()`, so a
restart does not free it -- in `crew_pause.holds_slot`, the session-create refusal
and the paused-root Continue refusal. Hidden wakes wait: `mate_thread_wakes._flush`
takes nothing while the thread is held (`wake_held`), a goal-setup nudge waits on
the same hold (`goal_setup`), `mate_welcome.dispatch_hidden_turn` starts nothing, an
app's wake answers `QUEUED`, and Resume of a Bot root schedules its flush. What
asks `wake_held` waits while that Resume runs too (`crew_pause.resume_running`), so the stopped turn is
continued before them, and the flush is scheduled when the route ends, also when it was
cancelled or failed. A Heartbeat or goal check-in that fires during that Resume waits for
it and for the turn it continues, then runs (`goal_reminder.fire`); a Heartbeat's page
refresh scripts, which need no model turn, run at once and only once. The wait is a
sleep in the check-in's own run: it holds no lock and no other schedule. Each look reads
the switch, the Bot and the pause again, so a check-in turned off, a Bot deleted or
paused again and a stopping gateway end it with that skip. After 25 minutes it records
`skipped: the Bot is busy`, since a schedule's run may take 30. Once its prompt is
ready, a check-in that waited passes the fire-time governance gate again
(`cron_fire._check_in_stops`), so a `capabilities.cron` ceiling tightened meanwhile
denies it as it does one that fires. Every check-in then reads the switch, the Bot and the
pause again, as the last read before its turn: the gate may queue, and a check-in turned
off meanwhile must not run. A ceiling tightened during that last read applies from the
next check-in. A Resume that runs once the chat is loaded, or, with
nothing awaited after it, right before the turn, makes the check-in start over, before a
busy or paused Bot would make it skip.
The stale-wake job leaves the Bot for its next
tick, also when the Resume began during that job's own reads. While the Bot is paused, its
Heartbeat and goal check-ins record `skipped: the Bot is paused`
(`goal_reminder.fire`), and a schedule that runs as this Bot alone skips too,
leaving its last outcome and failure count as they were (`learn-cron-dashboard`);
nothing skipped is run on Resume. When the thread open rebinds a paused Bot to a
new thread key, the pause record moves to the new key in the same step
(`crew_pause.rename_root`), and the old
thread's stopped turn is not continued there. A move that fails writes the old
binding back and fails the open (`member_binding_write_failed`), so the pause still
stands on the bound thread and the next open retries the move. A Fresh start on a paused
Bot's thread saves the drop of the Bot's own stopped turn from what Resume continues
(`crew_pause.release`) before it clears, so Resume starts no turn on the cleared
conversation; its stopped workers are still continued. A drop that cannot be saved
refuses the Fresh start with nothing cleared (`pause_file_unsaved`), and a clear that
stays queued puts the turn back (`crew_pause.rehold`). A restart keeps the
record, the queued messages, the owed turns and the waiting worker reports the
`worker-reports` member record holds, which Resume delivers. A report kept over a
restart also waits while the thread shows a turn that the stop cut
(`is_turn_interrupted`): the restart's resume, or the person, continues that turn
first, and its end delivers the report. A new report or wake starts a turn there as
it does without a kept one, and brings the kept one along. The restart drops the app
wakes and notes that waited in memory, and a report the record had no room for.

**Several Bots at once** (decision 2026-12-03). The Bots page count line carries one
quiet menu trigger at its right end, the Pause icon and the text "Pause or resume
bots" (that text truncates in a narrow column, never the count;
`CrewBotsPauseMenu.tsx`, mounted from `MembersPageRoster.tsx`), drawn only when
the owner check answered owner
(`useViewerIsNotOwner().owner`, so not while it loads or failed), never while the
count line shows its dash, and only while the page lists a Bot (`shownMembers`;
`OtherCrewsBots` rows are never in it). Its items, **Pause bots…** (while a listed
Bot is not paused) and **Resume bots…** (while one is), each open one dialog that
re-reads `GET /api/members` (its own uncached query) and lists the listed Bots in
that state in the page's order (as the team groups draw them, top to bottom, then
any a filter keeps off the list), nothing ticked, with a Select all checkbox; while
the read is out it
says so with the action disabled, a failed read renders through `ErrorNotice` with
only Cancel, and no Bot left in that state says so with only Close. The dialog is
the confirmation: above the list, plural lines say what stops now, what waits and
skips until Resume, and what is not held (Resume: each Bot continues what its pause
stopped). The press runs the card's own calls one Bot at a time in list order and
never stops at a failure: Pause opens every ticked Bot's thread first
(`POST /api/members/{slug}/thread`), pauses the key it answers, and pauses nothing
when the answer's `member` is not that Bot (a shared slug); Resume calls
`.../resume` for the row's `slot_key`, and an answer with `failed`, one that still
says `paused` (a stopped turn the hand-back could not continue, held again), or any
error (a `not_paused` 409 included) counts as could not. While it runs the dialog
ignores every close (its X, Escape, an outside press; Cancel is disabled) and each
ticked row shows it is in progress; it then names the Bots paused (resumed), those
paused whose `not_stopped` was non-empty ("Paused, still finishing"; the pause route
names there the root's own turn as well as a crew member's when the stop could not
end it), and those it could not, with Close as its one action, and invalidates the
roster and each touched key's worker-list query, as the card does. The list and the
result come from the read the run started with, so a re-read meanwhile changes
neither, and a dialog already open stays to its end when the count line goes to its
dash (only the trigger goes). No new route, pause record or worker-list change backs it.

A Bot created on the New Bot card owes a goal welcome (`kind: "goal"`).
Its first turn runs the same once-only claim, emptiness and busy checks and the
same "no transcript row" dispatch, with the hidden kickoff
`mate_welcome.goal_kickoff` (`GOAL_WELCOME`): the Bot's first message is
short and in everyday words, a hello with its name and then a question
asking what its goal is, with no plan until they answer. The kickoff tells the
Bot to read its name: a name that points at work ("Release Watcher") gets two or
three goal guesses, and the user may pick one or give a goal of their own; a
name that points at no work ("Alex") gets no guess, only the question. The first
Bot never runs this kickoff: its welcome kind is Mate's, whatever it has been
renamed to, so its hello asks what to call it and guesses nothing. The user chose a name
and a look, not a template, so the kickoff also keeps its template, role and
agent type out of that message. When the Bot's goal record already holds
goals (what a `crewmate.create` card writes), or failing that the record
carries a `description`, the kickoff appends it as a first draft of the
goal, which the Bot restates first and asks the user to confirm or change;
guesses from the name follow that draft and never replace it. An
unreadable goal record only means the kickoff asks for the goal. Once the user
states or confirms the goal, the Bot proposes it with `set_goal` (a
`crewmate.goal` card) rather than offering a schedule. A draft read from the
goal record (what a `crewmate.create` card writes) is already saved, so the
kickoff drops `welcome.goal_tools` and `welcome.goal_no_tools` for it and
appends `welcome.goal_recorded_tools` (or `_no_tools`): the Bot answers a
confirmation, in whatever words, by saying the goal is saved, with no card,
since that card would be refused `no_change`. Only a request to change it, in
meaning or in wording, goes to `set_goal`, with the changed goal's `goal_id` so
it replaces the goal rather than adding a second one, and a goal added beside it
goes without one. Without the tools the Bot sends a change to the Goals tab,
which edits the saved goal, and answers a new goal with the KAS pointer, since
the tab's New goal button only writes to this chat.
Each recorded goal passes `member_goals.scrub_text` before it joins the
welcome, as every goal string that leaves the record does. Follow-up on a goal is
the check-ins, which the goal-setup nudge (`dashboard/goal_setup.py`) leads to
with `set_check_ins` after the goal is saved. The member identity sentence
(`context_assembly/member.py`) carries the same principle on every DM turn: a
long-term aim the user describes is proposed as a goal, not only remembered.

**Every new Bot gets its own-record tools.** A Bot's template need not
carry `kirocrew-mate`, and it does not have to: a Bot on its own file chats
on the conductor and works through its worker, and the gateway builds both with
`kirocrew-mate` whatever the template carried. So creation never writes a
platform server into the Bot's file. Each create path -- the dashboard
create (`dashboard/agent_admin/crew_records.py`), the first-crewmate step
(`agent_materialization/first_crewmate.py`) and `kirocrew agent create` -- calls
`member_mate_tools.grant_mate_tools_to_new_member` once, which writes nothing and
answers `platform_provided` for a Bot on its own file (`mate_file_missing`
when the eager copy did not land). An entry that names a platform server with no
transport (`"kirocrew-mate": {"disabled": false}`, which an older create wrote
from such a template) is dropped wherever the file is written
(`mate_config.write_mate_spec`) or projected (`acp.harness.kas.resolve_projected_spec`),
and the startup migration rewrites any file that still holds one
(`mate_config_migration.repair_partial_platform_servers`); an entry carrying a
transport or `disabledTools` stays, and so does a switch-off (`{"disabled": true}`),
which launches nothing and is the Bot's restriction on the worker base's
server (`mate_worker.drop_partial_platform_servers`,
pinned by `test/test_mate_platform_server_override.py`). The capability editor accepts that
server on a member whose Parent lacks it (`agent_capabilities.MEMBER_PLATFORM_SERVERS`):
its transport is never the request's but the default template's entry
(`managed_mcp.managed_member_transport`), and every later save refreshes it, or
drops it when a fresh build would no longer emit it. The copy's entry carries
`disabled` only as `true` (`agent_capabilities._platform_entry`): an enabled entry
is byte-for-byte the default template's, because a `"disabled": false` is a key a
per-session element cannot express, so the session mount
(`session_mcp.native_mount_withholding`) would withhold the server's identity
element and every Bot call would refuse `identity_unattested`.

Whether the Bot's sessions load those tools
(`member_mate_tools.binding_has_mate_tools`, read from the spec they run, and
true as well for a spec without the server when the Bot's chat runs on a
backend that mounts it there, `acp/member_goal_mount.py` and on KAS
`acp/kas_member_goal_tools.py`) picks the wording Crew writes for it. With
them, the identity sentence, the first welcomes and the goal nudges name
`update_self`, `set_goal`, `set_key_results` and `set_check_ins`; without
them, they name no Bot tool. The identity sentence and the first welcomes
then say plainly that this chat cannot save a goal and that picking KAS as
Agent harness under Settings on the Profile tab gives it the tool; the goal
nudges have the Bot write proposed milestones and check-ins in the chat and
point the user at the Goals tab. A spec that cannot be read keeps the
with-tools wording.

The primary New Bot action (the header **+** menu's one row, the empty
roster's hero and the switcher's New Bot) opens the
`NewCrewmateDialog` as a modal: one card headed **New Bot** with the avatar tile, a
**Name** field under its own visible label, an **Advanced settings** row, and
**Create**; no line under the name explains what happens after
Create, since the new Bot's first message says it. Create builds the
Bot from `kirocrew`, and the folded card does not name that template. The
tile shows a name-seeded icon (a pose and background colour derived from the
name) until the user presses it (or its pencil badge),
which opens `CrewAvatarBuilder` with `iconOnly`: a pose and a background colour,
no tier strip and no reset link, since a Bot that does not exist yet has no
record for a picture or a pack. Apply pins the pick and sends it as
`avatar: {kind: 'icon', pose, bg}`, and it survives a renamed draft; with no
pick the create still carries that name-seeded icon as its `avatar` (frozen into
a stored choice at create, never re-derived from a later rename), so a new Bot
is born an icon rather than wearing the name's ghost. The **Advanced settings** row unfolds inline below
the avatar, in the same card: Goal and the crew
editor fields (workspace, model, triggers, session colour), plus **Memory** once
a deleted Bot left a kept store no Bot owns (`GET /api/memory/ownerless-stores`):
an empty memory by default, or that kept memory, sent as `adopt_memory_store`
(the adopt rule is in [memory-skills-hooks](memory-skills-hooks.md)), ending with
a second Create. It is folded by default; `startExpanded` opens it unfolded, which is what
the hero's Advanced link and the crew manager's door pass. Folding unmounts those
fields but keeps their values, and every create sends them. The "+" menu holds no
Advanced row of its own.

The card is the page's one creation surface. A drafted proposal (a Bot's
create link `/members?create=1&name=…&goal=…`, clicked in its chat or reached by
address, or the `crewmate.create` guide, whose enter step is that link) opens the
same card with the proposal filled in: the name in **Name**, the goal in **Goal**,
with Advanced settings unfolded when a goal is proposed so it is in
view (`initialDraft`). The page strips the link's parameters once read and keeps
the chat the link was followed from as the one behind the card. A proposal left as
proposed is not the user's draft: it leaves without asking, and a later proposal
replaces it at once; a card the user changed is replaced only once its own leave
guard agrees, or when the guide that brought the proposal already asked. The card
is a modal: a centered card over a viewport scrim with a focus trap, portaled
above the page. The current chat (and the docked side panel) stay mounted and
visible behind the scrim rather than being replaced, and the chat is marked
not-viewed while the modal is open so messages arriving in it still badge;
closing the card returns to it. The guided door (`guided`) carries the guide's anchor on its Create button,
and its create request carries the guide headers so the gateway credits the
guide's one commit step from the Bot it actually created. When the Bot
runs is not asked on the card: its goal welcome settles that in conversation.

That card is the ONE "New bot" dialog
(`website/src/pages/members/NewCrewmateDialog.tsx`): it is
also mounted by the crew manager's "New bot" tile / header button and its
dashed roster card (`pages.kiroCrewAgentsPage.add_crew_member` in
`website/src/pages/KiroCrewAgentsPageRoster.tsx`, the Bots tab of Customize), which
has no separate create sheet. Both doors use the
existing owner-gated `POST /api/agents`; editing an existing member still uses
the crew manager. The crew manager's door opens with Advanced settings unfolded
and shows no first-greeting hint, since it asks for none. What happens after a create
depends on the door. On the Bots page the card sends `first_greeting`, the
page re-reads the roster and opens the new Bot's verified thread (a failed
re-read keeps its retry), and that open's greeting request starts the hidden goal
welcome; nothing is sent in the user's name. From
the crew manager the door is CONFIG mode: the dialog closes and the crew manager
re-reads its roster so the new card appears in place; it does NOT navigate to the
Bot's chat and asks for no greeting. A create refused with 409 `data_home_not_owned` (files in the data home belong
to another account, see `cli.md` "Data home owned by another account") shows that
cause in one sentence naming the folder and its owner, then the likely cause (a
root run) and a link to the docs section that explains giving the files back; it
offers no command to copy. A 409 `data_home_read_only` says only that the disk is read-only. Settings shows the same notice on every tab while
`/api/status` reports `data_home_access.ok` false.
The dialog's own success path (cache
invalidation, the post-failure reconcile, the goal stored as
`description`) is identical on both doors; only the caller's `onCreated`
differs. `NewCrewmateDialog` imports its field frame and field components from
`components/crew/crewFields.tsx`, the same module the crew editor mounts them
from, so the two forms cannot drift. That module imports no page, so neither
consumer closes an import cycle through it.

The roster lists a row unasked (`listedByDefault`) when the user starred it;
when it is Bot, the first Bot (key `mate`), listed from the start so its
welcome has a row to open; when it is a Bot the PERSON created
(`dashboard_created` on `GET /api/members`: `source` `kirocrew` and a member
id, which both the Bots page's create and an approved `crewmate.create`
or `crewmate.import` card write through `POST /api/agents`), even while its
chat is empty and was never opened; and, for every other row, when its DM
thread holds a message (`has_dm_message`: the thread's transcript has a row, or
the live slot holds one), whoever sent it -- the user, the Bot, a scheduled
run, an app. The rows the product made on its own -- a template-derived or
synced row, an app's Bot, a legacy built-in binding with no member id -- are
the ones an empty thread hides, as a messages app lists no conversation it did
not start; the search still reaches them, the Bot open in the thread stays
listed while open, and a remembered Bot is restored even when the rule hides
it. The reserved `default` member is never `dashboard_created`, whatever its
record says, and is listed only on a stricter signal: `has_user_dm_message`,
shipped on that row alone, true once its thread (live file, archived segments
or the live slot) holds a message the person sent -- a `user` row that is
neither a `session_send` relay nor automation by the rule the session summary
reads (`session_summary.is_injected_text`; `transcript_person_rows`), so the
roster and the summary agree on whether a person spoke. A welcome, a cron result
(`inject`), an auto-nudge (`nudge`) or a relayed message does not list it, so a
fresh install's roster shows only Bot, and an upgraded install shows `default`
only where the person talked to it. The rule is recorded in
`docs/decisions/2026-10-27-a-crewmate-the-person-created-is-listed-with-an-empty-chat.md`.
Recent
order is by `last_active_ts`, the crew log's fold of the thread's last
`member/message` (see `_recency_for_row`), so the list reads newest conversation
first like a messages app. Starred Bots lead the list under either sort, in the
left dock's `star_order` (below), and every other row follows in the chosen
sort's held order. The client stamps a send on the row bound to the
sending slot (`noteUserChat`: `has_dm_message` and `last_active_ts`), so a
Bot the user just messaged lists and moves without waiting for the crew
log's push or a refetch. A Side Chat question is not a send into that chat
(`sideConversationWire` in `sendTurn.ts`), so it stamps nothing and leaves the
slot's "steer not recorded" notice in place. There is no separate record of the user's own sends: a
plain session is the default custom agent and is nobody's conversation, and a
chat with a Bot is its DM thread. The star, origin and status filters
narrow the rows the roster shows, so choosing an origin does not reach a hidden
row; the search is the one door within the roster list. A team's view
(`?team=`) and the team dialog are built from the whole roster, so they still
list every Bot the user put on that team -- placing a Bot on a team is
itself a choice to use it -- and a team whose Bots are all hidden keeps its
(empty) roster header. Where nothing auto-opens (below md) and every row is
hidden, the roster says so and names the search. A row from an older gateway
that carries no `has_dm_message` is listed, and a `default` row that carries no
`has_user_dm_message` keeps the `has_dm_message` rule. The header count and the filter
tallies count the listed rows plus any hidden row the search reaches. The list
does not end with a line naming or counting the hidden Bots: the owner asked
for that line (added for #21852) to be removed, so the search is the only way
the roster points at them.
Before any of the landing rules, a bare visit opens Bot while no message has been exchanged with it (`resolveMateLanding`:
Bot's row has neither `has_dm_message` nor a live `last_message`), ahead of a
remembered, the last-chatted or a more recently used Bot, at most once per
page mount; once Bot's thread holds anything, that rule answers nothing and the
rules above apply unchanged. A create link followed while a chat is open lands
on that chat, never on this rule.

A starred Bot is also a row in the left dock's Bots group, under the Main
rows (`website/src/shell/nav/matesDock.tsx`). The star is the only switch: there
is no separate pin. The group lists starred Bots in `star_order` (1 is the top;
0 is "not placed" and sorts after every placed Bot, in roster order), shows the
first `DOCK_MATES_LIMIT` (3, in `website/src/lib/dockMates.ts`) behind the same
"N more" / "Show less" toggle (`NavToggle`) as the Apps list, persisted in
`mc-dock-mates-expanded`. Unfolded, every starred Bot is listed and every row
is draggable, so a Bot starred late (sorted to the bottom) can be dragged into
the top three. As with the Apps list's active app, the open Bot's row stays on
screen while the group is folded, as a row that cannot be dragged or dropped
on. On the expanded rail the group's header is a disclosure that puts every
Bot row and the "N more" row away and keeps the header, persisted in
`mc-dock-mates-section-open` (absent reads as open); the icon rail draws no
header, so its rows ignore that key and only the fold applies, and the phone
rail's tiles ignore it. The group sits between the rail's primary rows and its Apps header and
does not scroll on its own: everything above the rail's bottom block (Agent
Capabilities, Settings, the community row) is ONE scroll region, so the menu
row, the primary rows, this group and the Apps list scroll together and the
bottom block stays pinned (#34398). That region fades its bottom edge whenever
rows sit below its fold, except during a Bot or app drag, whose ghost the fade
would dim. The phone rail beside the chat and Bots drawers shows the same Bots
as tiles AFTER the app tiles (`DockMatesTiles`), with no "N more" tile (plus
the open Bot's tile when it sits past the three); that rail follows the same
rule, one scroll region above a pinned Settings and Search. The tiles are not
draggable.
Dragging a row renumbers the whole starred list 1..n and writes every row,
one `PUT /api/agents/{name}` with `star_order` each, because a cached value can
be stale (another device, an unstar); unstarring on the roster zeroes the
cached `star_order` too, as the server does. Drags are ignored while a
reorder is saving, and every reorder refetches the roster when it settles, so
the dock shows what the server holds; a failed reorder, or a roster that fails
to load, shows an `ErrorNotice` beside the rail. The roster read
(`membersRosterQuery` in `website/src/api/membersQuery.ts`, which every reader
of `GET /api/members` spreads) rides out an unanswered request before it fails
and re-reads every 30s while failed, the same `retryThroughRestart` and
`refetchWhileFailed` ladder as the team read below, so a network drop of a
second or two on a refocus shows no notice, and a notice that does show clears
on its own once a read lands. Its Dismiss holds for the rest of that outage,
as the team-read notice's does: the notice stays away while the 30s re-reads
keep failing, and only a failure after a good read (`dataUpdatedAt` past the
dismissed failure) shows it again. A docked Bot's row carries
the rail's one accent dot only while its DM slot is unread (`unreadSlots`, the
Bots page row's own source), so the dot goes the moment the thread is read.
Working (its live DM slot or a session it dispatched, falling back to the
roster's `running`) shows on the avatar's face, never as the dot, and a turn
waiting on the person puts no dot on the row either.
`star_order` lives on the crew record next to `starred`, so it follows the
person to every device; `PUT` refuses a non-integer or a value outside
0..`STAR_ORDER_MAX` with `invalid_star_order`, and clears it whenever the crew
is not starred, so a re-star lands at the bottom. While a docked Bot's chat is
open its dock row is the lit one, not the Bots page row; while the group is put
away, the Bots page row is the lit one.
On the expanded desktop rail each docked Bot's row carries a "..." menu
(`website/src/shell/nav/mateRowMenu.tsx`), the twin of an installed app's rail
row menu, with exactly two items
([decision](../../decisions/2026-11-13-a-sidebar-bot-rows-menu-carries-profile-and-remove-from-the-sidebar.md)).
**Profile** (the card's own `pages.membersPage.profile_tab` label) navigates
through `useGuardedLeave` to `/members?member=<name>` with the
`OpenMateSessionsState` carrier (`website/src/lib/crewMode.ts`) naming
`tab: 'profile'`, plus `leaveGranted` when the ask was answered; the Bots page
opens the card on the tab the carrier names (Sessions when it names none or one
the card lacks) through the schedule-draft guard, which it skips for a
`leaveGranted` carrier (that question was just answered), then clears the
state, so a reload does not reopen it. **Remove from the sidebar** is the
dock's own optimistic unstar (`starred: false`, `star_order` zeroed, refetch on settle); a
failure puts the row back and shows its `ErrorNotice` beside the rail, and focus
moves to the next docked row, else the previous, else the rail's Bots row. The
trigger is a sibling of the row inside a `group/approw` wrapper, revealed on
hover or focus and always drawn where there is no hover; it and the open menu
stop the presses a drag starts from, and it is not drawn mid-drag or on the
drag ghost. The collapsed rail, the phone drawer and the phone tiles carry no
row menu.

The Bots page roster draws the same order: every starred Bot first, in
`star_order`, under both sorts (`starredFirst` in
`website/src/pages/members/rosterStarOrder.tsx`). A small Starred label, the
Starred filter's own word (`StarredRowsLabel`), heads each group's starred rows,
so under the Name sort the list says why it does not start at A. The Starred
filter lists only starred rows, so it draws no label. The held order
covers every row and the starred ones are drawn out of it, so a star or an
unstar re-sorts no other row, and an unstarred Bot returns to its held place. At
md and up a starred row drags among the starred rows of its own team group, and
Alt+ArrowUp / Alt+ArrowDown on a starred row moves
it one place among the starred rows that group shows (a search can hide some),
as on the Sessions sidebar's pinned rows; on any other row the chord stays the
open chat's turn step. Both moves renumber the whole starred list through the
dock's own write path (`useStarOrderReorder`, `website/src/hooks/`), so the
dock and the roster show one order, and a move from either list is ignored
while a reorder from either list is saving. A failed move shows the dock's
`reorder_failed` words in an `ErrorNotice` on the roster. Below md the roster
keeps the order without the drag, as the phone tiles do.

Deleting a Bot is available on this page: the Bot's edit controls
open `CrewEditorModal` in place, and its Danger pane deletes the
mate. A row the listing rule hides is reached through search, or through
the Customize page's Bots tab.

Reopening a running Member DM, including a turn awaiting tool approval,
reuses its captured execution record. The canonical session key, selected
member, live slot store and execution record must agree. This read does
not pin or repair memory while work is active; missing, mismatched or unreadable
identity still refuses. The handler rechecks slot identity after the off-loop
store read, and a link to another session remains a conflict.

The member's presence indicator includes active child runs even while its own
turn is idle. Completion of the member's planning turn does not imply its
delegated work has finished. The roster presence indicator remains active while
only child runs remain. Profile Sessions still lists dashboard sessions created
by the member; child runs do not become dashboard sessions.

Facts, rules and experiences all support correction and explicit forgetting.
Experience correction keeps the same record identity and provenance. A store
marked unavailable still makes a scoped read to obtain its actual refusal, with
Retry and Recovery actions; it never displays cached records as a successful
read. Recovery paginates retired memories and refreshes live recall after an
item is restored. Complete snapshot restoration stays visibly staged across
page visits until gateway restart, and the owner can cancel the pending stage
without changing current memory or its saved backup.

Inline schedules created inside the editor persist `member_id` separately from
the provider template. A legacy schedule carrying only `agent_id` stays in Global
Memory V1 even when that string matches a member alias. The editor lists private
member jobs by exact `member_id`, and an existing job's member is immutable.
Legacy jobs retain their previous template/sequence display attribution and show
"Uses Global memory" in the member's Profile Schedules pane. Displaying an old schedule there
does not migrate it or grant access to that member's member store.

`resolve_effective_model` is the single source of truth for what model a new
session on a crew starts with, highest tier first: the crew's own `model`, the
bound kiro agent's pinned model (skipped for the built-in `kirocrew` agent), the
global `agent.model`, then the installed agent file's model. A per-session pick
outranks all four and is not considered there. The session layer
(`session._session_model`, run by `get_or_create` for a caller that names no model)
answers through the same function, so a bound template whose `model` is `auto`
inherits the global on the chip and in the session alike.

The loader is defensive about hand-edited config: a non-string `model` or
`triggers` collapses to `""`, an unknown `reasoning_effort` collapses to inherit,
and a junk watchdog override collapses to `0`. Every other field declared `str`
on the agent record (`kiro_agent`, `workspace`, `description`, `source`,
`telegram_account`) collapses to its declared default on a non-string value, so a
wrong-typed key reads exactly like an absent one. Two identity fields are the
exception. `memory_store` defaults to the shared store, and `member_id` defaults
to `""`, which reads as "no identity yet". Collapsing either would switch off a
fail-closed check in `memory_stores.py`, so both load as written and the
resolvers refuse them; `kirocrew agent list` shows a malformed `memory_store` as
`(invalid: <type>)`. The roster and config views still mask a non-string on their
own side as defence in depth.

### Bots page code: the facade and its owners

`website/src/pages/members/MembersPage.tsx` is the page's one import path (App's
lazy route and the capture entries import its default export; tests import its
named exports). It composes owners beside it, calling each one where its code
sits in the page's hook order: React runs a component's effects in registration
order, so the order is part of the behaviour, and `MembersPage.owners.test.tsx`
pins it together with the facade's exports and the rule that no owner imports
the facade. The owners are stretches of the hook sequence the page had as one
file, so a few pieces sit where their registration falls rather than with the
responsibility they serve; a change that regroups them reorders registrations
deliberately, reviews that as a behaviour change, and edits the order pin. New work goes to the owner of its responsibility:

| Owner | Holds |
|---|---|
| `MembersPage.tsx` | the composition; the page's selection state (open Bot, crew being edited, open Profile card); the New Bot card and its post-create follow-up; the guide facts and hand-offs; the exit guards (the native confirms the lint allowlist permits); the face-flight overlay |
| `membersPageModel.ts` | pure rules: `resolveMateLanding`, `resolveDefaultMember`, `memberMemoryDisplay`, `panelSitsBeside`, `panelChrome`, the withheld view sets, `createDraftFromHref`, the `?member=` param and the roster width bounds |
| `useMembersPageRoster.ts` | the roster read and its projection merge; per-row live readings (unread, patrol, on watch = monitor OR heartbeat, needs-you, goal); applying the filters to the held order (`sortedMembers`) and the filter menu's tallies, which need those readings |
| `MembersPageRoster.tsx` | the roster column (header and add menu, search, filter menu, chip, team groups, resize grip) and the roster view state: presence, the open Bot's projected record and DM identity (`activeRoster`, `activeView`, `crewmateIdentity`), the persisted filters and sort with the question they ask (`rosterFilterQuery`) and the population it lists, starring, the display order (starred rows first, then the held order) |
| `MembersPageRosterRows.tsx` | `MemberRow` (one roster row, reading its own `roster` projection, drawn through `CrewmateRowBody` plus the star; a plain click on the open Bot's row shows or hides the side panel through the open chat's session-row gesture, `lib/reclickPanelToggle.ts`, on desktop and not over the New crewmate card or a failed open, and while that click would toggle the row carries the session row's tooltip, `reclickPanelTitle`) and `CrewmateEmptyHero` (the empty roster's call to action) |
| `CrewmateRowBody.tsx` | the one Bot row the full roster and the switcher's options share: the face with its presence dot and on-watch ring, the name with the goal mark at the row's top-right corner, the status line (`Stopped` chip, preview; an sr-only "On watch"), and the right-edge needs-you and unread marks, all read off one `MemberSignals` |
| `useMembersPageCrewEditor.ts` | the in-place `CrewEditorDialog`: its registry reads, the admitted-roster latch, the unsaved and in-flight stakes |
| `useMembersPageTeams.ts` | the team read, collapsed groups, the team dialog, and the team view (open, close, grouping) |
| `useMembersPageLayout.ts` | column placement: roster width, pin and fold; the phone top bar; the side panel docked or overlaid |
| `useMembersPageDrawers.ts` | the phone roster drawer, the side panel slide, the swipe bindings |
| `MembersPageThread.tsx` | the open thread (open POST, first greeting, Fresh start, reconnect, confirmed slot), its on-screen readings (pill activity, header insets, greeting card, read marking) and the thread column |
| `MembersPageThreadHeader.tsx` | the floating DM header: switcher chip, back control, identity pill, panel opener |
| `MembersPageProfile.tsx` | the Profile card: open, close and placement (`requestCloseProfile`; `togglePanel` and the `toggle-activity-panel` listener that folds the card when the panel is revealed, plus the drop of a roster re-click's toggle still waiting when the open Bot changes or the page goes), the Schedules draft and its guard, the About line's first-goal read (`profileGoalsQuery`), the face flight with the page's reduced-motion reading, the card's clock, the card render with its Goals tab |
| `MembersPageSidePanel.tsx` | the SidePanel binding to the confirmed slot and its render; the Sessions list and Schedules retention state declared in its stretch of the hook order |
| `useMembersPageNavigation.ts` | `activate` / `openMember`, the drawer pick, in-thread preview links, and the URL sync that decides the open Bot |

The Profile card's Schedules draft is guarded at every exit that would unmount
it. Each piece of that guard registers at its own place in the hook order, so the
pieces sit in different owners:

- `useMembersPageProfile` (`MembersPageProfile.tsx`) declares `schedGuardRef` and
  `schedAtStakeRef`, the two refs every in-page exit reads. It also holds the exits
  that close or fold the card: `requestCloseProfile` (the card's close and the
  header's identity pill) and `togglePanel` (the header's panel opener and the
  `toggle-activity-panel` listener). Two effects there keep a dirty card where it
  is rather than ask: a cross-tab panel reveal, and the phone re-placement of a
  docked card as the floating one.
- The other exits read the same refs where they live: the card's Back
  (`requestProfileBack`, `MembersPageProfileCard`); the phone back / roster
  control (`MembersPageThreadHeader.tsx`); `openCrewWorkLog`, `openCrewView`,
  `openSessionGuarded` and the Dashboard tab's `onOpenProfileTab`
  (`MembersPageSidePanel.tsx`); a Bot pick (`openMember`,
  `useMembersPageNavigation.ts`); and a team open (`openTeam`,
  `useMembersPageTeams.ts`).
- `MembersPage.tsx` assigns both refs once `schedulesMounted` is known, and keeps
  the exits the page owns: the route-leave guard, the published navigation stake
  (`usePublishNavigationStake`, which `NavigationBackGuard` arms off) and the
  `beforeunload` guard. It also holds the Goals tab's draft state (`goalsDraft`,
  `goalsAtStake`, `onGoalsDraftChange`, `mayLeaveGoals`), which the same guards
  ask before the Schedules question.
- `useMembersPageSchedules` (`MembersPageProfile.tsx`) holds the draft's refs
  `schedDraftDirty` and `schedSaving`, `releaseSchedRetention` with the effect
  that re-arms it, and `mayLeaveSchedules`, the question the guards ask.
- `useMembersPageSidePanel` (`MembersPageSidePanel.tsx`) declares, at their place
  in the hook order, `schedAtStake` (the state mirror `useMembersPageSchedules`
  sets; it feeds the published stake and the `beforeunload` guard), `schedReleased`
  and `schedulesMountedRef`.
- `useMembersPageCrewEditor` declares `releaseSchedRef`; `useMembersPageSchedules`
  points it at `releaseSchedRetention`, so a confirmed crew delete
  (`onCrewDeleted`) stands the retention down.

### Bot conversation layout: switcher, Profile, Dashboard, Files

When a Bot conversation is open, the standing roster is hidden at every
desktop width and the thread receives that space. `CrewmateSwitcher` replaces it
in the thread header: the closed Glass chip stacks up to three faces and ends in
a chevron. The page's name (`pages.membersPage.title`, "Bots") is the
chip's accessible name and slides into view on hover, keyboard focus or while
the list is open (a `grid-cols-[0fr]` to `[1fr]` column, cut under reduced
motion); it is not drawn at rest, and neither is the roster count:
what the page is and how big the crew is are not what a reader comes to this
corner for. The action ("Switch bot", `pages.membersPage.switch_crewmate`) is the tooltip.
Its popover lists the roster's own population, not every Bot: the rows
`listedByDefault` keeps (chatted-with, starred, Bot, created by the person,
and `default` once the person messaged it) plus the
open Bot (`rosterPopulation`), the same rule the roster column reads, so
the chip can never disagree with the column. A typed search decides alone and
falls back to the full roster, so a hidden row -- a background or app-driven
crew, a sync-generated template nobody has chatted with -- is reached by typing
exactly as from the column's search (`rosterShows`). It marks the current one,
switches
the thread through the existing verified `openMember` path, and opens the same
`NewCrewmateDialog` as the roster's create entry. The stacked faces are the OTHER
Bots' in roster order — the open Bot's face is already the identity
pill beside the chip, and a second copy there read as a duplicate rather than as
the rest of the crew; it joins the stack only when it is the whole roster, so the
chip never draws empty. Below `md`, the roster remains the first level and the
thread's Back control returns to it.

The switcher lists Bots only. Team headers (and the team view they open),
the per-crew star, the filters and the sort live on the roster
column, and on desktop nothing else reaches them once a DM is open (the Back
control is `md:hidden` and a bare `/members` reopens a Bot). So the
popover's footer carries a second action beside **New Bot**: **Show the
full roster** (`roster_show`) pins the roster column back beside the thread.
A click (or Enter) on the chip itself does the same (#56353), so the chip's
own press opens the column; hovering it, or Tabbing onto it, shows the list
as a popover without moving focus (`useHoverIntent`), and ArrowDown opens the
list with focus in its search, also when hover or Tab already shows it.
Focus moving into a hover-opened list holds it open until it is dismissed.
While a guide step waits for this list to open (`menu:members.switcher`, the
New Bot and Import from file guides), a click on the chip opens the list
instead and holds it up, and hover stands down, so only the press finishes the
step. On a phone (where a channel header can host the switcher) the page passes
no `onShowRoster`, so a tap opens the list; a press on a list hover or Tab
shows holds it and focuses its search. Every close, the chip's roster press
included, clears the search. The pin (`rosterPinned`) is kept per browser,
under `mc-members-roster-pinned` in localStorage, so the roster opens as it
was last left after a reload and in a new tab; the roster header's close
control (`member-roster-hide`) lifts it the same way. The old Settings →
Display → Sidebar switch "Keep the roster open on the Bots page" and the
popover's "Always keep it open" link are gone: `useMembersPageLayout` reads
their key (`mc-members-roster-keep-open`) once, pins the roster when it was
on and no pin is saved yet, and drops it; a tab still holding the old
sessionStorage pin carries it over the same way. A phone mount ignores the pin:
below `md` the roster is a drawer with no pinned column, and a pin at mount
would draw the roster as the whole page on the landing's first frame. While pinned the aside is `hidden
md:flex` (still folded below `md`, where Back is the way), it reserves its width
again for `panelSitsBeside`, and its resize handle returns. The switcher chip
fades out in place (`opacity-0 invisible`, 200ms, a cut under reduced motion)
while the pin holds: the open column is the list it folds, so a second copy
beside the identity pill only repeated it, and its kept box holds the identity
pill where it was. The chip's footer therefore only ever offers **Show the full
roster**. Picking a row from the pinned roster switches the thread and keeps the
pin, and the roster header carries its own close control (`member-roster-hide`,
`md+` only, shown only while pinned beside a thread) that lifts it and fades the
chip back. Each of those two controls disappears under its own press, so focus
moves to what replaced it: the column's search on pin, the chip on close. A TEAM view is not folded: `TeamView` draws no
switcher and its Back is `md:hidden`, so on desktop the roster column is the only
way out of `/members?team=<id>`, and the aside is `hidden md:flex` there whether
or not the pin is set (the pre-switcher behaviour); the pin's close is withheld in
a team view because lifting the pin would change nothing on screen. A failed
post-create roster re-read with no Bot open also keeps the aside `hidden
md:flex`: `rosterShown` reserves its desktop width, so hiding the aside there
would leave a blank reserved column beside the retry notice. The roster column
carries roster-read, patrol-registry, default-crewmate, team-read, and roster
action failure notices. While a DM folds that column away, the visible main
column repeats those notices above the thread; those copies withhold the agent
hand-off because Profile may hold an unsaved schedule draft. Pinning the roster
back hides the duplicate main-column copies at `md+`. The team pane separately
repeats roster-read and team-read failures where the roster column is not on
screen — below `md` — and the pane's copy is `md:hidden`, exactly the column's
own hidden range.

The team-read and default-crewmate notices each carry a Dismiss control
(`ErrorNotice`'s `onDismiss`). One press removes every copy of that notice for
the rest of that outage: it stays away while the read keeps failing, and only a
failure after a good read (`dataUpdatedAt` past the dismiss) shows it again; a
good read clears it unpressed. Both reads ride
out an unanswered request before they fail (`retryThroughRestart`: a fetch
rejection, a proxy 502/504 or the gateway's 503 retries three times, 1s/2s/4s;
every other failure keeps `retryPolicy`). A failed read then re-reads every 30s
(`refetchWhileFailed`), so the notice clears on its own: nothing else refetches
either read on an idle page, and the WebSocket may never have dropped. A
permission refusal (`isPermissionRefusal`: a guest session refused an
owner-only read, `403 owner_only`) is never re-read, since it answers the same
every time and each ask adds a denial row to the security event log.

Because a bare `/members` reopens a Bot, the folded roster is the desktop
norm, so the switcher also carries the live per-crewmate signals the roster column
would. The page hands it the same `signalsOf` resolver its roster status filters
read (`MemberSignals`: running / needsYou / unread / patrolling / goal) and the
same `automationOf`, so a cue here can never disagree with the filter that counts
it. Each popover row IS the roster row: both render `CrewmateRowBody`
(`website/src/pages/members/CrewmateRowBody.tsx`), so what a state looks like is
decided once. Before that the two rows were hand-written twice and had drifted
(the switcher's unread dot was accent while the roster's was `ok`, its second line
was "Working" / the agent template while the roster's was the preview, and only
the roster drew the on-watch mark). The shared row: the `CrewMonitoredAvatar`
face with the `ok` presence dot on its corner while working (no "Working" word:
presence rides the dot) and the on-watch ring; the name with the **goal mark** at
the row's top-right corner, a named `Goal` glyph (`row_goal` "Has a goal") drawn
while the Bot holds a goal (`has_goal` on the roster row) and nothing
otherwise -- a goal is a working Bot's ordinary state, so a word for it on
every row would be noise; the status line, a `Stopped` chip then the preview; and
the right-edge marks, a `warn` needs-you dot plus its `aria-hidden` word
(`team_needs_you`) for a turn parked on an approval or a question, leading the
`ok` unread dot (`unread_message`). The dots are named images, so the state is in
the option's accessible name. **On watch** is the ring alone, visibly: the
`loop_on` word is an sr-only span in the status line so the state is still spoken.
The switcher's option draws no check mark: the open Bot is already the row
with `aria-selected` and the accent-subtle fill, and it is **pinned first** in the
list (the rest keep the roster's order), so its place says which one is open. The
host owns the chrome around the shared row: the roster's star and team indent, the
switcher's `role=option`. Test ids are the shared row's with the host's prefix
(`member-*`, `crewmate-switcher-row-*`).

On watch has two sources and one reading (`isLoopOn`, in useMembersPageRoster.ts):
an active monitor on the Bot's own slot (`isAutomationActive` over the live
automation frames, the legacy registry as the cold-start fallback) OR its
heartbeat on (`heartbeat_on` on the roster row). The row's ring
(`CrewMonitoredAvatar`'s `watch` prop, ORed with the record), the header pill's
"On watch" and the **Scheduled check-ins** status filter (whose glyph is `Radar`,
not `Goal`, which now means "has a goal") all read that one predicate.

Both facts ride `GET /api/members`: `has_goal` and `heartbeat_on`, read off each
member's own goal record (`member_goals.read_goals`) in one thread hop for the
roster (`dashboard/members_roster_goals.goal_facts_for_rows`); an unreadable record
reads as neither, so the row still renders and the Goals tab is where that fault
is reported. The two facts change rarely and nothing else announced those writes
to the dashboard, so `members_roster_goals.start_roster_refresh` (started beside
`crewmate_feed.start`) registers one `member_goals.add_change_listener` that pushes
an `agents` refresh frame on the serving loop -- the frame the roster query already
re-reads on, its key sitting under `kirocrew-agents` -- after a write that moves
either fact from what the last push announced for that member, and after the first
write since the gateway started. A write that leaves both as they were, such as a
key-result reading, pushes nothing.
The closed chip shows a small `warn` needs-you dot over the face stack, and adds
that label to its accessible name, only while a Bot OTHER than the open one
needs you: the open Bot's parked turn is already on screen in its thread.
The dot is absolutely placed, so the chip's width is the same with and without it.
Working and unread elsewhere never light the chip. With no resolver passed, a row
shows only its own `running`, `heartbeat_on` and `has_goal` flags and the chip
stays quiet. The full roster's rows (`MemberRow`, shown while pinned or with no
thread open) are the same `CrewmateRowBody` read through the same `signalsOf`
resolver, so the full roster, the folded switcher and the status filter never
disagree about who is parked on a question, on watch, or holding a goal.

A Bot whose agent file is gone is marked, never dropped. An uninstalled package
or a deleted file leaves the Bot's row in the config, bound to an agent nothing
declares, and that row still holds its memory, chats and schedules. `GET
/api/members` ships `agent_missing: true` on such a row and omits the key on
every other (`dashboard/members_roster_agent.members_missing_agent`, one thread
hop for the roster). It rescans the agents directories first, then names a row
when a complete user-level scan leaves the installed snapshot without the row's
template and its own crewmate file is absent on disk. An existing crewmate file
is never marked, even if it could not be parsed or its directory could not be
listed; a stat error names nobody. That is absence, not the removal
`reset_dangling_default_agent` waits for, so
the mark still shows after a restart; it changes nothing, so absence is enough.
A row on the managed `kirocrew` template or a kiro-cli built-in agent, and a row
whose template the edition or its own workspace supplies, is never named; an
empty snapshot or partial user-level scan names nobody. The roster row draws
an **Agent missing** chip (`CrewmateRowBody`), and the Bot's thread says why it cannot
reply, naming the row's `kiro_agent` as a value when it is non-empty (never a
file path), and how to bring the agent back (for an app's agent, enable it or
disable and re-enable it in Apps › Library, as `missing_agent_reason` says;
otherwise reinstall what provided it, or put its file back). Beside that it
offers **Delete bot…**, with a line that shows only alongside the button: it
opens the delete step, and deleting removes the Bot with its picture and goal
check-ins and keeps its memory and past chats. The button opens the Bot editor
on its Danger zone (`useMembersPageCrewEditor.openCrewDangerZone`), for every
Bot but the default one, which cannot be deleted. The delete is still
the editor's own two-step confirm; nothing deletes a Bot for the person.

Unread is also the one signal drawn OUTSIDE the closed chip. Under it,
in the header's floating band, hangs one small Glass pill per Bot with an
unread message who is not the open one (`crewmate-switcher-unread-pill`, roster
order): the face with the accent unread dot on its corner, then the display
name; the button's name is the Bot and the state (`fmtList`, "oncall,
Unread message") and the tooltip is `unread_message`. A pill opens that thread
through the same `onPick` as a list row, the page clears the unread, and the
pill goes. Past `UNREAD_PILLS` (4) the rest fold into one "+N" pill
(`switcher_more_unread`, `crewmate-switcher-unread-more`) that opens the list,
whose rows carry the same dot, so nothing is lost to the cap (the "+N" pill
bumps the page's `openRequest` counter, which the chip reads to open its list).
No unread, no column. The column (`CrewmateUnreadColumn`, exported beside the
chip) hangs from the switcher chip's bottom edge, absolutely (`absolute left-3
top-[calc(0.5rem+42px)]`, the header's own `py-2` plus the 42px chip, so the
first pill sits right under the chip; not the header's bottom edge, which the
taller identity stack pushes well below the chip): it adds NOTHING to the header's measured height, so the
thread's top inset stays the chip row's and the conversation keeps scrolling up
under the band — and under these Glass pills — the way it scrolls under the
identity pill. Pills float over the text; they never push it. Each pill sits in
its own `motion.div` row inside an `AnimatePresence`: it grows in from the row
above (height and opacity, 220 ms) and shrinks out the same way when its thread
is read; the gap above a pill rides inside the animated row. Reduced motion
cuts to the end state. The column shares the chip's slot rule: desktop only, and faded
out with the chip while the roster column is pinned. A phone gets one dot instead,
on the header's drawer toggle (`member-back-unread-dot`, the `--ok` green of the
roster row dots, not the accent of the pill dot). The toggle is named "Toggle bots,
Unread message" through `fmtList`, and `unreadOthers`, the helper the column also
uses, decides who counts. The chip's own corner dot stays reserved for needs-you.

The thread header (`member-thread-header`: the switcher, the identity pill, the
panel opener) floats OVER the top of the thread: an absolute row with no
solid background, so the conversation scrolls under the Glass pill the way it
scrolls under the composer dock, and the pill reads as a chip on the conversation
rather than a bar above it. Every control on the row is a Glass chip — the
switcher and the panel opener wear the pill's material at their own size, the
phone back button too — because a bare button on a floating row sat on scrolled
text and read as text printed over text; behind the three, a fade filling the
header's own box (`from-bg via-bg/70 to-transparent`) dissolves rows toward the
page colour before they reach the chips, so the chips sit on half-faded ground
while the pane's top edge stays glass. The pane pays for the band with its
scroller's top padding — `ChatPane`'s `topInset`, the header's measured height
(`useMeasuredHeight`, never a constant) plus the pane's own 12px — so at scroll
top nothing hides under the pill (a Bot's chat draws no pinned-prompt band,
so nothing else hangs under it). Whatever can sit between the header and the pane (notices, the
greeting cards) stays in flow in a measured inner box wrapped by an outer box that is padded
below the header by that height only while the inner box has a height (no
`empty:hidden`: a `display:none` child measures 0 but is not `:empty`), and while that box has a height the pane's inset is 0: a card
with controls is never under the glass, and the pane is under the header only
when it is the thing directly below it. The row and its cells pass input through
(`pointer-events-none`); only the controls catch it, so a wheel beside the pill
reaches the transcript. Its cells align to the top (`items-start`): the
identity stack is taller than the chips beside it, and centring would push the
switcher and the panel opener down to its middle. It sits at z-20 — above the pane's own chrome (its
dock), below the floating Profile card (z-30), whose scrim covers it. No hairline under it.

The identity pill is a stack: the Bot's face (with its loop mark,
52px; 36px in the phone bar) on top, resting on a Glass name chip whose top
edge it overlaps by 4px. The chip holds the name and the activity line,
centred. The whole stack is the one button. In the phone shell bar it leaves
the bar's grid (`fixed`, centred on the viewport, an empty cell holding the
middle column), keeps its face inside the 42px bar and hangs its chip below it.
There its width is capped by what the bar's two side groups leave either side
of the viewport's centre (`useBarStackCap.ts`): the nearer side's innermost
control, counted at its 44px touch target, sets the room on both sides, less
4px. The side groups are not equal: a remote crew puts the crew switcher before
the drawer toggle, and the trail holds the search and panel openers. The cap
never goes below the chip's 7rem floor. The lead gives way to that floor
instead: the same measurement publishes a budget for the crew switcher's pinned
chips, which keep only the whole chips that leave the drawer toggle's touch
target 4px short of the floor, and list the rest in the switcher menu as
*no room* ([instances](instances.md), Pinned crew chips). The drawer toggle's unread dot is
absolute, so it does not change the toggle's width or the cap. The cap is measured again when the bar or a
control in it changes size, when a control comes or goes, and on a resize, and
`max-w-[calc(100vw-12rem)]` holds only until the first measurement. A long name
or activity line truncates instead of reaching the side controls, and the button
passes input through
(`pointer-events-none`) with only the face and the chip catching it. The bar's
two side cells (the drawer toggle; the channel chip and panel opener) sit above
the stack (`relative z-40`, passing input through to their controls only), so
where a long chip still reaches a side control the control takes the tap. The
shell's phone offline strip (`mobile-offline-strip`, z-40, the same stacking
context) paints over the hanging chip while it shows, so the phone's only
offline message is never hidden behind the stack;
the transcript's inset is how far the measured stack reaches past the bar. The
bar's stacking context (the shell header, z-45) paints the stack over every
page overlay that opens under the bar, so the whole stack steps out while
one is on screen: the floating Profile card (whose face is already hidden for
the card), the side panel sheet, and the roster drawer (open or mid-slide).
It steps out as `opacity-0` with its face and chip no longer catching taps
(`pointer-events-none`), not as `invisible`: the button stays focusable and in
the accessibility tree, so a keyboard user who opened Profile from it keeps
focus there and can press it again to close the card. The words never fold away
(#19045): this pill is how the reader knows which Bot the page is talking
to, and a face alone does not say that. The loop mark (`CrewLoopIndicator`, "On
watch") is a solid accent ring with one dot orbiting it; under reduced motion
the ring stays and a still dot replaces the orbit. It never uses the green of
the working presence dot.

The centred identity pill opens `CrewProfilePanel`, not the editor. Its name
chip carries a small `ChevronRight` (decorative, `aria-hidden`), the visible sign
that the stack is a door. It sits absolutely at the chip's right edge, centred
on the chip's height, inside the chip's padding, so it never takes width from
the name, which stays centred. At rest it is hidden and it fades in on the
stack's hover or keyboard focus (owner, 2026-11-19). A phone has no hover, so there
the face and chip carry the cue alone. The pill is a toggle, as its `aria-expanded` says: with Profile
already open a press CLOSES it through the same schedule-draft guard as the
card's own close control (`requestCloseProfile`). It must not re-open on the
default tab: `profile.tab` is part of the card's React key, so a card the reader
moved to another tab (Schedules, say) would be remounted and a New schedule
draft inside it destroyed with no question asked. Pointer users rarely reach the
pill under the floating card's scrim; keyboard users reach it every time. The
pill's title row is the display name plus the exact ID in mono when a label
covers it; a label that differs from the ID only in case ("Kiro" over `kiro`)
covers nothing, so the ID line is withheld and the ID rides the name's `title`
(the agent-ID tooltip) instead. When
the chat
SidePanel is closed on a non-phone viewport, Profile takes a 34%-of-row in-flow
column and narrows the thread. On phones it always floats over the thread: the
composed column is wider than a 320px viewport and must never be added there. The
pill unmounts in the non-phone column state and its face flies to the card's head:
one face moves rather than two faces cross-fading. The flight is `CrewFaceFlight`, a
copy of the face portaled to `document.body` (`fixed`, `z-[60]`, `pointer-events-none`,
`data-testid="crew-face-flight"`) tweened on framer's own default layout
clock (`FACE_FLIGHT_SECS`, the `defaultLayoutTransition` the `layoutId` flight ran on) from the departing face's box to the landing face's box, which is
re-read every frame because the landing face moves while the column reveals or folds;
both real faces hold their place with `visibility: hidden` until it lands, and reduced
motion or a face with no box (jsdom) is a plain swap. It is NOT a framer `layoutId`
shared by the two faces: a shared element travels inside whichever surface
owns it, so the card's face was clipped by the card's rounded `overflow-hidden`
shell, its scrolling body and the width-revealing aside until it was already inside
them, and the pill's face was painted under the thread and the folding card, both
later siblings of the header. The docked column's `AnimatePresence` keeps one slot
in both placements, so closing it runs its width exit and the leaving card's face
stays measurable as the flight's origin; the presence is keyed on the card's
placement, so a column RE-PLACED as the floating card (the window crossed below
`md`) is dropped at once with no exit and no flight — a phone-width viewport never
holds the column beside the floating card. Opening SidePanel collapses that Profile
column and restores the pill. If SidePanel is already open, or the viewport is a
phone, the pill opens Profile as a full-height, rounded hover card centred
horizontally in the chat width the open SidePanel leaves; both surfaces remain
visible. The pill stays, but with its face slot held empty (`visibility: hidden`):
the face is IN the card. Opening flies it there with the same `CrewFaceFlight`
copy the docked card uses while the card fades in on the flight's clock, and
closing flies it back while the card fades out — the floating portal is mounted
through `AnimatePresence` so the close plays. The flight fires on the
card opening or closing in either placement; a re-placement (column <-> floating)
flies nothing. The card matches SidePanel's vertical bounds but is not a SidePanel tab
or a second panel. Escape is handled on the card subtree, not the window, so it
cannot close Profile from the roster switcher or another composer. While a
pushed page is open, the covered tab subtree is both `aria-hidden` and `inert`,
so keyboard focus cannot reach controls behind the pushed page. Pushing About or
Notes moves focus to the back control (New schedule focuses its own form), so
Escape still pops the page, and popping returns focus to the control that opened it.

The Bots page's SidePanel visibility has two flags, one per placement
(`panelChrome`). Docked beside the thread, each Bot keeps its own choice under
`mc-members-panel-open:<name>`; a Bot with no choice of its own reads the bare
`mc-members-panel-open` (`usePersistedBool`, default shown), which no toggle
writes. A toggle writes only the open Bot's own key, and another window's
toggle reaches this one through the `storage` event. The header's
panel opener is withdrawn while the docked panel is open, because the panel's
own strip carries the close control. As an overlay it reads a separate
per-visit flag that starts closed and is reset whenever the panel docks, and
the opener always stays. The panel chord toggles only while a Bot is
open.

The Profile tab holds the Bot's own settings (`CrewProfileSettings`):
permission (Normal / Reads / Trust), model and effort, the worker pair, the
**Workers can conduct** switch and the preview switches. They are changed
there, never in the chat. The Profile tab
shows ONE **Settings** row, in the Notes row's group, reading the ceiling and
the model (permission · model; not the worker pick, which beside the Bot's own
name read as a riddle); nothing else of the settings
is on the card. Tapping it pushes the **Settings** page over the card: one
iOS-style group of rows (`profileRow.tsx`: `Row`, `RowStatic`, `RowGroup`),
never a form, where each picker row reads its current value, muted, before a
chevron, and tapping it pushes a single-choice page one level deeper. Both are
the card's own push (`ProfilePagePushContext`, the mechanism the Goals tab's
pages use), which stacks: `open(title, onPop, depth)` pushes at a depth (or
retitles the page at it, popping anything deeper), `close(depth)` drops from a
depth up, `hosts[depth]` is where each level portals its body; a level under a
deeper one slides a quarter-width left and goes inert like the card under the
first, and each level's one back control names the page under it (the first
names the Bot). The picker page is titled with the row's label, one option
per row with the option's one-line description under it (what each permission
mode lets the Bot do; what an Inherited model or effort resolves to), a
trade-off caption under the list where there is one (the effort and worker
pages), and a check mark on the stored value. The options are a radio group:
the checked one is the Tab stop, Up/Down/Home/End move focus, Enter or Space
picks. A pick saves on
the spot and the page stays open with the check moved and any notice shown,
until the person goes back — a refused permission (409) or a failed write would
otherwise pop out of sight. While a save runs the options are held with
`aria-disabled`, never `disabled`: the pick is made from the focused option, and
disabling it would drop focus onto the body, outside the card's Escape handler.
A row that folds while its page is open (the effort rows follow whether the
model reasons, so clearing a stale level from its own page folds its row) pops
its page; the last rendered page keeps painting, held, through the exit slide,
and since the opener is gone the card lands focus on itself (`tabIndex=-1`, only
after a pop, never on open) so Escape still closes it. The lock, a boolean, stays
a switch in the same group, its one line of help as the group's caption. The
Settings row carries the `members.settings` find_ui location and is the
`members.settings` reveal scope (state `crewmate_settings_closed`); the card's
Profile tab carries `members.profile-tab` (a `Tablist` `segments` marker) and is
the `members.profile-tab` scope (state `crewmate_profile_tab_closed`), since the
card opens on Sessions and the row lives on Profile; the Sessions tab, first on
the rail, carries `members.sessions-tab` and is that scope (state
`crewmate_profile_sessions_tab_closed`), and the Bot's own switch on it
(`BotSessionListSwitches`) carries `members.bot-sessions-switch`, described rather
than quoted because its label names the Bot; the Permissions row carries
`members.permissions` (its accessible name is the label alone; the value is its
description), reached by a guide through the card, its Profile tab and then the
Settings row, and sits with its page in a `GuideTrustRootRegion`, so no guide
points at it by id or by name.
Each pick writes the crew record (`approval_mode`, `model`,
`reasoning_effort` on `PUT /api/agents/{name}`) and then the live DM slot, so
the open thread follows at once. `approval_mode` is `""` until the user picks one, and while it is `""` the
thread opens in `trust` (`_seed_member_approval` seeds the slot from `mode or
"trust"`); picking `Normal` is what opens it without trust, and `trust_reads` /
`trust` are applied as stored. `POST /api/agents` takes the same optional
`approval_mode` (one of `MEMBER_APPROVAL_MODES`, else 400
`invalid_approval_mode` before any write) and stores it in the create's own
write, so a caller that must never leave a new Bot in `trust` pins it there
instead of in a later PUT. `kirocrew config set agents.<name>.approval_mode`,
by the dotted key or inside an `agents.<name>` object, refuses a value outside
`MEMBER_APPROVAL_MODES` with the same `approval_mode must be one of ...` message
(exit 1, nothing written, on `--local` too; `cli_config_settings_checks`); unset
(`""` or `null`, the field's default) stays writable. A
stored value outside them (a hand edit, `config set --file`) still loads as `""`,
so the thread opens in `trust` as before, and the loader logs one warning naming
the Bot and the value on each disk read (#53340). A stored choice is applied as stored, a grant already on the slot is
kept, and the seed runs once per in-memory slot (`_member_approval_seeded`), and not after a mode the
owner picked in the chat.
YOLO is never a Bot setting: it is process-global.
The **Summarize old messages at** row is the Bot's `autocompact_pct`
(`agents.<name>.autocompact_pct`, #37072): how full each of its chats may get,
as a share of the model's context window, before it compacts. A Bot's thread
has no context meter (`CrewComposer` drops the composer's session chrome), so
this row is how the person bounds what every wake re-sends. Its options are
Inherited (stored as `0`; the page names the global `session.autocompact_pct`
it follows as the default in Settings → Chat, read from the thread's
`GET /api/chat/slots/{slot}/autocompact`, re-read each time the picker opens;
a failed read shows a plain notice with Try again, and Inherited still names
where its value comes from, without a number; on a
harness that compacts on its own, such as KAS, it names that harness instead,
by its display name (`acpBackendName`),
as the chat composer's meter does, since the global is not used there)
and 20 to 90 percent in steps of ten, plus a stored value outside those steps.
A pick writes the record only: the Bot's sessions read the crew default live
(`crew_autocompact_pct`), and a thread's own override still outranks it, which
the page's caption says when the thread holds one; the page then offers
**Clear this chat's own threshold**, which posts `pct: null` to the thread's
`/autocompact` route (the Bot's thread has no context meter to clear it from)
and leaves the record alone. `PUT /api/agents/{name}`
takes `autocompact_pct` as `0` or a number from 5 to 90, checked by
`crew_autocompact_pct_refusal` over the slot route's own `parse_autocompact_pct`, and refuses anything else (a bool included) with 400 `invalid_autocompact_pct` before any write;
`GET /api/members` carries it on each row.
The permission PUT is compare-and-set: the profile sends
`expected_approval_mode` (the value it last read), and the server refuses a
stale write with 409 `approval_mode_conflict` carrying the stored value, which
the profile then shows. An applied write also moves the Bot's live DM
slot, in the same handler and under the same config lock, through
`apply_approval_mode` (the mutation half of `POST /api/chat/mode`), and every
live worker session of that Bot with it (`crewmate_approval.apply_to_live_sessions`);
the browser never writes a thread's permission. The same setting covers the
Bot's workers, and the hints under the picker say so ("in every chat with
it and in the work it hands to its worker"). Slot trust lives in memory, so
`chat_runner` seeds a Bot's sessions again at the start of each turn,
once per live slot and before the provider is claimed
(`crewmate_approval.seed_for_turn`): the conductor chat (a `member` record on
the conductor) and each worker (a `template` record on `kirocrew-mate-worker`
carrying the Bot's `member_id`), so a session restored, revived or resumed
after a restart runs under the Bot's Permissions instead of asking for
every tool. A mode the owner picked in one of these chats comes back over a restart instead,
while the Bot's Permissions are what they were ([session](session.md), "A chat's Trust or Read
mode is kept"). A session that belongs to a local grant
(`crew_api_app_turn.grant_of`) is not seeded. A worker opened by the conductor takes the record's mode at birth,
not the thread's live grant, read once its own record is on disk
(`crewmate_approval.seed_new_worker`), so a Profile change saved while the
worker was being created still reaches it. A mode written into `config.json` by hand reaches
the open chat and workers only when it is stricter than what they run on
(`test/test_crewmate_mode_follow.py`): when the settings watcher reads it
(`crewmate_approval.follow_changed_profiles`), or as a turn starts before the watcher looked
(`crewmate_approval.settle_for_turn`, from the config the turn loads anyway). A looser one
reaches no open chat: the owner uses the Profile page, `PATCH /v1/crew/owner/bots/{slug}` or
the chat's own picker. While a time-limited grant (`_trust_scope`) is still live, a stricter mode
written by hand ends that grant at once, and the chat lands on the stricter of its own mode and the
new value, so it can end up stricter than the value written: on its own Normal, not on Trust
Reads, which would outlast the grant. Each slot keeps the newest value it was compared with
(`_member_approval_from`), so a mode the owner picked in the chat stands while the file's value
stays the same. One picked before the first turn after a restart is compared from what the watcher read
last (`crewmate_approval.value_at_seed`). The value is the one the two files give together, so after a Profile save the
slot keeps the mode `config.local.json` names, where it names one (`crewmate_approval.taken_by_save`).
A mode cleared or misspelt changes no open chat, nor does a file that cannot be
read; a chat opened again, or restored after a restart with no mode the owner picked in it, starts
from the record as before. A mode the owner picked in a chat that a restart gives back
(`chat_trust_restart.py`) is compared with an edit made while the gateway was down: one that changed the
value ends the pick. A pick made before the chat's first turn is compared the same way: the
pick first seeds the chat as that turn would (`crewmate_approval.seed_before_pick`).
A YOLO turned on in one chat stays on whatever the mode becomes. A hand edit does not end YOLO for
the whole gateway, which a Profile save of Normal does, and sessions a chat created are lowered with it, never
raised. Where hand edits wait for the owner's Apply, all this starts once it is applied. The
governance ceiling still decides each call (`test/test_crewmate_worker_approval.py`). The profile locks its pickers while the
thread is opening or refused.

The DM's composer is `CrewComposer`, handed to `ChatPane` as `composerInput`.
It is the shared `ChatInput` (text, attachments, Stop while work runs and the
composer is empty, and an ordinary Send icon -- never the steer/queue split --
once the person types), in responsive mode without the session toolbar line: no agent, model or effort chip, no context
meter, no approval picker, and no prompt optimizer (as in the pop-out crew
window). What is typed, attached or quoted and not sent is parked per slot
(`useChatPaneDraft`) and comes back with the chat, after a reload too. With that
line gone the toolbar holds only attach, mic and send, so
the box is ONE row -- a capsule: attach, the text, mic, send on a single line
-- while the draft fits on that line (`ChatInput`'s `inlineToolbarWhileFits`).
The text wrapping, a newline, or a staged file, quote or session ref moves the
toolbar under the text (the ordinary two-row shape, 16px corners); cutting the
draft back to one line brings it back up. Fit is measured on a hidden probe at
the single row's column width whatever shape the box is in, so the boundary
does not flutter. Only that change of shape animates (the box's height and the
text column slide together, ~200ms spring, none under reduced motion); a line
wrapping inside the two-row shape lands at once, and the buttons never move --
they sit at the box's bottom edge in both shapes. The glass rim is sized from
the two-row height in both shapes (`rimSize`), so the lit edge keeps one width
as the box changes height. The ordinary chat composer is unchanged.

A turn that ends on an error (a Bedrock throttle, a dropped connection) or never
answered gets the ordinary chat's Resume in two places: the composer's Resume
pill, which takes the send slot while the draft is empty (the placeholder then
reads "Last turn was interrupted -- press Resume, or just type"), and the Resume
button on the newest error row. The DM is never the store's active slot, so
`ChatPane` asks about its own slot (`useChatPaneContinue`):
`selectContinuable(state, slot)` and `selectTurnInterrupted(state, slot)` read
that slot's rows, its stream state and the slots frame's `running` / `stopping`,
not the active mirror, and neither Resume shows while the pane's own send still
waits for its answer (the typing-bubble wait, below). Either press is
`POST /api/chat/slots/{slot}/continue`, sent by `useContinuePress`, the same
hook ChatPage uses. The gateway re-checks
under the slot lock, and a refusal shows above the composer as "Couldn't
continue" with the gateway's reason; a turn starting retires it. An error card
with a remedy of its own (a context overflow, a repeated session start, a
refused feature request, a refused app agent, a start on an install an update
removed) withholds Resume from the composer
too, through the one predicate `newestErrorOwnsRecovery` that ChatPage reads. A
sign-in error (`auth_required`, or `kiro_cli_sign_in` for kiro-cli's own
sign-in) is not one of them: the press works once the sign-in lands, so the
composer keeps Resume and only its placeholder changes,
to "Last turn needs a sign-in -- follow the message above, then press Resume or
send your message again" (`authRequiredIsNewest`, read by ChatPage, `ChatPane`
and a crew's window). That chat's sidebar row reads "Turn interrupted · Sign
in, then Resume", from the slot summary's `interrupted_by_sign_in`: the browser
holds no transcript for a chat that is not open, so the gateway answers the same
question (`newest_error_is_sign_in`), and
`test/fixtures/sign_in_newest_rows.json` holds both to one table. The browser's
predicates let go of the card, and the gateway's `newest_error_is_sign_in` of the
sidebar wording, at a later reply with text or a row that opens a turn (the
browser reads it through `followsUpError`, the gateway through
`system_notices.newest_first_past_file_changes_row`). Both read past the row a
turn's file changes ride on (a text-less assistant row with `meta.file_changes`) when
it follows that turn's error row with only notice or status rows between; after a
tool row it is a later turn's quiet ending (an agent-started turn writes no opener)
and ends the card's claim. Both read past a sub-agent card the gateway wrote under
the assistant role (`is_gateway_subagent_card` / `isGatewaySubagentCard`).
`is_turn_interrupted` and `selectTurnInterrupted` look
through every text-less assistant row. The image repair
card also looks through its own `session_reload` notice. A
split-view pane of an ordinary chat is the same `ChatPane` and offers the same
Resume.

Placement is decided when the card opens, and two things revisit it. A window
that crosses below `md` while the card holds its column re-places it as the
floating card — kept open, not dropped — so no fixed-width aside stands on a
phone-width viewport; the two placements are different subtrees, so the move
remounts the card body, and with a typed Schedules draft at stake the column is
kept instead (the same call the cross-tab SidePanel reveal makes: a misplaced
column beats a draft discarded with no question). And the card is about the open
Bot: whenever `activeName` changes — a Bot switch, a team open, the
phone's Back, a bare `/members` — `profile` is cleared, with no guard of its own,
because every one of those exits already asked the Schedules draft question
before changing the mate. Without that clear the card popped open by itself
over the next Bot, on the previous Bot's tab (the card is keyed on
name + requested tab + accepted-open nonce).

Profile uses the shared `Tablist` component with `labels="active"`: all four tabs
carry Lucide icons and accessible labels, while only the selected tab paints its
word. The tabs are, in strip order, **Sessions**, **Schedules**, **Goals**, and
**Profile** (the work first, the identity card last). The card opens on Sessions
unless the opener names a tab (`openProfile(tab)`: the quiet-chat link and a mate
session's breadcrumb ask for Sessions; the side panel's send badge and the sidebar
bot row menu ask for Profile). No
tab carries a count, and there is no placeholder tab for a view that does not
exist yet. When the side panel is an overlay (a phone, or a window too narrow to
dock it), the send badge closes the overlay before it opens the card: the overlay
sits above the thread column the floating card opens in. The badge carries a
Dismiss button that hides it on every bot's tab for good on that browser
(`mc-dashboard-card-send-badge-dismissed`); the switch itself stays on Profile.

**Profile** shows only the face and name in its head. For the owner (the same
owner check as Pause and Make a copy) the head face is the door to the Bot's
avatar (`CrewProfileFaceEdit.tsx`): a `CrewAvatarButton` named "Edit avatar" opens
the avatar builder on a fresh read of the Bot's record, and Apply saves it with a
`PUT /api/agents/{name}` that carries `avatar` alone, through the same draft and
payload helpers the editor uses (`crew/crewAvatarDraft.ts`). Cancel writes
nothing; a failed upload or save keeps the builder open with the error and the
old face; while the builder is open or its save is in flight it joins the
page's exit guards as the starters box does; a teammate's face stays a picture. Its body carries the crew
description (two lines with a pushed full-text page); when the registry read fails,
the About section shows the shared actionable `ErrorNotice` above any retained
description, and only omits the no-description claim when no cached description
exists. Profile carries no monitor readout: what the Bot watches is the
Schedules tab's business (below). Every avatar and Profile surface shares the normalized record and strict `isAutomationActive` visual predicate through `CrewMonitoredAvatar`; that predicate extends `isAutomationRunning`, the broader lifecycle truth that keeps unsupported active records inside chat-sidebar close safety and its running filters. The Members page uses the strict predicate for its roster mark, header label, face flight, and **Scheduled check-ins** filter: a non-actionable record is lifecycle-busy but cannot truthfully make a visual on-watch claim. The roster row, the header pill and that filter OR the predicate with the Bot's heartbeat (`heartbeat_on`, `isLoopOn`), the other way a Bot acts on its own; the Schedules patrol row and the face flight read the monitor record alone. Live Redux frames remain the first source for roster and header visuals, while the card's existing `session-automation` slot query supplies retained stopped state and full owner-gated details. A failed owner-gated read deliberately hides the card's local avatar mark and its Schedules patrol row even when Redux still has a reduced live record; the roster and header keep their live mark, but the card never turns a failed authorization or refresh into a claim. A failed roster refresh likewise discards its last-good legacy fallback, because stale active state cannot support a current visual claim. Missing cold reads cannot invent an active mark.
Memory and
Workspace sit side by side, but Memory is a flat readout — a solid `border-border`
hairline, transparent background, no hover and no pointer; never dashed, which is
this card's empty language (Sessions empty) and would make a
set binding read as not set up — while Workspace keeps the filled clickable-card
treatment with its hover. Under the tiles, in its own box, one **Credits used**
row pushes the spend page (Credits used and Usage, described with the Goals
record below). Notes, Permissions, and Model follow.
The pencil, Permissions, and Model entries open `CrewEditorModal`;
the card introduces no configuration writer. Memory is a non-interactive binding
readout — it never opens the unrelated generated Dashboard. The Workspace tile's
label comes from the crew record's `workspace` field: that field is the
configured workspace's NAME (a key into the workspaces list, `default` for most
Bots), not a directory, so no folder name is taken off it. A rename changes only
the Bot's label, so the workspace made for it keeps its `member-<slug>` name and
folder; when the field is exactly `member-<slug>` of the Bot's own roster slug,
the tile reads the Bot's current name instead, and any other value (`default`, a
named workspace, another Bot's `member-*`, or the Bot's own name shortened past
40 characters or numbered on a collision) is shown as-is. The tooltip
is the stored name either way, and the editor's Workspace field and the
Workspaces list still show the stored name. Workspace opens
SidePanel Files, and Files / Terminal are rooted in `projectDir` = the live DM
slot's `project` — the directory the backend resolved that name to when it opened
the member slot (`default_project_dir`) — never in the name itself, which rooted
them in a folder literally called `default`. When Profile occupies its docked
column, an accepted Workspace navigation closes that card before revealing
Files; otherwise the card and side panel would both remain docked, and the
schedule draft whose discard was just accepted would stay mounted. A floating
Profile remains mounted because Files opens beside it, so Workspace from a
floating card never asks the Schedules draft question: that question belongs
only to an exit that unmounts the card, and asking it there let "keep my draft"
block Files for a draft that was never at risk. The Notes row's sub-line says what
tells it apart from the Memory tile beside it ("Its own working notes ·
read-only"), since "Private to this mate" and "What it keeps in mind" read as
one thing.

**Notes** is a pushed page inside Profile and renders the Bot's self-maintained
briefing (`members/<slug>/briefing.md`) read-only, as markdown, through
`GET /api/members/{slug}/briefing?member=<name>`. It shows no repeated identity
row: the pushed-page bar already names the Bot and Notes. A line above the
body, rendered in every state, says the Bot writes these notes for itself
and that they can be read here but not changed. The response carries
`slug`, exact `member`, `supported`, `text`, `updated_ts`, `redacted`, and
`truncated`. Empty text plus a null timestamp is the normal no-notes state.
Unsupported platforms fail closed and say that notes cannot be read on this
computer.

The briefing has no dashboard editor or file pointer. Its bounded reader redacts
exfiltration URLs and credentials before applying `MEMBER_BRIEFING_MAX_CHARS`,
then drops a split tail. The prompt path composes the same helpers. The read opens
the unresolved `members/<slug>` component through the pinned `O_NOFOLLOW` walk,
so replacing a member directory with a symlink cannot redirect the read. The exact
member must derive the slug, exist, and be the only crew deriving it; a collision
returns `409 briefing_slug_ambiguous`. Redaction and truncation are visible lines,
not tooltips. Owner gating, app-token denial, and the `members.briefing.read` SEL
record are unchanged.

**Schedules** also answers what wakes the Bot WITHOUT a schedule. While the
Bot's own slot holds a `work-ledger` goal loop -- the patrol the conductor
prompt arms over the tasks it handed out, or the gateway's default patrol after
a bind -- active, or retained after a stop that is not a finish (`patrolLoopOf`
in `CrewOnItsOwn.tsx`: a loop that ended on `monitor_terminal` or
`stop_sentinel` has nothing left to watch and cannot be revived, so it is no
row), the tab's **Proactive** header holds one more row after the Heartbeat and
check-in rows, **Watching its tasks** (decided 2026-12-02, docs/decisions);
with no such loop the Heartbeat and check-in rows alone sit under that header. The row is in the
schedule row's grammar: the state pill reads **Running** or **Paused**; line two
says what wakes it ("Wakes when a task reports back, or every 15 min", the
loop's interval in short unit words, so a translation reads `15 分ごと`, never
`15mごと`); line three is the facts a person acts on -- last check (or
"Has not checked yet"), "Next in" only while the next due time is still
ahead (a late loop promises nothing; "Next in 13 min", the same short unit
words the schedule rows' countdowns use, so ja reads `次回は13 分後`), and
the open-item count from the masked crew-board read (`GET /api/crew-board`,
omitted while unread or when the slot owns no ledger, a 404 that is not
retried). A stopped patrol replaces last/next with one phrase: "You paused
it" (`manual` / `user_stop`), "Hit its time limit of 7 days" (`runtime_budget`,
the limit in short unit words too), "Hit its check limit" (`cycle_cap`),
"Stopped while waiting for your approval" (`approval_stalled` /
`approval_stall`), "Its chat was closed" (`session_close`), and the plain
"Stopped" for every other code, never the raw value. A stop that is a FAILURE
(`session_start_failures`, `session_unavailable`: "It could not start a check";
`structural_terminal`, `model_refused`, `interrupted_cycle`,
`consecutive_failures`: "Its last check failed"; `sentinel_dropped`,
`verdict_stall`, `completion_evidence_unavailable`, `invalid_monitor_record`,
`unsupported_monitor_version`: "It could not keep watching the way it was set
up") is an error and renders through
`ErrorNotice` under the row, each ending "Resume to try again"; a held
`unverified_row` renders the same way and reads "Its saved record was
changed outside the gateway. Check it, then Resume." Line three then
carries only the open-item count. While the row is present the list's empty line
reads "No schedules yet." (`selfWaking`), as it does with the Heartbeat on. The budget bookkeeping
the loop record carries (check count and cap, runtime clock and budget) is
shown nowhere; it surfaces only as that one phrase when a budget ended the
loop. The row's one control is **Pause** while it runs and **Resume** once it
stopped, both the composer popover's own write (`PATCH /api/autonudge/{id}`
with `active` alone, `api.autonudgeSetActive`); a success invalidates the
shared loops query and the card's slot snapshot, a refusal renders through
`ErrorNotice` under the row with no hand-off (the page may hold a schedule or
crew-editor draft). A write in flight is published into the same guards as the
Heartbeat row's (`heartbeatBusy` on the card, the host's leave guard), combined
with it, so the tab rail, close and navigation refuse to unmount the row until
the write settles. A pull-request watch or a plain timer on the slot marks the
avatar but is no row here: that is the chat composer's popover's surface. The
row renders no prompt, wake text, sentinel path or session key.

Under the same **Proactive** header, first, sit the **Heartbeat** row and the
three goal **check-ins** (`CrewHeartbeat.tsx`, `CrewHeartbeatRow`, mounted
through the card's `heartbeatBody`); the header pair renders whenever either
body is present, and the list stands alone with neither. Then, under **Your
schedules**, the next enabled wake, then one `CrewScheduleList` row
per schedule attributed to this mate. The Heartbeat and the check-ins sit here,
and the Goals tab has no Check-ins card (decided 2026-12-02, docs/decisions,
superseding 2026-10-22): each wakes the Bot without a schedule a person wrote,
and "what wakes this Bot on its own" is this tab's question. The Heartbeat row is a full-width card: a
tinted tile, its name, ONE short truncated line under it ("Every 1 hr, finds
work on its own" while off; "Each run uses credits." while on, since the
interval picker under it already names how often and the daily bound,
`wakesPerDay`), and its switch at the right (a switch state,
never "Running", which read as work in progress beside the Bot's Idle);
while it is on the interval picker (`HEARTBEAT_INTERVALS`, each option naming
its daily bound) shows under the line, and under it **Only between**: two
whole-hour pickers, the start (00:00 to 23:00) and the end (the hours after the
start, up to 24:00), 00:00 to 24:00 by default; the start, the dash and the end
are one unbreakable group (`crew-heartbeat-hours-range`), so in a narrow card
the group wraps under the label as a whole and the end never drops alone. A start at or past the end moves
the end to the hour after it, so the window is never empty, and the daily bound
on each interval option counts only the wakes inside the window
(`wakesPerDay(interval, from, to)`: 08:00 to 20:00 hourly reads "up to 12 runs a
day"). Under it sits the **Check-ins** card (`CrewCheckIns.tsx`), moved here
unchanged in look from the Goals tab: its header, then the three tiles in a
row (**Daily Goal Reminder**, **Weekly report**, **Monthly review**) saying on
or off and when they run ("09:00", "Mon · 09:00", "Day 3 · 09:00", or "Off"),
inside ONE button that pushes the **Check-ins** page over the card, so the row
carries one control and a screen reader hears every tile's state as its name;
"Set a goal to turn these on." above the tiles while there is no goal. Under
the tiles one accent link, "Reports appear on the Goals tab ›", switches the
card to the Goals tab through the rail's own guards (`ProfileTabSwitchContext`),
since the Weekly report and Monthly review write the reports listed there. The
Check-ins page holds the three switches (label and toggle per row, disabled
with no goal), the weekday and day-of-month pickers under their switch while
it is on (disabled with no goal), and, while any check-in is on, the one
**Time** all three share; a failed save is said on that page with the hand-off.
The rows read and write the goal record's `schedules` (`useMemberGoals`, the one
goals query the Goals tab shares, so there is no second fetch;
`PUT /api/members/{slug}/goals/schedules`, one gateway-owned cron per switch,
`dashboard/goal_reminder.py`), through one mutation that serializes their
writes. A failed read shows the goals load-failed notice, with Retry,
where the row would be (this tab has no other surface for that record); a
failed save shows the agent hand-off notice. A write in flight is published
as busy into the card's leave guard through the Goals pane's publisher (the
two bodies are never mounted together), so close, navigation and the tab rail
refuse to leave Schedules until it settles. While the Heartbeat is on, the
schedule list's empty line reads "No schedules yet." (`schedule_none_self_waking`)
instead of "Nothing wakes this Bot on its own yet.", which the row above
would contradict, and so it does while a goal check-in (daily, weekly or
monthly) is on. The New schedule page's empty line follows the same rule. Each row states its name, active/paused/
running state, cadence, previous run, result, and next run. A failed list read
shows an actionable `ErrorNotice` above any retained rows instead of replacing
them. A failed previous run remains an inline row status and also produces one
shared actionable notice below the list, outside the row buttons. It carries no
strip badge. A row
opens that job's detail on `/schedule?job=<id>` (edit, pause, run live there);
the explicit `Open Schedule` footer opens `/schedule`. `New
schedule` pushes the existing
`CrewWakeSection` create pane into Profile with its form already open, so the
single New schedule action lands directly on the requested task. The pane is
mounted `chromeless` there: the pushed page's bar already says "New schedule" and
holds the one Back control, so the section withholds its own heading row (the
"What wakes this mate" title, the New / Cancel toggle and Open Schedule) —
two titles and two close controls stacked on one short page read as two things to
dismiss. Back is the one exit and still runs the draft guard. With no toggle to
return focus to, the collapse after a save lands focus on the section itself
(`tabIndex={-1}`, script-focusable only) rather than letting it fall to the body.
The form's
pinned-crew hint is the host's sentence here too (`pinnedHint` →
`JobForm.lockedAgentHint`, `schedules_pinned_hint`: "Created from this Bot's
profile, so the job runs as this mate"), like the section's `heading` /
`blurb` / `emptyLine`: the editor's own copy still names the crew editor, and only
the editor shows it. Attribution,
validation, and the write path are shared with the crew editor rather than copied.

A private schedule's `member_id` is the Bot's immutable slug; `agent` and
`agent_sequence` remain display-name fields. `wakesCrew` therefore receives both
slug and name. A schedule with neither a `member_id` nor a bound agent/sequence is
owned by no Bot and stays only on `/schedule`, including for the default
crew. `ownedOnly` suppresses only that fallback; legacy name-attributed schedules
still list. The Profile surface never needs to read which crew is default.

The pushed create pane reports dirty and saving state through `CrewWakeSection`.
Profile close, pushed-page Back, a local SidePanel reveal that folds Profile,
the quiet-chat link to Profile Sessions, switching Bots, opening a team,
session navigation, route navigation, browser Back, and unload all use the
page's existing schedule guard. Cancel keeps Profile and its draft mounted. A
SidePanel hide (including the panel chord and overlay scrim), a transcript file
open, and a Side Chat switch do not ask: all three leave the separate Profile
card mounted, so no draft is at risk. A SidePanel reveal received from another
browser tab cannot be declined, so it leaves a dirty Profile column mounted
instead of dropping the draft; without a draft it keeps the ordinary
fold-to-pill behavior. A save in flight refuses an exit that would unmount
Profile. A typed draft asks once; accepted discard releases only that exit. Side
Chat remains a dynamic tab, and **Ask about this** keeps its synchronous
contract: it focuses Side Chat and returns true while the Profile draft remains
mounted.

**Sessions** lists every session the Bot dispatched, at any depth: the live
slots whose `mate_root` is the Bot's DM slot (birth `created_by` alone does not count), merged
with the Bot's `GET .../crew-workers` answer, which adds closed sessions, the
ledger line and the server's group (`MateSessionsList`, `liveMateWorkers`). That
answer is re-read on the same slot-store push the Crew tab's list uses
(`useCrewWorkersPush`) and on its 60 s fallback poll, not on a timer of its own. While
the Bot's thread is live, the same sessions leave the person's own lists (sidebar,
Recents, grid, unread counts and a person's `GET /api/chat/slots`; `crewModeView`,
`crew_mode.list_view`), unless a switch keeps them listed. Two switches do:
**Show every bot's sessions in Sessions** (`dashboard.show_bot_sessions_in_list`,
off by default, only in Settings > Chat > Sessions, `ShowAllBotsSessionsRow`)
lists every Bot's sessions, and while it is on no Bot's own switch applies; while
it is off, **Show {name}'s sessions in Sessions** (the Bot's
`show_sessions_in_list`, the one switch at the top of that Bot's Sessions list,
off by default, so a Bot whose config leaves it unset is not listed) decides for
that Bot. Each switch's line says in plain words where the sessions show: on the
Sessions page (the nav's own name, `nav.sessions`), in the Bot's folder. The server folds the
two into one stamp on the Bot thread's row (`bot_sessions_listed`,
`crew_mode.mate_lists_sessions`), which `list_view` and `crewModeView`
(`mateThreadsHidingSessions`) read; while the global one is on, a Bot's own switch
reads on, cannot be pressed, and its line names the Settings switch as the reason
(`BotSessionListSwitches`). A listed session
sits in its Bot's home folder, so the Sessions list groups them by Bot, and it
opens like any other row. A session's wait still reaches the
person as a wait: while it waits on a tool approval or a question, the Bots
roster marks the Bot as needing you (`mateNeedsYouByKey`), the side panel's
Sessions tab counts it, and All Dashboards shows a card on the Bot thread that
opens the Bot's Profile on Sessions (`mateWaitingThreads`, `MateChatNotice`), and
the Command Bar's Needs You lifts the Bot thread with the Answer pill and a row
that opens the Bot on the Bots page (`useCommandBarOverlayRootRows`); a Bot
thread's own approval or question reads as any session's. A Bot
thread's All Dashboards card links Open session to the Bot on the Bots page, as
its Sessions row does (`opensElsewhereOf`), since the chat page does not render
a Bot thread. The session's own alerts are unchanged, and its unread stays on
its own key, out of the counts; the Bot thread's unread mark is the Bot's own messages. The tab keeps its name (a recorded decision), but its empty
box speaks the reader's words, not the mechanism's: a first-time user has no
model for why a Bot would "drive sessions", so the box says session, chat or
driving nowhere. The
empty box (`crew-profile-sessions-empty`, the testid keeps the internal noun)
explains the mechanism in those words — a lead naming the Bot ("When a
big job comes in, {{name}} brings in a few workers to share it.") and one
line saying the list fills here and is empty now — under an illustration
built only from the brand mascot assets (`ghost-poses` pose-7 as the
Bot, an accent `ArrowRight`, pose-4 and pose-6 at 30% opacity as the
workers not here yet). The poses are fixed-palette `<img>` assets, so the fade
is an opacity, never a recolour, and reads on both palettes. Rows are grouped as the Crew panel groups them (approval, working,
"Waiting on <mate>" for `with_conductor`, interrupted, waiting, done), with Done folded. A click
opens that session in the side panel's **Sessions** tab (below), revealing the
panel; a docked Profile column closes behind the schedule-draft question. The list counts only
rows stamped `mate_root`: a session adopted or released away keeps its birth
`created_by` but is no longer the Bot's. A list 404 naming `not_crew_mode_root`
(the Bot thread still restoring) keeps polling; any other 404 is a gateway that
does not serve the route, and stops. Open approvals and questions say to open that
session from the sidebar to answer them. The recap (`GET .../crew-workers/{worker}/recap`,
`handlers/crew_worker_recap.py`) is read from records only, never the
model-written intent summary: the work item's title (else the slot title),
status, reason and state, last report summary, PR link (`pr` on the acceptance's repo,
else a reported artifact that `urlsplit` parses as a GitHub pull-request page), the conductor's decision, and
`last_report_at` (else the session's newest `turn/completed`), plus the pending
requests of its `approvals` fold and the count of open `ask_question` calls in
its `tools` fold. A session with no report (no item, or an item with no summary or
status) carries `task` and `task_at`: up to four lines of the newest message the Bot (the root, or the
worker's own dispatcher on a live row) sent it: a `[sent by session <key> via
session_send|create|broadcast]` row with no human-turn marker, markdown
stripped, redacted, then cut to 400 characters, shown as "Last task given". A direct
send shows the row's time. The recap omits the time for a task delivered after a hold
or a queue. A restored queue entry counts only if its relay names the sender in the
message header. If the opener is recovered before its transcript row was saved, its
copy keeps the recap's exclusion and delay verdicts, never the sender or authority
marks used to decide them. A new fork records the id of its last copied row. The
recap skips the copied prefix. A fork with a recorded head or tail direction can also prove a copy by
finding the row id in the named parent's bounded transcript. Keeping a fork carries
its existing marker only if it identifies exactly one kept row. A kept chat never
reads its temporary source. If its marker is absent or cannot be found, it shows the
newest task as an ordinary chat would. An older copy with neither a direction nor a
marker does the same. If the parent of a directed fork cannot be read or its bounded
read does not contain the row, the worker's task remains visible. The parent lookup
uses only current page indexes already in memory; it does not build one under lock.
A loaded window is read first. A window still pending after a
restart, a window with no such row left, and a closed session read the bounded saved transcript
(`crew_workers._closed_rows`) (`2026-11-12-a-bots-sessions-tab-opens-a-session-and-shows-the-task-it-was-last-given.md`).
It says "No report yet" only when the Bot never sent one; open
approvals and questions still show. The work item is looked up on the root's ledger
first, then on each crew member's; a ledger with no store, the root's included, is
passed on one stat (`crew_workers._store_present`), as the list's board reader does.

The side panel's **Sessions** tab (`BotSessionsPanelTab`, `CREW_SESSIONS_TAB_ID`)
is the second host-owned leading tab, after Dashboard and before Workspace.
Dashboard stays first, the load and preview focus target, and is unchanged. The
Sessions chip counts the Bot's open sessions waiting on the person (a tool
approval or an open question). The tab renders the same list as Profile >
Sessions; a row click opens the session inside the tab: a header (back to
Sessions, status dot, title, a Recap toggle that shows the recap above, and
Open in chat, which leaves for `/chat` on that slot) over a `ChatPane` bound to
the worker's slot, so the person reads and types to it while the Bot's thread
stays on the left. Back or Escape returns to the list. Which session is open is
kept per Bot (`openSessionBy` in `useMembersPageSidePanel`), so it survives a
switch to Dashboard and back. A session that is not open offers **Reopen
session**, through the resume route (`POST .../resume`) without making it the
chat page's active session; a session
on another crew says where it runs. A row whose session's browser is live
(`isBrowsingNow` over the live-browser store) shows **Live**, which opens that
session's browser big in the panel's Preview tab. Its accessible name is the
visible "Live" and then the row's title (`aria-labelledby`), so several Live
buttons read apart. A link `/members?member=<Bot>&session=<key>` opens in place
and, once that Bot's thread is confirmed, opens this tab on that session when the
list or the key's recap names it as one of the Bot's. The tab says so when the
server answers that the key is not the Bot's, or when the recap could not be
read, and in that case the link waits for the next read.
Child subagent runs remain presence for the roster but are not dashboard
sessions. Every page-level request to open Profile — including a second use of
the quiet-chat Sessions link after the reader changed card tabs or pushed a
page — advances the Profile open nonce and remounts the card at the requested
initial tab. The nonce advances only inside the action admitted by the schedule
draft guard, so a veto neither remounts the card nor loses its pushed form.

The Bot's thread draws no card for a worker's browsing, so the panel's Preview
tab follows the Bot's sessions as well as its thread (`SidePanel.browserFollowKeys`,
every open session stamped with the Bot's `mate_root`): its Agent browser switch
appears once any of them has browsed and opens on the one browsing now, else the
turn that started last. A worker's big view names that session in its header
(`SidePanel.browserFollowTitles`, `BrowserLiveStage`'s `sessionTitle`). The page
registers as the browser stage host (`registerBrowserStageHost`) while its thread
is confirmed, so a worker's stage opens in the Preview tab. The host hands the
thread's own key back to the store as a sheet: Expand or Replay on the Bot's own
browser card in its thread opens the full-screen sheet that card hosts, as on a
page with no host. A worker's pane in the Sessions tab draws no browser card (a
`ChatPane` names no session to `TurnBlock`), so the panel's Preview tab and Live
are where this page shows a worker's browser. While the thread is not confirmed
(it re-confirms on every reconnect, or its open failed) the Preview tab is
withheld and the page is no host: a shown stage closes and Live is not offered.
When a docked Profile keeps its schedule draft, the worker's stage is dropped, so
no card says it is showing in the side panel, and an open reply thread stays; the
reply thread steps aside only once the Preview tab opens. The tab shows one big
view: a stage opened for another of its sessions closes the older one.

**Goals** (`CrewGoals.tsx`, `CrewGoalsPane`) is the Bot's goal record
(`member_goals.py`), shared by the user and the Bot, never written to
`member-rules/`:

- the **goals**, a list with no cap on its length (`goals: [{id, text,
  created_at, updated_at, updated_by}]`, each id `g` and 8 hex digits, each
  text up to `GOAL_TEXT_MAX_CHARS`). The user adds one (`PUT
  /api/members/{slug}/goals/long-term` without `goal_id`; `expected: ""` means
  "no goal yet" and is refused once there is one), replaces one (`goal_id` plus
  a compare-and-set on `expected`), and removes one (an empty text with its
  `goal_id`, or `DELETE .../goals/items/{goal_id}`, which keeps it and which
  milestones served it as `removed_goal` for one inline **Undo**, `POST
  .../goals/items/{goal_id}/restore`; when it was the last goal, the check-ins
  its removal turned off are kept too, and the Undo turns them and their
  schedules back on, `member_goals_check_ins`; when the schedules cannot be
  written they go off again and the Undo answers 503 `schedule_failed`). Two goals with the same text are refused
  (`duplicate_goal`). A goal is numbered by its place in the list, and that
  number is what the tab, the card and the Bot's context all show. The
  Bot only proposes one (`set_goal` -> a `crewmate.goal` card: add, or a
  new text for one goal by id). While the Bot's Heartbeat is off and was never
  declined (the raw record's `heartbeat_offer` is not `declined`), the goal
  card also carries a **Heartbeat checkbox**, checked by default: "Keep this
  moving on its own (Heartbeat)", with a note naming the Bot's own interval
  ("Runs about every 1 hr", the default 60) and that each run uses credits and can
  be turned off any time. It is the card's editable `heartbeat` param (default
  true; the gateway sends it as a `heartbeat_offer` change row with `interval` and
  `per_day`, which the dashboard draws as the checkbox in `GoalBody`, never as a
  change line), and flipping it re-previews the card. Checked, the apply plan is
  the goal write then the same schedules-route write a `crewmate.check_ins` card
  makes (`heartbeat: true`, `expected: {heartbeat: false, interval}`), so the
  Heartbeat turns on through the same hooked route and governance; its Undo takes
  the goal back first, the one step an edit or a linked milestone can refuse, then
  turns the Heartbeat off (`expected: {heartbeat: true}`), so a refused Undo leaves
  both as they were. When that was the last goal the check-ins went off with it, and
  the Undo ends there. A Heartbeat already off counts as that step done
  (`set_schedules(held_is_done=True)`, armed only on a goal card's Undo steps),
  so the goal still comes back; on Apply the same mismatch stays a 409, so a
  Heartbeat the user turned on by hand is never recorded as the card's and its
  Undo never turns it off. Unchecked, only the goal is written. Either way the goal write carries
  `heartbeat_offer` (`accepted` / `declined`), stored as the record's
  `heartbeat_offer` in the same write: a decline means no later goal card shows
  the checkbox, and with the Heartbeat already on there is none either. A
  Heartbeat accepted and later turned off is offered again. Removing the last
  goal turns the Heartbeat off and forgets an accepted answer (a decline is
  kept), so the next goal saved on the Goals tab is offered the Heartbeat
  again. The Heartbeat state
  is left out of the goal card's compared snapshot (`comparable_state`), since
  its own step is a compare-and-set; a goal card stored before the checkbox has
  no `heartbeat` in its snapshot, offers nothing, and still rebuilds
  (`change_cards_records.rebuild_record` accepts its old `editable` list). A record written before goals were a list holds
  one `long_term` string: it reads as a one-goal list under
  `member_goals.LEGACY_GOAL_ID` and is written in the list shape on its next
  write. When the owner lists `goal` (or `key_results`) in the Bot's
  `agents.<name>.self_apply`, a `set_goal` (or `set_key_results`) from the
  Bot's own thread in one of its own check-ins (the Heartbeat, or a daily,
  weekly or monthly check-in: `goal_reminder.fire` dispatches it with
  `goal_checkin=True`, which sets `slot._turn_goal_checkin` for that turn, read
  as `handlers.guide.REQ_CHECKIN_TURN`) that no other text reached is applied
  for it. Other text is anything `slack.turn_requester.forget_turn_requester`
  marks: a steer (the owner's included), queued context or a sub-agent notice put
  in front of the prompt, an answer to the Bot's question card, a typed form
  answer or a typed rejection reason; it clears the mark. The rule is outside
  text: only text someone outside Crew can shape (a person's words, a tool
  call's own arguments or title, a page's text) ends a check-in. A host notice
  that names the call does: a refusal (`chat_turn/deny_chokepoints.py`, and one
  steered from below the dashboard by the ACP permission floor or the batch
  write guard through `deny_notice.steer_notice_into_refused_turn`, which finds
  the turn's slot bound for its task by `turn_requester.bind_turn_slot`) and the
  repeat-loop warning clear it through `slack.turn_requester.end_goal_checkin`,
  which leaves who asked unchanged; so does a linked Slack thread's parent
  message added to the prompt (`chat_turn/prompt_assembly.py`), and a PreToolUse
  hook note steered once its call is approved (`chat_turn/pre_tool_gate.py`). Crew's own fixed wording, and lessons or
  pinned memory steered back in (content the turn's own prompt carried), do not:
  a tool's result already reaches a check-in, so they add nothing it lacks. The exception is a
  `set_goal` that adds a goal (no `goal_id`), which stays a card because its Undo
  deletes the goal and would drop milestone links made since; every other turn
  (one a person sent, a sub-agent result, a goal-setup nudge, an app's wake, a
  check-in other text reached) keeps
  the card for the owner to press
  (`handlers/member_self_apply.py`): the card is proposed as usual, one
  critical SEL row (`member.self_apply`, `self_apply_started`, the card id
  and its change lines) is written first and a second says `self_applied`
  once the write is made; the card's own checks run (`changed_since_preview`, a
  pending card only), and its first step's write runs through
  `handlers/member_goals.locked_goal_write`, the owner routes' locked writer,
  with the step's `expected` (`updated_by: crewmate`). The card is stored
  `applied` with `self_applied: true` and its Undo, which the owner presses as
  for any applied card, except that this Undo never drops old readings to fit
  the record: one that would is refused (`record_too_large`,
  `member_self_apply.undo_keeps_readings` around the owner routes' write), and so is
  one that would remove a milestone the card added that has readings now
  (`changed_meanwhile`, in `member_goals.restore_key_results`). A goal card raised this way is proposed with its
  Heartbeat checkbox unticked (`heartbeat: false`), so its plan is the goal write
  alone and no `heartbeat_offer` is stored; a card left to the owner can be ticked.
  Its private context marks that box untouched (`catalog.HEARTBEAT_UNTOUCHED_KEY`):
  applied as it stands, or after an edit of only the goal's text, it stores no
  `heartbeat_offer` either, so the next goal card still offers the Heartbeat. A preview
  that flips the box ends the mark for good, so a box the owner ticks and unticks again
  is stored `declined`. An audit row that cannot be written, a
  busy card, a card the owner edited since it was raised, a list or policy
  that no longer allows it when read again just before the write, a check-in
  mark (`slot._turn_goal_checkin`) other text or the turn's end cleared by then, a turn
  outside text reached (`_turn_channel_narrowed`, `_turn_foreign_steered`), a config
  file that cannot be read, also under the lock, a change that would spoil the owner's Undo of a
  removal (`owner_undo_pending`: a goal text equal to the removed goal's, any
  milestones write while a removed milestone can still be undone, or a milestones
  write that drops one the removed goal served), a write that would drop old
  readings to fit the record's size cap (`record_too_large`: the Bot's own write
  sets `member_goals.NO_PRUNE`, because the card's Undo never brings a dropped
  reading back), a card store without room for the completed card
  (`card_store_full`: room for its after state and Undo plan is kept from before the
  goal changes until that card is saved or refused, `dashboard/card_store_room.py`,
  `test_member_self_apply_room.py`; meanwhile a new proposal that would take the room
  is refused 429 `too_many_cards` before it changes anything, the owner's Undo, Decline
  or Apply of another card is measured but never refused, and a goal whose kept room is
  gone right before the write is not changed; the room is memory only; and
  `change_cards._write_locked` never saves a store past the
  size it reads back), or a refused write puts the card back to `pending`
  (with a second, non-critical row naming why); `capabilities.bot_self_apply`
  off has the same effect. So does a request cut off (a gateway stopping) or an
  unexpected error, but only while the goal write is known not to have started:
  `member_self_apply._WriteGate` is started under the record lock, once the new record
  is made and checked and right before it is saved (`member_goals.BEFORE_WRITE`), where
  the turn's marks are read once more without file IO. A
  request that ends first closes it, so the worker thread can no longer write. Once
  the write started its outcome is unknown, and the card says it may or may not have
  taken effect (`interrupted`). Whether the admission reached disk is
  decided under the store's write lock, after every save already running
  (`CardStore.save_restored`): a card whose admission never did (a full disk) is
  pending in memory at once, as disk still holds it; one whose saved admission,
  written by its own or another card's save, cannot be saved back answers 503
  `card_not_returned` and stays as disk holds it. The propose answer tells the
  Bot the change is made; after a goal, when the Heartbeat is off and the owner
  never answered its offer, the same answer tells the Bot to ask about the
  Heartbeat in plain words in that reply (no extra turn starts; turning it on
  stays the owner's card); no goal-setup or milestones nudge follows;
- **key results**, one shared set with no cap on its length, `{id, text,
  target, current, updated_at, readings[], goal_ids[]}`, labelled
  **Milestones** on the tab (the code, API and tools keep `key_results`).
  `goal_ids` names the goals a milestone serves, none, one or several, set by
  the Bot when it proposes the set (`set_key_results` items carry optional
  `goal_ids`); an id that is not one of the record's goals is refused
  (`unknown_goal`), an item without `goal_ids` keeps the links of the key result
  it matches, and removing a goal strips its id from every milestone. Each row
  shows the text and the numbered circles of its goals, the latest reading in
  the Bot's
  own words, the target and when it was last read; a reading is free text of up
  to `member_goals.KR_READING_MAX_CHARS` (120) characters, a target of up to
  `KR_VALUE_MAX_CHARS` (40). Opening a row (a button with `aria-expanded`) shows
  its earlier readings and its edit and remove actions.
  The Bot proposes the whole set (`set_key_results` -> a
  `crewmate.key_results` card) and records readings directly
  (`key_result_progress`); readings are kept 90 days (at most 200). The user
  edits one by replacing the set (`PUT .../goals/key-results`) and removes one
  with `DELETE .../goals/key-results/{kr_id}`, which keeps it, readings and
  place, as `removed_key_result` for one inline **Undo**
  (`POST .../goals/key-results/{kr_id}/restore`); any later write to the set
  ends that Undo. An Undo that can no longer apply (it was removed while a
  goal existed and none is left, or the same key result back) is refused
  `stale_undo` and cleared on disk in the
  same write, so the next click answers `undo_unavailable`. A key result is
  known by its text and target, so a set
  holding two with the same pair is refused (`duplicate_key_result`, and the
  card's params too). An edit keeps its draft on the key result's id and saves
  every item with its `id`, so a reworded key result keeps its id, reading and
  readings; an `id` outside the stored set is refused (`unknown_key_result`).
  A card's set carries no ids and matches by text and target. The edit saves
  against the set as it read when editing began, as a goal's edit
  saves against the text it started from, so a change made meanwhile is refused
  rather than overwritten. A row never read shows only its title and its
  **Aiming for** line, with no placeholder. Neither list has a count cap: the
  Bot is guided toward a small set instead (the `set_goal` and
  `set_key_results` descriptions, the goal-setup nudge and its own context say
  that a few goals and milestones are easier to track, and to suggest merging
  as the list grows), and the whole record stays inside its 64 KiB byte bound;
- **Credits used**, the first card on the Profile tab's spend page (below):
  the credits the sessions
  bound to the Bot's work items reported, read by the goals GET route only
  (`handlers.member_goals.work_spend` over the `workstreams` fold of the Bot's
  thread slot) and kept across a write (a Goals-tab or Heartbeat save), whose
  answer carries none: every goals writer merges the cached `spend` into its
  answer under the one goals query key the spend page reads.
  Each worker session counts once however many tasks it served. No metered
  charge reads **Not reported**, never zero; a fold that dropped boards, tasks,
  units or spenders reads **At least**; a slot fold that is not warm reads
  **Still counting** and asks one background prime; an unreadable fold hides
  the card. The Bot's own chat turns are not in the number;
- **Usage**, the spend page's card right after **Credits used**: what the Bot used over a
  period, **Today** (since midnight in the configured `timezone`, else the machine's,
  the day the Daily History files rows under), **7 days** (the default, `usage_store.SPEND_WINDOW_DAYS`) or **30 days**,
  a choice held in the section's own state and never stored. Read by
  `GET /api/members/{slug}/usage?member=<name>&days=<1|7|30>`
  (`handlers.member_usage`), behind the goals GET's own gate
  (`member_goals._owner_member`, audited as `members.goals.usage`): the owner or
  an admitted Shared Crew teammate; an app token is refused 404 and any other
  `days` 400 `invalid_days`. It sums the per-turn usage rows
  (`<data home>/usage/tokens`) whose `slot` is the Bot's CURRENT thread slot
  (its typed turns and its heartbeat and check-in wakes, which run there) or a
  worker session named by the `worker_session_key` of an item on that slot's
  `workstreams` fold STATE (`projection.read_slot_state`, never the render,
  whose `spender` aliases exist so no reader sees a session key); both sides are
  compared without the `dashboard_` / `dashboard:` layer prefix
  (`members._slot_part`), since a token row carries the bare slot key and a bind
  may carry the prefixed one. It also sums the rows of the Bot's scheduled jobs:
  every job in the job store whose stored `member_id` is non-empty and equals
  the Bot's roster `member_id`, read off the raw records by
  `cron_service.readers.member_job_ids_from_disk` (read-only, off the event loop,
  a record without a non-empty string `id` skipped). That id is the Bot a
  schedule runs as, fixed when the schedule is made (`bind_cron_memory`, a Bot's
  own `cron_add` and a Schedule-page pick alike; an update that changes it is
  refused), never `owner_member_id`, which names who made the job and would
  count one job under two Bots; a Bot with no roster `member_id` counts no job
  rows. A job J's row is one whose bare `slot` is `cron:J` or starts with
  `cron:J:` (a persistent run, a stateless run `cron:J:<run>`, a persistent
  sequence step `cron:J:<agent>`; every step of a multi-agent job counts under
  the job's Bot), or a reply typed in a tab linked to the job's session, whose
  `transcript` (the tab's linked key) is `cron:J` or starts with `cron:J:`. A
  tab merely NAMED like a job (`cron-J`, `cron_J_…`) is not matched, since a
  person may name their own tab that way, and replies written before rows
  carried `transcript` (2026-11-13) are not counted. A row matching a thread,
  a worker and a job counts once. Not counted: the runs of a removed job (no
  record names its Bot any more, and run history keeps no Bot; a one-time job
  removes itself after a run that succeeds, while a failed one is kept paused,
  so its runs count), and the workers a scheduled run starts, which are filed
  under the job's own slot rather than the Bot's thread fold. Check-ins and
  the heartbeat are already counted once, as hidden turns in the Bot's thread
  that write no `cron:` row. Job ids and names never leave the server. Only
  rows inside the period AND at or after the
  thread binding's `created_ts` count, and only while the binding names this
  Bot and this slot (otherwise the answer has no figures and the card is
  hidden), so a memory-store change (a new slot key, a rewritten binding)
  starts the count again. Each figure is decided on the period sums as a Daily
  History cell is (`usage_series._report_cell`): credits when they are
  positive or no dollar cost was reported, the dollar cost when positive, model
  calls (`turns`) and input and output tokens when positive; a figure not
  shown reads **Not reported**, never 0, and units are never converted or
  estimated. A fold that dropped units, boards or tasks (`omitted`,
  `units_omitted`, a board's `tasks_omitted`) reads **At least**, since a
  worker may be missing, and so does a job store that is present but unusable
  (`_read_job_records`' `loadable` is False), since a job may be missing; a
  missing store is no jobs; a fold that is not warm reads **Still counting** for
  the whole card and asks one background prime. A failed read keeps the
  period control and shows an `ErrorNotice` with the ask-an-agent hand-off in
  place of the figures, so another period can be tried; an answer with no
  figures (an unreadable fold, a binding that does not match) hides the card,
  as does the first read until it answers. While another period is read the
  card reads **Still counting**, never the last period's figures. The credits
  row is labelled **Chat, task and schedule credits**, since unlike **Credits
  used** it counts the Bot's own chat and its scheduled jobs too. Worker session
  keys never leave the server. Not counted: a removed job's runs, the workers
  its scheduled runs start, the Bot's channel threads and sub-agent turns; a
  muted line under the figures says so. The answer's `last_used` is the time
  of the newest row the period counts, chosen in the same row pass by the
  epoch `usage_store._parse_row_ts` parses (a row's `ts` is local time with an
  offset that changes at a DST change, and an older row may be naive, so the
  strings are never compared) and sent as a UTC ISO string, `null` when no row
  counts; no slot, job or session key leaves the server. The card shows it as a
  **Last used** figure row (`fmtDateTime`), and shows no such row with `null`
  or while the answer is `partial` (a dropped worker could be newer, and every
  other figure then reads **At least**). To the owner only, while the Bot's
  own pause stands, a **Paused since** row (`fmtDateTime`) shows the pause
  record's `paused_at`: `useCrewWorkerSummary` returns it as `pausedAt` while
  `rootPaused`, else `''`, from the one worker-list read `MembersPageProfile`
  already makes under the owner and no-collision gate (`pauseOpen`), passed to
  `CrewSpendSections` -> `UsageSection`; the card holds no thread key and makes no
  worker-list read of its own. It is the Schedules tab's read, so while the
  Bot's own pause is released (`root_released`) the head can still read
  **Paused** while the card shows no Paused since. `paused_at` is when the
  current pause record began: a Resume that could not hand back the Bot's own
  turn, or a restart during a Resume, starts it again, and a Pause, Resume,
  Pause starts it at the second press. A turn the pause stops still records
  its usage as it stops (`paused_at` is written before the stops), so Last
  used can fall just after Paused since, and what the card does not count can
  run without moving Last used; the card shows the two times side by side and
  claims neither that something ran after the pause nor that nothing did.
  Paused since appears only inside the figures list (not while the card reads
  **Still counting**, has failed, or is hidden) and follows the worker-list
  poll and push; Last used follows the card's own reads.
  The answer's `models` sums the same counted rows, in the same row pass, per
  model: the key is `model_registry.canonicalize_for_provider(row model, row
  provider)`, as the usage series keys its model buckets, so ids merge only on
  rows recorded with provider `claude_code` (some writers stamp the install's
  default provider, so one model can show under two ids, as on the install-wide
  readers). A blank model is kept as one `""` entry (the card reads **Model not
  reported**; other surfaces say "Unattributed" or `unknown`, and the card keeps
  its own wording), and Auto turns are one `auto` entry. Each entry is exactly
  `{model, credits, cost}`, both decided on that model's sums by
  `usage_series._report_cell`'s rule, as the totals are; every model is listed,
  no top-N and no "other" fold, credit models first by credits descending, then
  dollar-only ones (`credits` null) by cost descending, then by id (credits and
  dollars are never compared), `[]` when no row counts. The card shows them under
  the figures as a **By model** list: the id in monospace, truncated with the
  full id on hover and focus (`TruncatedText`), and its credits with the unit
  (`goals_spend_value`) and its dollar cost, both joined when both are set, so
  neither reads as zero. It is not shown while the answer is `partial` (a
  dropped worker could have used a model it misses), for `[]`, or while the card
  reads **Still counting**, has failed or is hidden.
  The card reads again on each open of the spend page and each period change;
- **where they show**: neither card is on the Goals tab. The Profile tab has
  ONE **Credits used** row (`CrewProfilePanel`'s `spendBody` / `spendValue`,
  test id `crew-profile-spend`), in its own box under the Memory and Workspace
  tiles, reading the Credits used figure (`CrewGoals.spendSummary`: the card's
  own words, empty while the goals read has no `spend`) before its chevron.
  Tapping it pushes the spend page (`pushed === 'spend'`, titled **Credits
  used**) holding `CrewSpendSections`: the Credits used card, then Usage. A
  failed goals read shows an `ErrorNotice` with Retry and the ask-an-agent
  hand-off in the Credits used card's place (no figure kept from an earlier read, and the
  row's figure is empty), while Usage keeps its own read;
- the Goals tab has **two pages**. The first only shows state, in three sections,
  each card opening with its header as the FIRST row, a hairline under it
  (`SectionHeader`: the icon on a tinted tile at the Profile tab's `Tile`
  size, 36px, then the title in sentence case; a count or an action rides at
  the header's right): **Goals**
  (the card itself is not a button: one row per goal, its number on a coloured
  circle then its text, each row a door to that goal's page; "No goal yet."
  while there is none; the list's LAST row is **Create a goal**, a dashed
  `+` circle in accent, always shown, which opens the New goal modal below,
  not an editor), **Milestones** (each row a door to its own page: the
  latest reading large, every earlier update, Edit milestone and Remove
  milestone; the count at the header's right), and
  **Reports** (with none yet, "No reports yet. Turn on Weekly report or Monthly
  review in Schedules.", **Schedules** a link that switches the card to that
  tab; while either of those two is on, only "No report yet").
  The **Heartbeat** and the goal **check-ins** are NOT on this tab: they are
  the Schedules tab's Proactive section (see the Schedules tab above, decided
  2026-12-02), because each wakes the Bot on its own, which is what Schedules
  lists. The
  goal colours are five muted hues (`--goal-1` to `--goal-5`,
  `website/src/styles/liquid-glass.css`), never the ok/warn green and
  yellow, picked by list position and cycling past five; a goal's number always
  goes with its colour. A goal's page edits, saves and removes it and lists the
  milestones that serve it, read-only. Every edit happens on a page pushed over the profile card
  (`ProfilePagePushContext` in `CrewProfilePanel`, the same slide and back
  control as About and Notes); outside the card the page replaces the first
  page with its own back control. A removed milestone or goal returns to the
  first page, where its Undo row is. A failed goal-record read replaces the
  tab with the goals load-failed notice, offering Retry (`GoalsReadRetry`, the
  same button the Schedules row and the spend page use, since the query
  re-reads only on remount or window focus) beside the agent hand-off. Error
  notices offer the existing agent
  hand-off for draft-free Undo, milestone-removal and New-goal-send
  failures, but keep it off while a goal or milestone form holds unsaved text.
  Goal and milestone drafts publish dirty/busy state into Profile's
  existing leave and automatic-placement guards. Close, Back, Cancel, leaving
  Goals, route/browser navigation and member switches ask before dropping a
  dirty draft; an in-flight save or New-goal send refuses those exits. Automatic
  narrow-viewport relocation and a cross-tab panel reveal keep the same Profile
  mounted while either state is at stake. If the goal or milestone a dirty draft
  edits is removed elsewhere, the page stays open, says the item is gone and
  shows the unsaved text read-only; only its Discard button clears it. A
  successful save clears its draft;
  failed saves preserve it. Writes are serialized while one is pending;
- a NEW goal is set by TALKING to the Bot, never typed into the tab (decided
  2026-10-22, docs/decisions): **Create a goal** opens the **New goal** modal
  (the shared `Modal`, 360px wide, no inner card), which says in plain words
  what a goal is and how the Bot uses one -- "A goal is the big thing you want
  {name} to make happen." and three steps, *You say it* / *{name} writes it
  down* / *{name} keeps at it* -- with no word the user has to learn first (no
  "milestone", "card", "check-in" or "research"), then one button, a chat icon
  and **Tell {name} what to aim for**. The button posts one opening message as
  the user's own (`goals_new_goal_message`, "I want to set a goal for you. Ask
  me what matters, then write it down for me to approve.", localized) into the
  Bot's thread through the ordinary send path (`chat-core/transport/sendTurn`),
  so it shows in the transcript as anything they typed would; no hidden nudge.
  The Bot then asks back and proposes the goal on its `crewmate.goal` card as
  it does today, so the goal is still written by the Bot and approved by the
  user, and no route changes. Only a `dispatched` or `queued` receipt closes the
  modal and a floating profile card, so the reply is in view; a docked one
  stays. A refusal keeps the modal open with the failure notice and the button
  for another try; `unknown`, `response-late` and `transport-error` keep it
  open with its own unconfirmed notice (`goals_new_goal_unconfirmed`: open the
  chat and check the conversation before sending again; no composer claim, the
  modal has none), and the button becomes **Open chat**: it sends nothing and
  leaves the way a delivered send does, so pressing it again never sends the
  message the first press may already have posted. No outcome automatically
  resends; Send is disabled with no thread to send to, Open chat never is. The
  editor page stays for an EXISTING goal: its row opens the text, Save
  and Remove goal. Create a goal ALWAYS opens the modal, with no branch on the
  Bot's tools: every Bot's chat holds `set_goal` (a Bot on its
  own file chats on the conductor, which the gateway builds with
  `kirocrew-mate` whatever the template carried; `member_mate_tools`
  `PLATFORM_PROVIDED`). A Bot bound to an agent of the user's own
  (`kirocrew agent update --kiro-agent`, or the agent field) chats on that
  agent (`mate_worker.member_chat_agent`), so its own DM session gains
  `kirocrew-mate` there, never in the file on disk. On KAS the projected spec
  gains the server, its `tools` ref and the `_MATE_AUTO_GRANTS`
  (`acp/kas_member_goal_tools.py`) and the KAS hoist gives it the session's
  identity; on every other backend that mounts the crew panel
  (`ACP_BACKENDS_MEMBER_PANEL`) the session array gains a
  `members.member_mate_session_server` element (`acp/member_goal_mount.py`),
  withheld like the panel when the server or one of its tools is switched
  off, when the spec declares `"tools": []` (then every member mount is
  withheld, and the Bot cannot set goals by chat), and when the spec excludes the server whole
  (`default_crew_servers.withheld_whole`: `excludedTools` naming
  `@kirocrew-mate`, `managedToolPolicy.excludeServers`, a whole-server deny),
  where the Bot's wording names no goal tool either. Kiro Crew's own default agent, the conductor and a Bot's own file are
  left alone, as is a spec that already mounts the server. On KAS and the mirrored hosts the
  default agent mounts it from its own spec on a Bot's thread only; its other sessions there,
  which no goal tool answers, start without it ([mcp](../../architecture/mcp.md)). So a chat that cannot write the goal down is a defect
  in that chat, never a state this tab routes around; the no-tools prompts
  (another harness, or a switched-off server) say the chat cannot save a goal
  and that picking KAS as Agent harness under Settings on the Profile tab gives
  it the tool, and never send the user to this tab to add one. The Bot's no-tools
  prompts name the Schedules tab's Proactive section for the Heartbeat and the check-ins
  (`context_assembly/member._NO_MATE_TOOLS_IDENTITY`, `goal_setup`,
  `mcp_mate`'s `set_check_ins` description). The former **Add something {name} should track** row is
  gone from this tab (same decision): what the Bot tracks is an item in its
  work ledger, which this tab never showed, and the user asks for it in chat;
- three **check-ins**, each its own switch, off by default and disabled without
  a goal, sharing one time of day: **Daily Goal Reminder**, **Weekly
  report** (a weekday) and **Monthly review** (a day of the month, 1-28)
  (`PUT .../goals/schedules`), shown in the Schedules tab's Proactive section
  (above); each row is its label and its toggle, and the
  weekday and day-of-month pickers show under their switch only while it is on
  (disabled with no goal). Each switch keeps exactly one gateway schedule of
  its own (`managed_by` `goal-<cadence>:<slug>`, `dashboard/goal_reminder.py`),
  removed when it turns off or the last goal is removed. A save leaves a cadence
  whose job already matches (enabled, same cron expression, timezone and name)
  untouched, so its id and run history survive another switch's save; only a
  changed cadence is removed and added again. A save and a goal clear hold
  one per-crewmate lock (`handlers.member_goals._schedule_lock`) across the
  record write and the reconciliation, which reads the record again inside it,
  so concurrent saves never remove each other's schedule. When one fires the gateway's
  cron callback first runs the same fire-time governance gate as a message job
  (`_await_cron_fire_time_gate`, audited as `cron_goal_checkin`), so a tightened
  `capabilities.cron` ceiling denies it with no turn started; otherwise it
  runs it as one hidden gateway-authored turn in the Bot's
  thread built from the current record, which lists every goal by number and
  each milestone with the goals it serves: the daily turn takes fresh readings and
  then continues with the Bot's next task; the weekly turn writes a report
  from the readings' movement and the tasks the Bot finished in the week;
  the monthly turn reviews the same, and
  whether the goal and key results still fit and, when they no longer do,
  proposes the replacement in that turn as a `crewmate.goal` or
  `crewmate.key_results` card (nothing changes until the user presses it). Any
  turn in the Bot's own pinned thread may raise its `goal`, `key_results`
  and `check_ins` cards through `member.propose_self`, whether or not the user
  sent it (`handlers.guide.REQ_OWN_GOAL_TURN`; a channel turn is refused).
  So may a `capabilities` card whose draft only names `additions` of servers
  this gateway already runs (`source: "gateway"`, `member_self._gateway_servers_only`):
  the worker-report wake that reads `MISSING CAPABILITY` is not a user turn,
  and that card brings in no outside code and changes nothing until pressed.
  Every other card (a registry install, a skill, a raw operations draft, the
  model, the approval mode), and `propose_change`, stays user-turn only.
- the **goal-setup nudge** (`dashboard/goal_setup.py`): adding a goal or really
  changing one's text (the Goals tab or an applied `crewmate.goal` card; not an
  Undo, not an edit at or above 0.9 similarity) sends the
  Bot one hidden turn once its thread is idle (waiting at most ten
  minutes; a newer save, of that goal or another, replaces a waiting nudge).
  After a person's Stop in the thread it waits for the next turn that starts in
  the thread to end (`mate_thread_wakes.stop_held`), like the thread's other
  wakes, and the ten minutes start again when that turn ends the hold. While
  the Bot is paused it waits the same way until Resume (`wake_held`).
  It names the goal that changed by number and id, lists every goal, and asks
  the Bot to say back that goal in a sentence. A goal set on a `crewmate.goal`
  card already answered the Heartbeat on its checkbox (the record's
  `heartbeat_offer`, written with the goal, so the nudge sees it even before the
  card's Heartbeat step lands), and so does a Heartbeat that is on or was once
  declined there: then it asks nothing else (`goal_setup.kickoff_ask_nothing`), and
  never proposes a second `set_check_ins` card for the Heartbeat. Only a goal saved
  on the Goals tab with the Heartbeat off and unanswered makes it
  ask once in plain words whether to keep track of the goal on its own between
  chats (a wake every so often that keeps the work moving while the user is away,
  the chat quiet, the Dashboard tab showing what it did, each run using credits),
  naming the Heartbeat only after the user answers, since they do not know the word
  yet; on yes it proposes `set_check_ins` with the Heartbeat on
  (`goal_setup.kickoff_heartbeat_tools`, or without the Bot tools a pointer to the
  Schedules tab). `set_check_ins` stays the way to change the Heartbeat later. It then hands the research to ONE
  worker session (`session_create`, a self-contained brief with `session_send`)
  and end the turn so the chat stays free -- nothing waits or polls -- then
  propose milestones with `set_key_results` (each linked with `goal_ids`) when
  the worker's `[Worker report]` turn arrives ("A worker reports back on its
  own", below), keeping the set small and suggesting merges as it grows.
  Without the Bot tools it writes the milestones in the chat and says that
  saving them needs the tools KAS as Agent harness gives (the Goals tab edits
  and removes milestones but cannot add a first one), and the kickoff
  (`goal_setup.kickoff_step4_no_tools`) has it offer the three reminders on the
  user's next message after it reported the research, the milestones or why a
  goal that cannot be measured has none, unless the chat already shows that
  one runs (its context carries no schedule state). The switches are read when
  the kickoff is built, not on that later turn, so the offer asks the user to
  turn on any reminder that is not on yet and never says which are off. The
  reminders' turns save readings and reports with the Bot tools
  (`key_result_progress`, `save_goal_report`), so the offer also says those
  tools come with KAS as Agent harness. When the goal record already
  has a Daily, Weekly or Monthly switch on (a Schedules-tab switch posts nothing
  in the chat), the kickoff uses `goal_setup.kickoff_step4_no_tools_running`
  instead and offers none. A goal removed before the turn would run sends nothing; removing a
  goal on the Goals tab instead replaces that waiting nudge with a
  `[Goal removed]` turn (`schedule_removed_nudge`, same wait): it quotes the
  removed goal, lists what is left (or says no goal is left and every check-in
  was switched off), names milestones that served only that goal, and asks the
  Bot to acknowledge in a sentence, stop that work and propose dropping or
  relinking those milestones with `set_key_results`. An Undo of the removal
  before the turn runs sends nothing. Applying that
  `crewmate.key_results` card (its Apply step sets
  `REQ_CARD_KEY_RESULTS_APPLY`; a Goals-tab edit and an Undo do not) always
  sends a second hidden turn, `[Milestones confirmed]`, the same way, listing
  each milestone with the goals it serves: with none of the three reminders on
  (the Daily Goal Reminder, the Weekly report, the Monthly review; the Heartbeat is
  not counted, since the goal-setup nudge already asked about it) it offers those
  three with `set_check_ins` (`goal_setup.milestones_offer_tools`, or on the Goals
  tab without the Bot tools), and with one already on it says what the Bot works
  on first. It never offers the Heartbeat.
- the **build-your-page line** (`goal_reminder.dashboard_line`): only while the
  Bot's Dashboard tab shows nothing of its own -- no package bound to it
  (`dashboard_agentic.bound_package`) and the suggestions page
  (`dashboard_agentic.tab_shows_suggestions`, the answer `turn_block` and the
  read route give) -- so a template page the person picked, or the page named
  for the Bot, is never replaced on a wake. No goal or milestone is needed: a
  Bot's progress goes on its Dashboard page, not in chat, so its first page is
  built when it has something to report. Then the Daily
  Goal Reminder, the goal-setup nudge (`goal_setup.kickoff_prompt`) and the
  `[Milestones confirmed]` turn (`goal_setup.milestones_prompt`), each built off
  the loop, end with `goal_reminder.DASHBOARD_BUILD_LINE`: write your own HTML page
  (`view.html`) with the dashboard skill, stored by `dashboard_save` and put
  live by `dashboard_apply`, reading `dashboard_types` for paths and row keys
  (`workers`, `work` and `workstreams` for progress, hourly history and project
  spend, `goal` for relevant milestones, `waiting`, `timeline`, and `tools` and
  `usage` for the live session's activity); a verified project snapshot may be
  an agentic field with its source and observation time shown. The look is
  `dashboard_templates.page_look.PAGE_LOOK`, the one text the build line and the
  `dashboard_save` view description both carry verbatim: a page worth returning
  to, the user's style carried forward or a theme of the Bot's own, with
  backgrounds, texture, frames and ambient or data-driven motion (long-running
  effects paused while hidden); recorded values only, progress against a real
  measure; plain words, with internal ids, session keys and file-system paths
  out of view and an agent's free text shown as a short plain sentence; surface
  and text colours paired in light and dark; long content fitting from 320px
  with nothing clipped. And, once `dashboard_apply` has put it
  live, one short chat message telling the user a Dashboard page is ready on the
  Dashboard tab (no preview, no card) -- the one message a gateway wake posts about
  the page. There is no default page: the line stops on the first wake after the
  Bot's own `dashboard_apply` (the package is then on screen), so there is no
  second message. A Bot with no goal gets none of those wakes, so the
  `[DASHBOARD]` block that rides every turn carries the rule for a tab still on
  the suggestions page (`dashboard_agentic.SUGGESTIONS_LINE`): its progress
  belongs on a page of its own, not in chat, and when it has work to report it
  builds that page with the dashboard skill (`dashboard_save`, then
  `dashboard_apply`) instead of posting it -- conditioned on having work to
  report, never an order on every turn. Other pictures in a reply (a
  comparison, a flow, a before/after) are still drawn as widgets. With `agent.crew_panel` off (or unreadable) the block states only
  where the tab stands (`dashboard_agentic.SUGGESTIONS_STATE`), since there is no
  `dashboard_save` to build with. The member protocol's page item says the same
  (progress on the page; the first report is when the page is built) and names
  the three parts `dashboard_save` takes as fields, `view.html` and theme, and
  names `dashboard_snapshot` as the way the Bot looks at a picture of its own
  page; its
  front-desk item says the thread is read once or twice a day, so it gets few
  reports, each one message covering several things, never a stream of small
  updates. The Daily Goal Reminder puts where things stand on the page and
  writes in the thread only when something changed the user should know, once;
  it also carries `goal_reminder.DAILY_PAGE_REVIEW`, a review of the Bot's own
  page in three steps, each its own sentence so a later step (a look at a
  screenshot of the page) slots in before the check: read the page
  (`dashboard_fields` for each field's source and value, `dashboard_types` for
  the folds and paths behind it) against the latest data; check the page as a
  whole still makes sense (it answers what the person would ask today, its
  sections and words match the current work, nothing contradicts the folds);
  update what is stale (a field with `dashboard_write`, the page with
  `dashboard_save` then `dashboard_apply` when a section no longer fits), and
  leave a current page as it is; then make one improvement (clearer, better
  made, nicer looking, by the dashboard skill's design guidance): one small,
  steady improvement a day, not a redesign, every number still from a fold and
  none invented. Weekly and monthly reports do not carry it. Both the page-first
  wording and the review ride only while `agent.crew_panel` mounts the page tools
  (`goal_reminder._page_tools_on`, off when unreadable); without them the daily
  reminder keeps its readings-led chat message, since there is no page to put
  them on. A Bot whose chat mounts the work ledger
  (`member_mate_tools.member_has_ledger_tools`) also gets, before it goes on
  with its next task, the count of its open items
  (`goal_reminder.open_item_count`; the store skips an unreadable item file, and
  the count is left out only when the store raises) and
  `goal_reminder.daily_retro`: a review of how it worked since the last reminder, read from the ledger and
  from its own chat history (`search_chat_history`, `get_chat_session`, which
  reach past its context window; from the ledger alone when that history cannot
  be read or would need an approval nobody is there to give), looking for a stale or unanswered item acted
  on late, a quiet turn that showed text, a ruling that replaced an earlier one
  by mistake, a message to someone else with a wrong line, link or name, and
  something told to the user that was wrong; one `learn_add` lesson per real
  mistake when the chat mounts `learn_add`
  (`member_mate_tools.member_has_learn_tool`), otherwise each lesson listed in
  the reminder's one thread message. The review writes no text of its own: a mistake that reached the user
  goes into the reminder's one thread message. Such a Bot's Heartbeat says its
  silent end over the open ledger items as well as the goals
  (`_HEARTBEAT_QUIET_END_LEDGER`), and its hand-off line starts with a read of
  the whole open board: every stale item and unanswered report (a row whose
  `awaits_person` reads true waits on a person instead) gets its pull request
  (when it has one) and the worker's last lines read, a stale item also the
  Bot's own past turns about it when the history search is there without an
  approval nobody can give, then a ruling or a close in that wake.
- the **`crewmate.memory` card** (`propose_memory_changes`, `change_card_memory.py`):
  how a Bot cleans up its own facts, experiences and lessons on the user's word. It reads
  them first with `memory_list` (`POST /api/member/self/memory/list`,
  `handlers/member_memory_self.py`: one kind per page, each row's id, its text as
  the Memory page shows it, dates, confidence or importance, and `last_used`, when
  recall last returned the row, only where the store recorded it: a V1 experience's
  `last_accessed_at`, or on V2 any kind with a `memory_usage` entry, which also gives
  `uses`). A page that would render past the 100,000-character tool cut keeps the rows
  that fit and answers `has_more` true with `next_offset` at the first row left out
  (`mcp_page_fit.fit_page_reply`; a session on KAS has a lower cut, `mcp_reply_limit`). The card carries up to 20 changes, each `delete` or `edit`
  of one memory by id with a one-line reason, and is raised only from a turn the
  user sent. The gateway fills `member` and `store` from the Bot's own thread: the
  store its configuration binds (`member_memory_records.own_store`), never the
  Global store, and refused when the thread runs on another. Each row has a
  checkbox; unticking it re-previews with that row in `skip`, the card's only
  editable field, and the last ticked row stays ticked. Apply runs the Memory
  page's own `POST /api/memory/bulk/preview` then `POST /api/memory/bulk/apply`
  per group (each edit alone first, then all deletes in one last group, so an edit
  refused at apply time stops the plan before any delete), pinned at the revision
  the card showed, so a memory changed since is refused (`stale_memory_preview`)
  and the rest of the plan stops. The snapshot reader
  (`member_memory_records.memory_state`) also runs the memory editor's own check
  (`memory_edit._after`) on every ticked edit, at build, at each re-preview and
  again before the first apply step, and refuses the card with
  `memory_not_editable` when the editor would refuse one (a value the Memory page
  hides, a protected field, blocked text); unticking that row lets the rest build.
  Both routes are hooked but write no Global memory line.
  No Undo: the Memory page keeps an edited record's versions. A lesson (kind
  `directive`) is named by its memory key (`lesson.<hash>`), the id the Memory
  page's routes select it by, so it needs no stored id of its own. `memory_list`
  gives its rule as `text` and its `negative`, `repo_scope` and `applies` when set;
  its card row shows the rule with its NOT clause and scope, which tell two lessons
  with one rule apart. An edit sends the Memory page's own lesson replacement (the
  stored value with only `rule` changed, `change_card_memory.edit_operation`), so its
  category, NOT clause, scope and tier stay, and the row shows the same NOT clause
  and scope after the new rule. A lesson stored as one `<rule> — NOT: <clause>`
  string is split by the lesson codec (`_lesson_fields_for_row`), and its edit
  rewrites it as a mapping under the same key, the upgrade `write_lesson` makes.
  `learn_remove` (substring) and `learn_update` (tier) are unchanged.
- the **`memory.send` card** (`propose_change`, `change_card_memory_send.py`): how a
  chat proposes a set of its memories for another bot ("send what you learned about X
  to Writer"). The agent passes `to` (the bot) and `items` (up to 100, each a fact or
  lesson by its key or an experience by its id, with an optional one-line reason).
  A bot's chat finds them with `memory_list`; an ordinary chat with `memory_recall`
  (facts carry `key`, experiences `id`) and `learn_list` (each lesson ends with
  `(id lesson.<hash>)`). A chat learns of the kind without `list_change_kinds`:
  the bot's identity text (`conductor.mate_tools_identity`) and the `memory_list`,
  `propose_memory_changes` and `memory_recall` descriptions each name it
  (`test/test_memory_send_discoverable.py`). The gateway adds `source`, `sender` and `nonce`
  (`dashboard/memory_send_caller.py`) and refuses a caller that names one: a bot's own
  chat sends from that bot's store while its configuration binds it, an ordinary
  chat on Global memory sends from Global, and a worker, an incognito or temporary
  chat, or a chat on another store is refused. `cards.propose` already admits only a
  turn the person sent. `to` is resolved to the bot's key before the card is built
  (`memory_send_caller.resolve_bot`): an exact key, else the one bot whose key or
  shown name matches without case or extra spaces ("headless crew" is Headless
  Crew); no match is refused `unknown_bot` and two `ambiguous_bot`, each naming the
  bots by shown name and key so the agent can propose again. The target is the store `to`'s configuration binds
  (`member_memory_records.own_store`), so Global is never a target, and the source
  never is. Every row is shown ticked, grouped by kind, its text clipped to 240
  characters as the Memory page shows it (redacted); `skip` is the only editable
  field. A card of more than five rows shows them five at a time
  (`MemoryChangesBody`, shared with the `crewmate.memory` card), with the range
  ("6–10 of 37") and Previous / Next above them, under the card's intro line, so
  they stay put while pages of different heights change below
  (`memoryEditing.page_range`,
  `previous`, `next`, the Memory page's own pager words; 44 px buttons, disabled at
  the ends, focus kept on the pager by `usePagerFocus`, the range announced; when
  the chat's pin to its bottom moves the card during a page change, the card puts
  its pager back where it was on screen, and pages are not padded to one height): a
  card holds up to 100 rows, and a list with its own scroller inside the chat's
  stuck under a finger on a phone. Ticks are the card's `skip`, so they hold across
  pages and the title counts them; Send stays in the footer on every page.
  Once applied, the card's Details shows the copy job's counts and stop reason above
  the rows (paged the same way; ticked ones sent, unticked ones not, read-only), read live from the job
  its undo step names, afresh each time Details opens and again every 2 s while it
  copies (`cards/MemorySendOutcome.tsx`); a failed read (also over counts a cache
  still holds), failed rows and a stop reason show through `ErrorNotice`, with no
  hand-off beside the chat's draft, and a `source_` reason names the sender's memory
  (the card's bot, or Global memory) as the Memory page's copy row does. An undone
  card's Details shows its rows only: the job's counts then describe the Undo; the job keeps counts, not each row's outcome, so
  Details says how many failed, not which. A finished card whose Details would be
  empty (no change rows, no memory rows, no result details) has no Details control. The snapshot (`memory_send_records.memory_send_state`) holds each row's
  revision and the target's copy epoch, so a row edited or a store restored since the
  card was shown refuses Send (`changed_since_preview`). Send is one step,
  `POST /api/memory/copy-jobs/start` with the ticked rows as hand picks and an
  `action_id` from the card's nonce and ticks; only the host owner may press it (a
  Shared Crew teammate passes the owner gate, not this one). The hook marks the
  admitted step (`memory_copy_jobs.REQ_CARD_MEMORY_SEND`), and Start writes
  `(card, to, sender)` to `memory_copy_job_notes` in the job's own transaction. Each
  pick Send starts carries the revision the card showed (`[kind, id, revision]` in the
  job's list), and the copy reads it in the same source snapshot as the row it copies
  (`memory_member.read_copy_source`): a record edited after Send is not copied and
  counts as failed (`source_changed`), so the receiver gets only what the person
  reviewed. When
  the job ends (`done` or `ended`), the scheduler takes that note once and
  `dashboard/memory_send_notice.py` appends one `card` row (surface `received`,
  `chat_cards.memory_received_row`: the sender's shown name and how many rows this send
  added, never rows already there or kept as the bot's own) to the
  receiving bot's own chat, drawn there as one quiet centred line
  (`website/src/cards/MemoryReceivedRow.tsx`), the same `QuietLine` the pinned-memory
  row draws, with nothing to
  press or close; each finished copy writes its own row, and the row stays in the
  transcript, so a reload draws it again in place, loading that chat from its transcript first when no slot
  holds it (after a restart, an idle sweep or a ✕), as a goal check-in does
  (`goal_reminder._load_thread`), and the scheduler writes what happened to the
  card's `result.receiver_notice` (data only, read by `get_change_status`): the
  job's phase and counts plus `posted` with the chat key, or the reason no row was
  written (`nothing_added`: every row was already there, or the bot kept its own
  value for it or had deleted it, so no line and no block; `no_bound_chat`: the bot's chat was never opened; `chat_not_loaded` with
  the loader's reason; `no_chat_slot`; `chat_replaced`; `append_failed`; `error`).
  No such entry on an applied card means the copy never reached that step, and queues a `[MEMORY RECEIVED]` block for its next turn
  (`context_blocks.render_memory_received`): the sender's display name and counts,
  no memory text, no wake. The copies themselves are recalled as every memory is.
  The card settles when a job STARTS (`applied` when Start answers, `undone` when the
  undo route accepts) and is settled again from the job's END by one function,
  `memory_send_notice.settle_card_from_job_end` (`send_end` reads the end,
  `CardStore.settle_send_end` moves the card), for copy and undo alike. A copy that
  ends with failed rows or stops early settles it `partial`; an undo that stops before
  it reached every copy (`undo_ended`, or `undone` with unchecked copies) settles it
  `partial` too; a clean undo end settles it `undone`, also for an Undo started on the
  Memory page. A short end clears `result.summary` so the dashboard words the header,
  stores the end as data in `result.copy_outcome` (`failed`, `reason`, or `undo_left`,
  `reason`) for the proposing agent's results block, and re-arms the card's Undo on
  the job's current run and the store's copy epoch (a restore gives the store a new
  epoch), or withdraws it for `bot_deleted`. An undo end moves the card only when the
  job's run is newer than the run its Undo names, so a stale read of an earlier end
  never undoes a later press. No end moves the card while its own press is in flight
  (the Send or Undo request has not made its accepted write yet): that press then
  reads the job's end itself right after its accepted write and before it publishes
  the card (`memory_send_notice.settle_own_end`), so an end that lands first is
  neither lost nor overwritten. An Undo press also binds the card's Undo to the run
  it started minus one (`CardStore.fence_undo_run`), so an earlier run's end read
  late (a Memory-page Undo, a run from before a restore) is refused and that run's
  own end passes. The proposing agent hears a card again when its `copy_outcome`
  changes, not only its status. The change is published like a route's (`card_update`,
  the conversation row, a second `card/finished` entry, the newest being the outcome),
  and only after a strict save: when the card store cannot be written the card is put
  back to what disk holds, nobody is told, and the next discovery pass settles the
  same end again.
  The scheduler settles the card when it ends a job itself, by its last step or by a
  stop after its tries; a store that will not open is ended in its file. A hold, a
  restore, a bot delete or a Memory-page Undo ends a job without that end, so each
  discovery pass settles every card-started finished job from the store files
  (`memory_copy_job.ended_sends`); a card already settled is left as it is. Details
  says only what the card can stand behind: its own failed-rows and stop sentences
  (a copy's stop starts "Copying stopped:"), without the Memory page's "Copy again"
  tail, then "Ask <bot> to send the remaining N again." (N = the ticked rows the copy
  did not bring over: not copied, already there, kept own or deleted at the source;
  a second send adds only the missing rows), except for `bot_deleted` and
  `provider_active`, and not when N is 0. An undo that stopped is one sentence: how
  many copies it did not reach, with its reason as a clause; a deleted receiver
  stays its own line. A card whose undo stopped is headed "Undo incomplete: …", a
  copy that ended short "Partly done: …".
  While a copy or an undo runs, the header shows the settled word a few seconds
  early and Details shows the live counts (an undone card shows no Details).
  shortcut: a "Copy again" control replaces the ask-again sentence in a follow-up.
  Undo is the copy job's own (`POST /api/memory/copy-jobs/undo` with the job id, run
  and epoch the Send returned), so a copy the receiver edited since is kept. Undo reads
  nothing of the source or the sender, so it works after the sender is rebound or
  deleted; an Undo the job answers `stale` (it did not start) is a failed step, so the
  card keeps its Undo. The block stays true until it is heard: delivery
  (`memory_send_notice.take_live`) counts the job's copies again, the check an undo
  makes (`memory_copy_job.live_copies`: still there, as the job wrote them), names
  only those, and drops a set with none left or whose store cannot be read. An Undo
  that starts takes the job's block back at once (`forget_job`), and an Undo that
  leaves none of the copies marks the line `undone`, which draws nothing
  (`hide_line_after_undo`). shortcut: a bot that already heard of the copies is not
  told they left. The card's Undo follows the job as it is now (its current run
  and epoch, `REQ_CARD_MEMORY_SEND_UNDO`), and a job already undone from the Memory
  page settles it as undone. The receiver is found by its persisted identity (`member_slug`),
  and at most 12 unheard sets wait per chat (256 chats per gateway); a set dropped
  past either bound is counted, and the chat's next block says how many more sets
  came. Limits:
  a card over the 64 KiB record cap is refused (`card_too_large`) and the agent splits
  the set; a gateway restart between the copy's end and the bot's next turn drops the
  block (the row stays); a copy ended by the scheduler's tries tells no one; a
  bot whose chat was never opened gets neither the row nor the block (it has no
  chat binding yet); in a Shared Crew a
  teammate can see the card but only the host owner can press Send; an edit to an
  unticked row also refuses Send until the card is shown again. A copied lesson
  stays a lesson in the receiving bot's memory, which is the point of sending
  pitfalls; its row shows the rule with its NOT clause and scope. The target must
  be a bot on its own V2 store, checked from configuration before any store opens.
- the **`crewmate.dashboard_page` card** (`offer_dashboard_page`): the one way a
  Bot on a TEMPLATE page -- one the person adopted, or the page named for it
  -- comes to replace it. `goal_reminder.dashboard_line` gives such a Bot, in
  place of the build line and only once the goal record holds a goal and
  confirmed milestones (`goal_reminder.knows_its_page`), since the card offers a
  page built around the goal, `page_offer.OFFER_LINE` naming the template, until it has been
  asked once. The Bot calls `offer_dashboard_page` in that same wake, so the
  offer adds no turn of its own; the card (`change_card_dashboard_page.TITLE`,
  "Want me to build a Dashboard page around your goal?", with a row naming the
  template it replaces) writes nothing. Its one apply step is
  `POST /api/members/{slug}/dashboard/page-offer` (`handlers/member_page_offer.py`),
  owner-only and refused unless the card hook set `REQ_CARD_PAGE_OFFER_APPLY`; it
  records the yes and wakes the Bot once (`page_offer.write_prompt`, through
  `goal_setup._schedule`) to write its page, `dashboard_save` it and
  `dashboard_apply` it with no second card, then post the same one ready
  message. One `dashboard_rollback` brings the template back. A no, or the card expiring, writes nothing. Asked-once is
  `crew-panels/<slug>.page-offer.json` (`page_offer.record_path`, beyond the
  Bot's own shell), written when the card is raised, so a yes, a no and an
  expiry all count. The one exception is a yes whose wake never started: the yes
  marks the record `pending` with the gateway process's boot id (`boot_id.current_boot_id`)
  (`record_yes`, called off the event loop by the route) and the wake clears it when it starts (`record_started`, through
  `goal_setup._schedule`'s `on_started`), so a mark naming an earlier process -- a
  gateway that exited while the wake waited for an idle thread -- is read as not
  asked (`was_asked`) and the next wake offers the page again. Otherwise the line
  stops and the card's preview refuses a second offer
  (`already_asked`), and also refuses a Bot with nothing on its tab or a
  page of its own (`not_on_a_template`) or with no goal and milestones yet
  (`not_ready`). The kind is `catalog.SELF_ONLY_KINDS`: `list_change_kinds` leaves it
  out and `propose_change` refuses it (`self_only`); it offers no Undo
  (`offers_no_undo`). The card and the prompt lines make an offer of what the page
  is for, never of what writing it takes. A person can still ask for a page in
  chat at any time, and the Bot writes it with no card.
- the **`crewmate.check_ins` card** (`set_check_ins`): turns the Daily Goal
  Reminder, Weekly report, Monthly review and Heartbeat on or off and sets
  `weekday`, `month_day`, `time` and the heartbeat's `interval` (its rows read
  "Heartbeat (each run uses credits)", whose value when it turns on always
  names how often and the daily bound, the default too ("On, every 1 hr (up to
  24 runs a day)"), and "Every 1 hr (up to 24 runs a day)" for a changed
  interval (`member_goals.wakes_per_day`: 144, 48, 24, 12 or 6 over the whole day, and
  the wakes inside the Heartbeat's active hours when it has them, read off the
  snapshot's `heartbeat_hours` (`change_card_catalog_kinds.HEARTBEAT_HOURS_KEY`) or
  the goal card's `heartbeat.hours` -- the window is the Schedules tab's, never a
  card field, so it is in neither `schedules` (the fields an Undo puts back) nor
  what the conflict checks compare: `comparable_state` drops it for a check-ins
  card, as it drops the whole `heartbeat` key for a goal card, so a window moved
  between preview, apply and Undo refuses neither, and a card stored before the
  window existed still undoes); the tool's description names each
  wake's credit cost too). One formatter writes the interval everywhere:
  `member_goals.interval_label` ("30 min", "1 hr", "2 hr", "4 hr") on the
  card, in the wake prompt and, through `interval_choices` /
  `interval_minutes_text` built from `HEARTBEAT_INTERVALS`, in the
  `set_check_ins` and card-kind text, which tells the Bot to write it to
  the user that way and, since the card has no timing control, to point at the
  Schedules tab's Proactive section (where each check-in is switched off on its
  own and its time changed, and the Heartbeat row has its switch and interval)
  rather than at the card; the Goals tab's `fmtInterval` gives the same English
  words through `Intl` short units,
  writing through the schedules route, which is a
  card-hooked route (`change_card_catalog.HOOKED_ROUTES`) like the goal and
  key-results routes, so the card finishes and offers Undo; Undo puts each
  field it changed back and leaves the other check-in fields as they are.
  Apply carries the preview's values for the fields it writes as `expected`;
  Undo carries the values its Apply wrote, never a post-admission read. Both
  compare those values inside `member_goals.set_schedules`' locked mutation
  and refuse `changed_meanwhile` if another write won. Expectations must be
  valid schedule fields covering every field being written. Same-value saves
  are allowed, and a supplied no-op field is neither written nor undone.
  Ordinary owner requests without `expected` keep their partial-update behavior.
  If schedule synchronization fails, switching the requested cadences back off
  also compares against the complete schedule values that write returned, so
  rollback cannot erase a later schedule edit.
  A switch turned on with no goal is refused (`no_goal`). Weekly and monthly reports are saved with
  `save_goal_report` as artifacts under `Crewmates/<name>/Reports`, the
  user gets one notification linking it, and the thread carries one short line.
  A report is `markdown` or `html` (one whole self-contained page), one of the
  two: both or neither is refused (`report_format_ambiguous`, `empty_report`),
  Markdown is capped at `REPORT_MAX_CHARS` and a page at the Bot Dashboard
  page's own ceiling (`REPORT_HTML_MAX_BYTES` = `dashboard_frame.MAX_PAGE_BYTES`,
  in bytes, `report_too_large`), and either is scrubbed like every goal string.
  The tool schema advertises the page cap as
  `min(REPORT_HTML_MAX_BYTES, mcp_shared_listing.ADVERTISED_MAX_LENGTH_CAP)`
  (1,000,000): the OpenAI Responses API refuses a tool list whose `maxLength`
  exceeds that. A caller that honours the hint stops at 1,000,000 characters;
  the server's own byte check stays the cap for a page sent past the hint.
  A page takes the plain goal-string scrub on save and the ordinary artifact
  redaction on read, exactly as any other artifact: it draws its charts as inline
  SVG and embeds no raster image (no `<img>`, no `data:image`), so the scrub costs
  it nothing.
  Both formats get the same folder, tags, notification and goal-record entry, and
  the artifact carries `goal_report: true` (set only by `goal_reminder.save_report`),
  so the viewer opens it in the Bot Dashboard page's sandbox (see
  [artifacts](artifacts.md)). The weekly and monthly prompts share one
  `goal_reminder.REPORT_LOOK` piece, which `save_goal_report`'s description
  points at: a printable document on A4 sheets with a header band, numbered
  sections and a footer, conclusion first, each section shaped by its content,
  static with charts in inline SVG, type from the CSS generic families only (no
  named typeface; `--font-sans` / `--font-serif` / `--font-mono` on the page's
  own `:root`), two families at most with mono only for code, ids and aligned
  figures, plain words that agree with the readings, and the user's stated style
  over the Bot's own. Written as principles; prompt-only, with no save-time
  look check on reports.
  A check-in that finds no slot for the thread loads it first
  (`goal_reminder._load_thread`: `rehydrate_slot_from_history_async` with
  `adopt_closed`, the reopen the member-thread endpoint uses), so a thread a
  restart left unloaded still gets its wake. The owner's rule is that a Bot's
  heartbeat always wakes the Bot: the check-in is something the owner turned
  on, and its switch, not the tab, stops it. So a Bot's DM thread closed with
  ✕ or by the idle sweep is reloaded and woken like an unloaded one; that
  reopening applies to the Bot's own DM key only, and every other kind of
  thread keeps the restore's close-stays-closed rule. Only a thread that cannot
  be built (no transcript, or a binding that resolves to no Bot) skips,
  logging `skipped: the mate's thread could not be loaded`. A check-in
  that fires with a turn running in the thread (or a send's admission
  reservation) does nothing that time, unless a Resume of the Bot runs (see "Pause");
  every check-in checks again right before its turn, so a
  turn that started during its reads never carries the review mark. With no turn
  running, a queued message that will send on its own (a drain held for child
  work or memory preparation) makes the check-in skip with
  `skipped: the Bot's queued messages wait to run`. A card restored after a
  restart or an idle close that nobody chose (`is_held_queue_entry`) waits for
  a person and does not count, as on the sidebar and in the session status
  (`slot_queue_repository.holds_sendable_entry`): the check-in starts its turn
  and the card stays. Every check-in's
  outcome line (`started` or the skip) is the run's result in the job's history
  (`cron_fire`, `job.set_run_result`), silent job or not. At boot, a Bot
  thread whose intact binding names a Bot id the config read did not
  resolve is not dropped: the restore keeps its key in the reopen seed
  (`chat_persistence._DEFER_MEMBER_RESTORE`,
  `members.dm_binding_depends_on_config`) and `dashboard.member_slot_retry`
  tries it once more `MEMBER_RESTORE_RETRY_DELAY_S` after the restore. The key
  leaves the seed when the retry builds it, when another path built or closed
  it first (a check-in's load ends the deferral at once,
  `member_slot_retry.end_deferral`), and when a single canonical id-binding
  resolution finds no Bot with that id in a trustworthy agents roster. A
  unique match is built whatever the health markers say (they stay sticky until
  restart, so a boot read that failed mid-write would otherwise block the retry);
  two or more matches keep the seed, and with no match an unreadable base or
  overlay, or an agents/whole-config degradation marker (a non-object `agents`
  value or roster entry sets the agents one), keeps the seed instead
  of treating defaults as a deletion. Confirmed absence is pruned by the
  next flush. A binding the retry cannot read (or no longer finds intact), a
  read error or a transcript that does not build keeps the seed for the next
  boot's restore to decide. The retry works only on the keys the restore deferred
  (`state.deferred_member_slot_keys`); a seed kept for another reason (an
  unreadable read, a remote-only transcript) is left alone. Until a deferred key
  leaves the seed, the slot list holds it (`slotsHeldKeys`, from
  `state.restore_deferred_slot_keys`), so a complete list does not drain its unread
  mark before the thread is back. A thread built after the boot restore, by that retry or by a
  check-in's load, gets the boot's parked-send pass
  (`member_slot_retry.resume_parked_sends`, which runs
  `drain_restored_parked_sends`), so an accepted parked send runs before the wake.
  The check-in jobs are not listed on the Schedule page or in the Bot's
  Schedules tab (`GET /api/crons` drops them through
  `goal_reminder.is_reminder_job`); the switches are their only control. A
  switch whose job was paused outside the tab (`kirocrew cron pause`) reads off
  on the tab and on a check-ins card (`goal_reminder.running_cadences`), a save
  of another switch leaves that job paused, and turning the switch on resumes
  it; a save's `expected` is compared with the switches as shown (a goal card's
  Undo compares with what its Apply wrote), and the Undo of a check-ins card
  that resumed a paused check-in pauses that same job again (`hold`), and is
  refused when that job is gone;
- the **Heartbeat**, a fourth cadence of the same record (`member_goals.CADENCE_HEARTBEAT`; related:
  the RFC "Mate heartbeat", rfc-crewmate-heartbeat.md under
  docs/request-for-change; its switch is the first row of the Schedules tab's
  Proactive section, above the check-ins), off by default and
  disabled without a goal like the other three. A record written before it reads
  with `heartbeat` off and `interval` 60, and with no `heartbeat_offer` (the
  answer to a goal card's Heartbeat checkbox, `accepted` or `declined`; any
  other stored value reads as none). Its `interval` is one of
  `member_goals.HEARTBEAT_INTERVALS` (10, 30, 60, 120, 240 minutes; anything
  else is refused `invalid_interval`, and a stored value outside the list reads
  as 60), and its one schedule (`goal-heartbeat:<slug>`, removed with the
  Bot like the others) runs on the
  clock's marks (`goal_reminder.cron_expr_for`: `*/10 * * * *`, `*/30 * * * *`,
  `0 * * * *`, `0 */2 * * *`, `0 */4 * * *`), never at the shared time of day. Its active
  hours (`member_goals_hours.active_hours`), `active_from` (a whole hour, 0-23)
  up to but not including `active_to` (1-24), in the zone the schedule runs in
  (the record's timezone when it names one, else the gateway's default zone:
  the host's unless one is configured), narrow that expression's hour field:
  08:00 to 20:00 gives `*/30 8-19 * * *`,
  `0 8-19 * * *`, `0 8-19/2 * * *` or `0 8-19/4 * * *`, so outside them no
  wake is scheduled. The 2- and 4-hour steps count from the start (09:00 to
  20:00 every 2 hr runs at the odd hours). A one-hour window is still a range
  (`0 8-8/4 * * *`): a bare hour would get the cron store's daily jitter. The
  whole day, 0 to 24 and the default, keeps the expressions above byte for
  byte, so a Heartbeat without active hours keeps its schedule and run
  history. A value that is not a whole hour in range, or a start not before
  the end once the change is applied, is refused `invalid_active_hours`
  (`member_goals_hours.hours_error`), and a
  stored pair that is not a window reads as the whole day. The window does not
  cross midnight, has no weekdays, and `set_check_ins` does not carry it: it is
  set on the Schedules tab (decided 2026-11-13, docs/decisions). A host that
  sleeps through a tick does not replay it: only a tick at most ten minutes
  late runs late, once (`cron_service.schedule._skipped_cron_minute`).
  The floor and the default are a cost choice: each wake is a full model turn
  over the Bot's whole context, and a provider's prompt cache lives
  minutes, so no interval on the list finds the previous wake's cache warm and
  credits scale with the number of wakes alone; 30 minutes caps it at 48 a day,
  the hourly default at 24. A wake that finds the gateway stopping after its
  reads (`kiro_crew.shutdown_event` set, read by `goal_reminder.gateway_stopping`;
  the cron timer itself stops firing once the event is set) starts no turn and
  logs `skipped: the gateway is stopping`. A wake whose thread a monitor loop
  drives (`goal_reminder._monitor_loop_drives`, the work ledger's own
  `ledger_wake.worker_loop_will_fire` over `autonudge.get_instance()`: the
  bare, `dashboard_` and channel keys, an active bounded loop with budget left
  and not in its person-wait hold; any failure reads as no loop) starts no turn
  either and logs `skipped: a monitor loop is running`, since between two loop
  cycles the thread is idle. A loop in its person-wait hold (`waiting_on_person`,
  set by `_holds_for_person_wait` while every open work-ledger item waits on a
  person with a current ask record and nothing moved since the loop's last
  turn) does not count: a held tick fires no turn and the hold has no bound, so
  the wake runs as it would with no loop until the patrol's next tick finds the
  hold released (a report, a `decide` or a `close`). The loops are judged one by
  one, so a held patrol under one key spelling does not hide a loop that will
  fire under another. `ledger_wake.worker_looping` still counts the held loop,
  because the work ledger's stale check, the crew row and session activity read
  that answer. The stale-fields wake (`dashboard/stale_wake.py`) reads the same
  `_monitor_loop_drives`, so it skips and runs by the same rule. Both ask it with
  nothing awaited before the turn starts. While a
  `crewmate.key_results` card the Bot proposed is pending or applying in the
  thread (`goal_reminder.milestones_card_waiting`;
  an unreadable card store counts as no card), the prompt drops new milestones
  from its next steps and says the card already waits on the user, so a wake
  does not propose a second card.
  Changing the interval or the active hours replaces that schedule. On the Schedules tab the switch
  carries the line that each run uses credits with that interval's daily bound,
  and the interval picker shows under it while it is on, each option naming its
  own bound ("Every 1 hr · up to 24 runs a day"). Only the owner's schedules route and an applied
  `crewmate.check_ins` card write the switch, so the Bot proposes it with
  `set_check_ins` and cannot turn it on itself. A wake goes through the same
  `goal_reminder.fire` path, loads an unloaded thread the same way, and takes
  the same skips (thread cannot be loaded, a turn running or a message
  queued to send, switch off, no goal), checking the thread again after the
  off-loop tools check, and dispatches one hidden turn
  (`mate_welcome.dispatch_hidden_turn`, `human_seen=False`,
  `mirror_reply_only=True`: a thread or channel linked to the chat gets only the
  wake's final reply, so a quiet wake posts nothing there)
  built by `goal_reminder.heartbeat_prompt` from the current record; its cadence
  sentence names the active hours when there are any
  (`goal_reminder.active_hours_line`: "a wake every 1 hr between 08:00 and 20:00"),
  because the gap across the quiet hours is what the Bot plans a hand-off
  against. For a Bot with the ledger tools, the out-of-date fields line is
  followed by the `[needs you]` list with titles (`goal_reminder.needs_you_for`,
  `ledger_attention.block_for` on `session_ledger.ledger_key(slot_key)`): its
  open items that are stale or carry an unanswered report, oldest first, eight
  rows at most. A thread a loop drives skips the heartbeat and gets the
  structural list on that loop's turn instead (monitor-architecture). Right
  under the progress block, the prompt asks for `nothing_to_do` at once, with
  no text before it, when nothing can move forward. The rest of the prompt
  is written as principles: look at the goals, milestones and open work-ledger
  items; move forward what it can, one thing or several (met milestones or
  work waiting on the user still leave a step that needs no one -- the next
  improvement, new milestones, a draft the user can review -- while a step
  that cannot be undone or reaches outside waits, recorded on the Dashboard
  tab); hand long work to a
  worker session (`session_create`, `session_send`, then
  `session_read_message` on later wakes) rather than a sub-agent when the thread
  holds the `session_*` tools (the live session's `member_dispatch_mounted`,
  read by `mate_thread_wakes.dispatch_mounted`, when it reported one; otherwise
  `goal_reminder.member_has_session_tools`: the
  answer the context builder gives a member turn without session evidence when
  it decides on the operating-mode block, `context._member_dispatch_held(None,
  cfg)` -- the configured member backend mounts session control per session --
  narrowed by a user-level switch-off of `kirocrew-dashboard`, read through the
  `agent_sdk.agent_specs.session_mcp_server_is_disabled` seam, never
  `kiro_crew.acp`; any failure answers False), and otherwise do it in small steps across wakes, noting in the
  work ledger where it stopped; either way the next heartbeat is the patrol, so
  the wake arms no monitor loop or wait (`monitor_start` refuses on a turn no
  person opened); record quiet work in the work ledger, with
  `dashboard_write` and with `key_result_progress`; write in the chat only when
  blocked, when something the user asked for is done, or for a surprise or a
  risk, and otherwise end with `nothing_to_do`; ask one thing once, with an
  `[OPTIONS:]` line rather than an `ask_question` card, and take no answer as
  "not now" (a reversible step goes ahead on the safe default and is noted on
  the Dashboard tab; an irreversible one is left and recorded there as waiting).
  Before any thread check, right after the pause check, a Heartbeat wake starts
  the Bot page's own refresh jobs (`dashboard/page_refresh.run_page_refresh`):
  each enabled script cron whose installer key is
  `dashboard-refresh:<slug>:<type>` (matched by that key alone) that its fire-time
  check would run (`page_refresh.run_refusal`), through
  `CronService.trigger_run` (a job with a run in flight is left to it). Their
  `ctx.crew_log_append` records reach the page through the `custom` fold with no
  model turn, so the page is current even on a wake that skips as busy or ends
  quietly. A script cron of the Bot's without that key keeps its own schedule;
  an unreadable cron list starts nothing and never fails the wake.
  The quiet end is admitted on that turn because a hidden turn is opened by the
  gateway (`_turn_actor="gateway"`, no user, channel or self-wake origin), and
  `session_directive_apply._nothing_to_do` refuses it only on a turn a person or
  a channel opened. A hidden turn's text is not folded or held: text the model
  writes before a tool call is an ordinary reply row, shown in the chat like on
  any other turn, so the prompt carries the silent end (session.md, "Who may
  end quietly"). A hidden turn's prompt goes out as injected context
  (`_text_injected`), so a picture it names reaches the model as its path, never
  as an attached image. The hidden turns are exactly
  `dispatch_hidden_turn`'s callers: the first welcome
  (`mate_welcome._dispatch_greeting`), goal setup's kickoff and
  `[Milestones confirmed]` turns (`goal_setup`), and the four check-ins
  (`goal_reminder.fire`: Daily Goal Reminder, Weekly report, Monthly review,
  Heartbeat);
- the latest **reports**, each linking its artifact.

What the Bot is doing now is its work ledger, not the goal record: the tab
holds no short-term list and no link to the ledger. The weekly and monthly
prompts read finished tasks through `goal_reminder.finished_tasks`, which lists
the thread's own ledger through the Crew board's reader
(`work_ledger_board.closed_items` on `session_ledger.ledger_key(slot_key)`; the
goal reminder does not import the store itself), keeps the
items closed (`is_terminal`) inside the window by `closed_at`, each
`{title, state, summary}` scrubbed; the prompt lists the newest 30 and, when
there were more, how many the Bot closed in the period; a thread with no
ledger lists none, and the
prompt then asks the Bot to summarise from its own work log and say so in
the report. A record written while short-term goals existed still carries
`short_term` and `last_crewmate_change`: `_normalize` reads past them and the
next write drops them.

The record lives at `member-records/member-goals/<slug>.json` and has the same
protection as the rules file beside it (`member-records/member-rules/`): the
OS sandbox masks the whole `member-records/` directory in every mode, and the
sensitive-path floor refuses the Bot's file tools there (security.md, "Crewmate
records"). The DM binding (`member-records/member-bindings/`) is held the same
way. An older build kept all three under `trust/`; `member_records` moves them
once, before a spawn and before any record path is used, and nothing under
`trust/` is read after that. The gateway writing the record is not sandboxed,
so the record is never reached
through a link: `member-records`, `member-goals` and the record are each opened relative
to the one before with `O_NOFOLLOW` and written inside that pinned directory
(`member_goals._open_goals_dir`); a link at any of them is refused as
`GoalsUnreadable`, so the gateway cannot be pointed at `profiles/` or another
sealed leaf. The record itself is opened `O_NONBLOCK` and must be a regular
file, so a FIFO planted there is refused instead of hanging the read and the
per-member lock. Without `openat` (Windows) each component is checked with `lstat`
first. It is name-scoped like the rules file. Bots created before this
change start with no goal and every check-in off.

The record is held to `member_goals._RECORD_MAX_BYTES` (64 KiB) at write time,
measured on the exact UTF-8 payload written, which is also the read cap: the
oldest readings are dropped until it fits, a key result's last one, which dates its
current value, only when no key result has two. A write that still does not fit
is refused `record_too_large`, so a record is never too large to read. `goal_read`
answers the record's view unindented, as the record is stored, so the same cap keeps
that answer under the 100,000-character tool-result cut (`MAX_RESPONSE_LEN`), with
about 34,000 characters to spare; the cap is measured before the scrubbers below, so
only strings they lengthen (credential-shaped URLs), readings above all, eat into
that margin. Every
goal string leaves the record through the dashboard's exfiltration-URL and
credential scrubbers (`member_goals.scrub_text`): the Goals tab and `goal_read`
view (`public_view`) and the saved report's title and Markdown. Both routes build
that view off the serving loop, as the app and Crew API reads of it do, because it
scrubs every reading the record holds. The goal
and key-results compare-and-sets accept the scrubbed form the page was shown as
`expected`, and a saved string that is exactly the scrubbed form of the stored one
keeps the stored text (`member_goals.keep_unscrubbed`), so saving one milestone
never replaces another's real text with redaction placeholders. With a cron store, when each step works
and no other live crew derives the slug, deleting a Bot removes those of its check-in schedules
that the delete's listing of the store holds
(`crew_removal._remove_goal_check_ins`, or for the route's delete the step inside
`crew_removal._delete_crew_member` described below). A check-in or another schedule of the
deleted Bot can stay after a delete, for one when the cron store is busy for the whole delete; see
`_remove_slug_things` inside `crew_removal._delete_crew_member`, `crew_removal._remove_goal_check_ins`
and `member_schedules.pause_member_schedules`. The goal record stays,
like the rules file. The other schedules that wake the
Bot (`bot_pause.runs_as_bot_alone`, so a Crew API schedule that stores only its name too) are
paused and kept (`member_schedules.pause_member_schedules`, by the same rule about the
slug): every run would fail. One that selects no Bot and whose name is also an agent the
person or its project has installed, readable now and no Bot's private copy, runs that agent and
stays on (`member_schedules._runs_without_the_bot`), as a schedule made for a Bot of the older
agent sync does; a Crew API schedule must also pass the judgement each of its runs starts
with. The deleted Bot's own file, which stays in `mates/agents`, never counts. A reminder, a
script, a command and an app's schedule run no turn of the Bot and stay on. One that cannot be paused does not keep the others on. Which code runs
the two steps depends on who removes the Bot. `kirocrew agent delete`, the
`POST /api/agents/sync` prune of a package Bot whose spec is gone and the startup prune of
never-chatted generated mates run both through `crew_removal._remove_member_leftovers`.
The route (`DELETE /api/agents/{name}`) and an app retiring a Bot of its own
(`ctx.members.retire`, which runs the route's own delete armed with the Bot's `member_id`)
run both in `crew_removal._delete_crew_member`. With a cron store, when each step works and
no other live crew derives the slug, the worker that removes the record lists the store and
removes the Bot's check-in schedules that listing holds
before it gives `memory_store_namespace_lock` back: a `kirocrew agent create` in another process
commits its record under that lock (`memory_stores.persist_member_config`), so it cannot
land between the record's removal and the removal of the schedules. With a cron store, when
that listing worked, the route's delete hands the ids the listing held (`only=`) to a
`pause_member_schedules` call it makes after the lock is given back, so that pause turns off no
schedule whose id is not among them: one made later may belong to
a Bot made since on the same slug. With a cron store, the route's delete hands no ids
(`only=None`) to a pause call it makes when that listing was not made or did not work,
so that pause leaves no schedule out by its id. The route's delete hands no cron store to a
`_remove_member_leftovers` call it makes, so that teardown runs neither the check-in removal nor
the pause. With no cron store, no delete runs either step.

Since such a Bot has a goal and no description, the Profile card's About
shows its first goal, marked **From the goal**, while the description is
empty; every other reader takes an empty description as it always has. A goal
record that cannot be read says so there (`ErrorNotice`), instead of reading as
"no goal".

A `crewmate.create` card writes its `goal` here as the new Bot's first
goal, never as `description` (the `POST /api/agents` step sends none). The goal
is its own apply step after the create (`CREWMATE_CREATE_GOAL_STEP`): a `PUT
.../goals/long-term` with `expected: ""`, its path segment filled from the
`member_id` step 0 returned and its `member` from step 0's `name`. Its optional
`model` rides the step 0 body, so the Bot is pinned when it is made and the
create route's own model check judges it: an id the account cannot serve fails
step 0 (`invalid_model`) and no Bot exists. The card shows it as a read-only
Model row; omitted, `""` and `auto` send no pin. Its optional
`schedule` is the Bot's work schedule and follows as the last step
(`CREWMATE_CREATE_SCHEDULE_STEP`), unchanged: the same job name and message, never
a goal check-in. A failed step stops the plan, so a goal write that fails leaves
the card `partial` saying the goal (and any schedule) was not saved, and its Undo
removes only the mate.
A card persisted before goal records (goal in `description`, schedule at step 1,
`change_card_catalog.legacy_create_apply`) still rebuilds, in either shape a
released build wrote: with step 0's `first_greeting: true`, or from the builds
before it without that key (`first_greeting=False`). Unstarted, it runs
the current plan; started, it keeps its plan and evidence indexes, and its Undo
finds the schedule by the step-1 evidence `id` (`_create_schedule_index`), as
does the after-read its Undo compares (`change_cards.read_state`).

A `crewmate.goal` or `crewmate.key_results` card compares the raw record once more
under the goal writer's lock, right before its Apply or Undo writes
(`handlers/change_cards_goal_guard.check`, armed only on the owner-authed card step):
the route's own `expected` also takes the scrubbed text a page shows, so it would pass
an owner edit of only a hidden part. A difference answers `409 changed_meanwhile`. The
Undo of a goal the card **added** deletes that goal, so it is refused
(`409 goal_has_milestones`) while a milestone serves it, the one held for its own Undo
included: the card has no record of links made since. It is asked before the Undo's
first step, so the Heartbeat stays on, and again under the lock. The card keeps its
Undo and sends the owner to the Goals tab, whose remove keeps the links for one Undo.

What such a card's Undo compares with is the state its own Apply write left, read under
the same goal writer's lock (`change_cards_goal_guard.left_state`) and kept in the card's
private `after` from that step on, so an edit saved before a goal card's Heartbeat step
or before the card completes, a hidden part included, refuses the Undo. A goal card takes
only its own goal's text from there. A finished card cannot be hidden while its Undo runs
or is between two of its steps (`409 card_busy`); an Undo that failed, was refused or
withdrew its first step leaves it free to hide.

A `crewmate.key_results` card snapshots the full records too
(`key_results_records`; `change_cards.comparable_state` compares the
`{text, target}` shape, the records' ids and the goals each serves, never their
readings). Apply sends that preview's ids and links as `expected_ids` and
`expected_links` alongside its `expected` wording; `set_key_results` validates
these expectations and compares all three inside the same locked mutation that
writes the set. A links-only edit or same-wording recreation after the card's
early snapshot check is therefore refused, while a fresh reading or same-value
save is not a conflict. Its Undo
sends them as `restore`, with the ids its Apply wrote (that step's evidence
`ids`) as `expected_ids` and the goals each served (evidence `links`) as
`expected_links`, which `member_goals.restore_key_results` compares under
the record's lock. A set recreated since with the same wording carries new ids,
and a newer card that changed only which goals a milestone serves changes
`links`, so a stale Undo is refused rather than replacing it and its readings. The plan
is public (`CardStore.public`), so every string in it, the replaced set and the
restored records with their readings, goes through `member_goals.scrub_text`.
What goes back is the raw text: the card's Undo step hands the routes its private
`before` snapshot (`change_cards.REQ_CARD_RAW_RESTORE`), and a value in the body
that is exactly the scrubbed form of the snapshot's is restored raw.
The restore keeps every key result the card kept exactly as it is now, readings
recorded since the card included, and brings back from `restore` only the ones
the card removed, with their ids, readings and current value. A card's goal
text and key results are cleaned as the record stores them
(`member_goals.clean_text`, which keeps an emoji-block code point this Python's table
leaves unassigned unless the text would need redaction once it is out), so its after-read
shows the write. The `set_goal` and `set_key_results` answers name in `warnings` each
control, joiner or bidi control that cleaning took out, by code point
(`mcp_mate._cleaning_warnings`), and the owner's `goals/long-term` and `goals/key-results`
writes answer them as `dropped_characters`, which the Goals tab shows as a note where the
save leaves the user.

The side panel's **Dashboard** tab shows no goal summary: it is the Bot's
own page, and the goal, its milestones and the reports are on the Goals tab
only.

The chat SidePanel has two standing entries on this page: the leading
**Dashboard** tab and pinned **Files**. Dashboard renders the Bot's dynamic
dashboard (`CrewDashboardTab`, read from `GET /api/members/{slug}/dashboard`) for
every reader: the page fills the tab, with no summary card, Contained bar, Expand
control, identity row or Command Center around it. A Bot with no adopted
page (the read answers `state: "empty"` with no template, no bound package, and
no shipped page named for its slug) has no page in force and shows the
SUGGESTIONS page (`CrewDashboardEmpty`): the
Bot's face under a first-person bubble and three prompts that only fill its
chat box (`onAct`); a staged preview and a root session's Overview are not
affected. A refresh opens the Dashboard tab rather than the strip's persisted
focus, once per Bot and strip bucket per page load (`dashboardOnLoad.ts`),
so a tab picked afterwards or on an in-app return stays. **Waiting on
you** is data the Bot's own page binds, the `waiting` slot fold (see "A
Bot's own record as folds" below). The list it folds is
`dashboard/member_waiting.waiting_items`, newest first, at most five: every
speech row of the Bot's own thread since the person last answered whose
text ends in an `[OPTIONS: ...]` line, every `ask_question` card still waiting
there, and every change card still pending there, titled by the card. The
person answers with a row a human send path marks
(`history.HUMAN_TURN_META_KEY`: a typed message, an `[OPTIONS]` chip pressed in
the chat, a steer, but not a steer the person took back,
`history_schema.is_retracted_steer_row`), with a note a follow-up note chip wrote
(`meta.optionAction: "note"`, which also tells the feed to read the list again, since
it writes no crew-log entry), or by pressing a change card in that thread (applied,
partial, failed on apply, or declined; its `finished_at` is the answer's time):
any of these ends the walk, so every question asked before it clears. It reads the
same rows and parser the sidebar's question badge reads
(`slot.sidebar_messages`, the bounded tail a restored thread holds before its
window loads) and the change-card store, so a gateway wake, which writes no row
and presses no card, keeps an item, and so does a card that only expired. A
waiting card expires and leaves the list when another card in the thread applies
the same change, or a repeated proposal finds it already made (history.md "Card
rows"); a failed card that expires this way stops counting as the person's
answer, as it does at its 24 h expiry.

**A Bot's own record as folds.** Two facts a page about a Bot's
work needs are recorded into its own DM session log by the gateway, as
snapshots, at the point each changes (`dashboard/crewmate_feed.py`, started
from the app's startup hook beside `bind_serving_loop`, a no-op with the crew
log off): `dashboard/goal_recorded` after every write of the goal record
(`member_goals.add_change_listener`), folded as `goal` (the first goal's text,
the goals, each milestone's target and the reading the Bot last recorded with
`key_result_progress`, side by side as text with its time, and the totals; whether
a milestone is reached is the Bot's own word in that reading, never judged by the
gateway), and
`dashboard/waiting_changed` when `waiting_items` differs from the last list
recorded, checked after each growth of that DM log (`emit.add_growth_listener`,
coalesced for 0.4 s; only a session's first growth in that window walks the open
slots to learn which thread it is, and a retired question looks its slot up by key), folded as `waiting` (`items`, `count`, `omitted`, `newest`). A change card
that expires writes nothing to that log, so each record arms one timer per thread
for its soonest open card's `expires_at` that reads the list again as a retired
question does (after 60 s instead when a card is past its expiry but still open, or
the append that emptied the list has not committed). A timer does not survive a
gateway restart, so once the restore has put the tabs back each thread idle since
learns the session it last logged into (its newest crew-log unit, read off the
loop) and has its list read again as a retired question does, which drops a card
that expired while the gateway was down and arms the timer for the next one. The list
reads the change-card store, and the settle runs on the serving loop, so each
settle first awaits `CardStore.warm()` (the file and vault-key read in a worker
thread); when warming fails nothing is recorded, so the last complete list stands
rather than one missing the store's pending cards, and the cold store is never read on the loop (`test/test_crewmate_feed_cold_store.py`).
One settle asks the store for the thread's cards once: the list and the expiry
timer read the same answer (`waiting_list(..., read=...)`); a list that did not
read the store leaves the timer to read it itself (`test/test_crewmate_feed.py`).
A goal
write before the feed knows the thread's session (no turn logged yet, or a
restart still restoring the tabs) is held in `crewmate_feed._held_goals`, newest wins, and
recorded on the thread's next growth, when its session is known. An
entry is appended only when its snapshot differs from the last one this
process recorded for that thread, so the check's own append records nothing.
A snapshot counts as recorded only once its append commits (the writer's
`on_settled`); one the writer rejects is appended again on the next check, and
one still being written is not appended twice. A new snapshot is compared with
the newest one being written when there is one, else the last committed, so a
goal changed and changed back while the writer is busy is appended again. The
newest goal snapshot is held until an append of it commits. Each thread
remembers the session it last logged into, so a growth that lands after the
turn's teardown still records that thread. A goal snapshot shortens every cell
until the entry fits one crew-log line, and carries `goals_total`,
`milestones_total` for the whole record. Goal and milestone text is
redacted like the waiting list. Both lists cut at their fold's row bound and
count what they cut (`goals_omitted`, `milestones_omitted`, `waiting.omitted`).
A goal written before the thread had a session (the create flow sets it before
the first turn) has nowhere to land then, so the thread's first growth that
finds no goal recorded reads the record off the loop and records it.
Both folds are slot-keyed and eager, so the frame's live push moves a page
bound to them with no `dashboard_write`. A refresh opens the Dashboard tab rather than the strip's persisted
focus, once per Bot and strip bucket per page load (`dashboardOnLoad.ts`),
so a tab picked afterwards or on an in-app return stays. Its "Opening the
conversation" line is withheld while the main column already says it
(`activeSlot` unset), so two live regions never say it at once. This page never
passes the in-chat Command Center dock opener into its `ChatPane`: the permanent
Dashboard tab is the one entrance here, so a second control would point at a
different dashboard concept from the same conversation. With no Command Center
in the tab there is no unsent answer for the page to hold or guard, so exits ask
only about a Schedules draft. The Bot's `panel_publish` record keeps its MCP
tool and its `GET /api/members/{slug}/panel` read; no surface on this page draws
it. Files is the standard SidePanel browser scoped
to the workspace rule above, labelled **Workspace** on this page's strip (the
Profile card's word for the same directory; `SidePanel.viewTitles` changes the
title only, the tab id stays `files`). The browser's own header carries the same
`viewTitles` word, so tab and header agree. Dashboard and Files are the only
STANDING tabs. Side Chat remains available dynamically through selection Ask
and the plus menu; it is not a standing entry — and the plus menu offers
Terminal, Browser and app-contributed tabs, bound to the member's slot
once the thread is confirmed. Withheld outright are the
transcript-fed views (Changes / Issues / Links / Pins, plus the session
Summary), Subagents, Workflows and Git (a Bot hands its work to workers), the
diagnostics group (Logs / Context / Crew log), the chat page's Command Center,
and Artifacts — a pinned standing
tab on the chat page that has no place in this page's Dashboard, Sessions + Files set
(`MEMBERS_WITHHELD_VIEWS`). Withholding that LIST does not withhold an
artifact DOCUMENT: `SidePanel.isWithheld` ties every document tab (file, diff,
folder, artifact) to `'files'`, which this page withholds only while the
thread is unconfirmed, so an artifact opened from a reply link gets its own
tab here while the Artifacts list stays off the strip (an artifact tab keyed to `'artifacts'` would appear and vanish
in one frame).

SidePanel's resting width on this page is 60% of the row after the live navigation
rail, clamped so `CHAT_PANE_MIN_W` remains; a persisted user drag wins. The shared
`SidePanel.defaultWidth` prop changes only the no-preference fallback, leaving the
chat page at its own resting width (`sidePanelDefaultWidth`, see learn-cron-dashboard,
"Side panel width storage"). The Profile hover card uses 34% of the row and never inherits
that width.

The remaining settings — built-from template, memory binding, cloud, routing —
live only in the crew editor. Operator-facing memory diagnostics never render in
Profile or SidePanel.

## One-time prune of sync-generated Bots (startup migration)

Older dashboards called `POST /api/agents/sync` on every chat mount, and that
sync enrolled discovered user and package specs as Bots: a `config.agents`
row with no `member_id`, on the shared `default` memory store, bound to the spec
by name and stamped with the spec's discovery source (`builtin`, `package`, or
`aim`, the package source's older name). An existing install therefore carries
one Bot per synced user or package agent, most never opened.
`crewmate_prune_migration.py` runs once
at dashboard startup (`start_dashboard`: kicked as a tracked background task
right after the listener binds — `_kick_crewmate_prune`, the same shape as the
other post-bind `_kick_*` calls — and awaited by nothing on the startup path,
so the scan never gates readiness. The slot restores do not wait for it
either: a removed row's DM thread held no turn, and a session that ran its
agent elsewhere resolves the same name onto the installed agent on the default
crew's workspace and memory — the binding the removed row carried — so no
restore depends on the row. A session with no execution record gets that from
the installed-agent lookup in `resolve_agent_bindings`; one whose record names
the Bot as a `member` selection does not, because a member selection never
takes that lookup, so the record decoder re-reads exactly the shape this pass
removes as that agent (see "Records that picked a removed row" below), and every
other missing member stays refused. A recorded `kirocrew-skill-view-*`
name is mapped back to its source agent through the projection's sidecar
(`source_agent_name`) before either lookup. The headless `start_api_server` / `--slack-only`
entrypoint has no dashboard and does not run it) and settles that without any
UI — removal only; nothing is created or rebound. Each removed row then gets
the teardown a delete runs (`crew_removal._remove_member_leftovers`, from
`_kick_crewmate_prune` before the gate opens): a staged avatar and the goal
check-ins switched on from its Schedules tab go with it, resolved from the
sync-shaped record the row was judged as. The pass itself:

- **Candidate** = a row that is exactly what the sync wrote: its name is its
  `kiro_agent`; its raw `source` is a string in `builtin`, `package` or `aim`
  and matches the installed spec's source, treating `package` and the legacy
  alias `aim` as one value; and every field the sync did not copy from the spec
  is at its default — no `member_id`, the `default` store, no model, effort,
  triggers, colour, star, avatar or workspace, and no key the record does not
  declare (`_is_fresh_sync_shape`, tested on the raw row as `config.json` holds
  it; a missing declared key reads as its default). Description is copied from
  the spec and exempt from the default comparison, so editing it does not keep
  a never-chatted generated row. The spec must be installed and must itself
  have a source in `builtin`, `package` or `aim`; a missing spec, a row or spec
  stamped `kirocrew`, a non-string or mismatched row source, and a crew's
  private copy (`private_to`) are never candidates. Nor is any row bound to one
  of the runtime's own agents: a spec discovery marks `kirocrew_owned` — the
  conductor, worker, knowledge, research and heartbeat specs, which read as
  `builtin` because `agent_discovery` deliberately keeps that flag apart from
  `source` — is skipped whatever its source, so rows bound to the runtime's
  own agents (kirocrew-owned specs, and rows stamped `kirocrew`) are never
  removed. Both config layers are
  read: a name that `config.local.json` mentions in its own `agents` section —
  a `kirocrew config set --local agents.<name>.…` leaf, the capability writer's
  overlay binding — is never a candidate, whatever the leaf says, because
  deleting the base row would leave the overlay leaf as a Bot bound to
  nothing. Nor is a Bot any team lists (`crew_teams.read_teams`, the
  member names as the `teams.json` document in the `crew-teams` data-home directory holds them): placing it on a team is
  the owner's own act, so a teamed Bot is never removed whatever its
  shape. A created Bot has a `member_id` and is never removed. No memory
  directory is inspected. A row bound to a skill-view alias
  (exactly the prefix `kirocrew-skill-view-` plus 24 lowercase hex digits, the
  name the projection writes; any other tail is an ordinary row) is
  the one exception to the installed-spec test: the runtime writes those files
  to project a spec's skills, discovery never lists them, and an older sync
  that walked the agents directory enrolled one Bot per alias file. Such
  a row is judged on its own string stamp (`builtin`, `package` or `aim`) and
  fresh-sync shape; every other rule above -- `member_id`, overlay, team,
  chatted -- still applies.
- **Chatted** = the Bot's own Mates-page DM thread holds a turn, and
  nothing else counts. Its transcript lives at `sessions/dashboard_<slot
  key>.jsonl`, the slot key derived from the slug (`member_slot_key`) and, when
  the DM binding records another, that one too; compaction's archived
  segments (`sessions/archive/<stem>__<stamp>.jsonl`) count the same as the
  live file. A turn is any line past the metadata record — not parsed, since
  even a torn row proves one was being written — or a first line that is a
  message rather than a metadata record (an older build's). A session
  elsewhere that ran the agent — a subagent spawn, a cron job, an app's own
  slot, a plain chat that picked the template — used the AGENT, which stays
  installed, not the mate. Opening the thread writes the DM binding and at
  most a metadata line, so a Bot that was only clicked in the roster is
  not chatted either. The binding is read strictly, never through the
  total-by-contract `read_dm_binding` (which answers "not bound" for a damaged
  file); a binding that names another crew (slugs collide) lends nothing. Names
  that canonicalize to the same Mates-page thread are judged by that shared
  transcript, so a turn in it keeps every generated row mapped to the thread.
- **Never chatted → removed** (`remove_never_chatted`): the row is deleted
  through a delta mutate under the base config lock, and only while the base
  row on disk still has the same `kiro_agent`, canonical source identity and
  fresh-sync shape, `config.local.json` still does not name it — read under the
  overlay's own sidecar lock — and the bound spec, when re-read from disk under
  `agents_spec_lock`, still declares the bound `kiro_agent`, remains non-private
  (`private_to` is empty) and not `kirocrew_owned`, and has the same canonical
  discovery source (a skill-view alias row has no spec to re-read, so its row
  identity and shape are the whole test); and no team lists it, the team document re-read under
  `crew_teams.document_lock`. The three
  inner locks are taken inside the base lock, overlay then spec (the order every
  binding writer keeps) then the team document lock innermost — its own
  contract is the registry's lock first, then it, and nothing takes a
  registry, overlay or spec lock while holding it — and all three are
  held until the base write has committed, so neither an overlay leaf for the
  name, a spec replacement nor a team write placing the name can land between
  its check and the delete. The
  fence is identity and shape, not equality with a default-filled snapshot, so
  a row written by a build whose record had fewer keys is still recognised. A
  row whose identity or protected shape changed, a spec that vanished, became
  one of the runtime's own or
  stopped reading as a record, a row that gained an overlay leaf, or a row a
  team came to list is
  **refused**: a refusal is not a commit, so the pass writes no marker, logs the
  names, and the next boot re-judges them. A description edit alone does not
  refuse the delete. Only the base row moves; the overlay and the team document
  are never written and
  the spec is only read.
- **Chatted → untouched.** A kept Bot stays exactly as it is: on the
  shared `default` store, with no `member_id`. A memory binding is identity and
  is chosen only at creation; an existing member retains its exact V1 binding
  ([memory-skills-hooks](memory-skills-hooks.md#member-memory-experience-and-lifecycle)),
  and no startup pass rewrites it.
- **Doubt keeps; the pass always finishes.** A binding that cannot be
  resolved (a trust-root containment refusal included), read or parsed, or a
  transcript that is there but cannot be judged — the open or read fails, an
  archived segment disappears after it was listed, the file is empty (a
  transcript is born with its metadata line, so an empty one is a torn write),
  the first line is over the 64 KiB budget, not UTF-8 or not JSON — keeps that
  candidate, listed under `doubted` with the reason; the others are judged on
  their own threads. No conversation log at all keeps every candidate, and so
  does a `teams.json` team document that is there but
  cannot be read (`TeamsUnreadable`): no candidate can then be shown to be off
  a team. The pass still completes and writes the marker, so a bad
  file costs at most one boot's judgement and never a prune that re-runs — and
  holds every write — on every later boot; a row kept this way loses nothing
  by staying. One WARNING line names the kept-on-doubt Bots and why. The
  one startup step that deletes a transcript, the channel transcript migration
  (`migrate_channel_transcripts`), merges but keeps its orphaned copies while
  the pass has not settled, and a tracked follow-up
  (`_kick_deferred_transcript_removal`) removes them once the pass has
  returned, off the readiness path.
- **Agent-writable paths are opened defensively.** Transcripts are opened
  through `open_file_no_reparse` (`O_NOFOLLOW` / reparse-point refusal in the
  same operation as the open, `O_NONBLOCK` so a FIFO cannot hang the pass) and
  read only when `fstat` says regular file; a link or anything else is "no
  record" — neither evidence nor doubt.
- **One process runs the pass.** The whole pass — the marker check, the
  history scan, every delete and the marker write — runs under an exclusive
  cross-process lock on `<config dir>/crewmate_prune.lock`
  (`platform_compat.file_lock`), and the marker is
  created `O_EXCL`. A second gateway on the same data home cannot run its own
  pass beside the first: its pass waits on the lock — and its own request
  barrier holds its writers for as long as it waits — then finds the marker
  and returns. The wait never gives up: every 120 s (`PRUNE_LOCK_WAIT_S`) it
  logs one WARNING and tries again, counted in the report's `lock_waits`. A
  pass that returned with the lock still held would settle its own barrier
  and let a session bind a Bot the holder had not judged yet, and the
  holder would then delete a row in use. A holder that dies releases the lock
  with its process. Between tries the marker is checked without the lock; it
  is written last, under the lock, so its presence means every delete is
  done. A process-local event alone would let the second process bind a
  session to a candidate between the first's history scan and its delete.
- **Serialized.** `DashboardState.crewmate_prune_settled` is cleared BEFORE
  the listener binds (`_register_crewmate_prune_gate`, installed next to the
  workflow gate) and set after the pass (in `finally`). That function's
  middleware holds every request whose method is not `GET`, `HEAD` or
  `OPTIONS` — on any path, so the route table never has to be mirrored — until
  the event is set (bounded at 60 s, then 503 `prune_in_progress`, which under
  `/v1/`, except the frozen `/v1/chat/completions`, has the Crew API's error
  body, `X-Request-Id` and `Crew-API-Version`). Every
  writer that can bind an agent to a session while the gateway is up is such a
  request (chat send, slot create, slot agent switch, member thread, channel
  add, session import under `/api/`, and `POST /v1/chat/completions`), so no
  session can bind an agent and no DM thread can be written to between a
  candidate's check and its delete. One READ is held too, whatever its
  method: every request under `/api/members`
  (`_CREWMATE_PRUNE_GATE_HELD_PREFIXES`), so the roster is read once the pass
  has settled and never lists a row the pass is removing. A held request that outlives the budget is answered 503 and writes
  nothing; it does not stop the pass. The writers that do not come through HTTP
  — the subagent pump, channel agent resume, cron dispatch — start only after
  `await_crewmate_prune_settled` returns (`GatewayOrchestrator.run`, after the
  memory barrier and past `KIROCREW_READY`, so readiness never waits; the
  standalone dashboard before its inline channel resume), and that helper
  returns only once the pass has RETURNED — never beside a pass that can still
  delete. Its 60 s budget bounds how long the pass may keep deleting, not how
  long the writer waits: on timeout the helper sets
  `DashboardState.crewmate_prune_abandon`, which the pass polls before each
  candidate and again inside the config lock right before each delete; the pass
  then keeps whatever it has not judged (listed under `doubted` with
  `ABANDONED_REASON`), writes its marker and returns, and the writer starts.
  The pass always returns: its opens are non-blocking and its lock acquires are
  bounded (`platform_compat.file_lock` raises rather than waits on a stuck
  holder), and either path ends in `finally`. The pass is kicked immediately
  after `_start_site` and runs alongside the rest of startup, so the hold is
  the pass itself (one marker stat on every boot but the first). The fast path
  is one `is_set()` read per request. Each candidate's check runs immediately
  before its own removal, never once for the whole list.
- **Marker.** A completed pass (a no-op included) writes
  `<config dir>/crewmate_prune_v3_migrated.json` with `{migrated_at, removed,
  kept, doubted}` — the same marker-file seam the config loader's one-shot migrations
  use (`connections_ui_migrated.json`); later boots return at once. One INFO
  line records the removal: `removed N unused auto-generated Bots:
  <names>`. The first build of this pass wrote
  `crewmate_prune_migrated.json`; it judged only user-authored specs and
  counted any session that ran the agent, so on an install full of package
  agents it removed nothing. The next wrote `crewmate_prune_v2_migrated.json`
  and skipped every row bound to a skill-view alias, since no installed spec
  matches one. Neither older marker stops the current pass, which runs once on
  those installs too. All three markers are kept: each one's `removed` list is
  adoption provenance, and `removed_crewmate_names` unions the three, so
  deleting a marker would strand the records its pass left behind.
- **Removal journal.** Before each delete commits, the pass appends the name
  (one JSON string per line, synced) to
  `<config dir>/crewmate_prune_v3_removed.jsonl`, and `removed_crewmate_names`
  unions it with the markers. When the config write is then refused or fails,
  the row stays and the pass cuts the journal back to its size before that
  entry. Only a process killed between the entry and the write, or a take-back
  that fails (it is logged), leaves a row that is still in `config.json`
  listed, and the next pass judges it again. A pass that refuses a row writes
  no marker, and neither does one that dies mid-pass; the journal keeps the
  rows such a pass already deleted listed as removed. Each entry starts on a
  fresh line, so a torn line adds nothing and cannot hide the next one. The
  journal is written and read only as a regular file, never through a link or
  junction at its name (POSIX and Windows), so a link, FIFO or device at its
  path fails the pass before its first delete instead of redirecting the write
  or hanging the pass.

### Records that picked a removed row

Removing a row must never strand a record that picked it. A chat, a fork, a
subagent run or a cron job that picked a synced Bot persists an execution
record of exactly the removed shape: `selection_kind == "member"`, no
`member_id`, the `default` store, and `selection_name == template_id`. After
the row is gone that record names a member that no longer exists, and every
reader that checks the kind would refuse it -- a resumed or forked chat
(`Crew Member '<name>' is unavailable`), a continued subagent (`selected member
is unavailable`), and the prompt builder's member lookup.

So the record DECODER answers once for every reader:
`execution_from_record` passes each decoded record through
`adopt_removed_synced_crewmate`, which re-reads exactly that shape as the
installed template on the same `default` store when a prune marker or the
removal journal lists its name as removed and the name is absent from
`config.agents`. A name that is
merely absent, never recorded as removed, keeps refusing. That is the binding the removed row carried, so no other store
becomes reachable. A member with an identity, its own store, or a name that
differs from its template keeps refusing, and so does a record whose config
cannot be read. A template that is no longer installed still fails at the
resolver. The spawn gate applies the same rule to the one input that is not a
record: a slot's inherited `("member", name)` selection whose row is gone keeps
its template on the shared store, and refuses on any other store.

Because the decoder adopts while the stored bytes still say `member`, a
compare-and-set must compare like with like. `bind_session_execution`'s two
CAS predicates (the persistent admission and the restricted privacy
tightening) decode the stored carrier the same way before comparing it with
the decoded record they read (`_carrier_still`). Comparing the decoded
record's `to_record()` with the stored bytes reads the adoption itself as a
concurrent change, and refuses the first send of every such chat with
`session changed during admission`. A carrier another writer changed between
the read and the CAS still decodes to something else and is still refused.

Any future pass that deletes `config.agents` rows must either preserve this
invariant or rewrite the records first. `test_crewmate_prune_migration.py`
pins it (`test_records_bound_to_a_removed_row_stay_executable`: every row the
pass removes decodes as an executable template), and
`test_pruned_crewmate_records.py` pins each reader.

Removed rows do not come back: the dashboard pickers read
`GET /api/agents/catalog` and nothing calls `POST /api/agents/sync` (`useAgents`),
so the rows this pass removes were written by older builds. The sync route's
own contract is unchanged.

There is no enrol-on-mount path from a custom agent to a Bot; the
Bots page's empty state with **New Bot** is that path. What an existing
user actually has is the opposite problem — the Bots the old sync already
made — and that is what this migration settles.
## A Bot's chat

### Its session is back before the first message

A thread whose agent starts only when a message is sent keeps the person waiting two to four
seconds after every gateway start and every idle end. So the thread's session is re-opened
like any other chat's: when the page opens on it, the owner comes back to it, or a key is
pressed in its box (session.md and learn-cron-dashboard.md, the `slot_focused` frame), under
the same admission, caps and 600 s limit.

The Bot's private memory sets one more condition (`dashboard/bot_thread_start.settled_execution`).
A turn settles the chat's identity before its claim, and a start outside a turn may not
guess it. So the thread starts early only where nothing is left to settle: its slot key
carries the member's id, its execution record names that member, a store and a template, and
the config still resolves the Bot to the same three. The start reads the record and writes
none, takes the Bot's approval mode first as the turn does (`crewmate_approval.seed_for_turn`),
and claims with the turn's own arguments, a linked thread's channel included
(`dashboard/session_channel.py`). A first conversation, a Bot moved to another template or
store, a chat that keeps nothing, an app's session, a chat of the Sessions list that runs the
Bot and every worker wait for their turn. `test/test_bot_thread_start.py` holds the table.

Four more states leave the thread of such a Bot, one with a memory of its own, to its turn.
A thread on the shared memory starts ahead as every chat does, so only the first of them
holds for it:

- **A conversation the context cap may trim.** The cap judges a chat at its turn's start by
  the reading its last turn stored, and a session loaded before that has none. So a thread
  over the cap's line is not loaded ahead of its turn
  (`chat_turn/context_cap._context_cap_owns_start`; RFC conductor context cap, 3.2). The
  same question is asked for a goal conductor's chat and a capped worker's.
- **A start that is staggered after a crash** (`cautious_boot.start_is_staggered`): the host
  may still be short of memory, and nobody asked for this process yet.
- **A paused Bot** (`crew_pause.holds_slot`): a message to it waits in the queue until Resume.
- **Channel servers that are still coming up.** A chat mounts its Bot's channel servers and
  bot messaging once, when its agent starts, and the gateway starts them behind the saved
  chats. Both are Feature Previews; with them off nothing is asked.

### Where a Bot's prompt text lives

Every piece of text a Bot is told lives in one file,
`src/kiro_crew/crewmate_prompts.json` (package data, listed in `setup.cfg`
and `MANIFEST.in`): the conductor's member section (`conductor.*`, assembled by
`context_assembly/member.py:build_member_section` and `operating_mode_block`),
the worker's principles (`worker.principles`, `mate_worker.mate_worker_prompt()`),
the piece a conducting worker is given (`worker.conducts`,
`mate_worker_conducts.conducting_worker_kit`), every gateway wake (`wake.preamble` and `reminder.*` in
`dashboard/goal_reminder.py`; `goal_setup.*` in
`dashboard/goal_setup.py`; `worker_report.*` and `rebind_notice` in
`dashboard/mate_thread_wakes.py`; `user_action.*` in
`dashboard/mate_user_actions.py`; `welcome.*` in `dashboard/mate_welcome.py`;
`upgrade_notice` in `mate_upgrade_notice.py`) and the hand-off capability
note (`dispatch.*`, `mate_capability_catalog.dispatch_summary`). One key per
piece; its `_about` entry names where it is assembled and which placeholders
it takes. The modules keep only the assembly: `crewmate_prompts.text(key)`
returns a piece, `crewmate_prompts.fill(key, **values)` fills its named
`str.format` placeholders and refuses a missing or an unknown one.
`test_crewmate_prompts.py` holds the rule: every piece is read by an
assembler, every key an assembler names exists, and no sentence of any piece
is left as a literal in those modules.

A Bot with a member id is also told of its own knowledge library. The execution record
decides, not the desk (`mate_worker.is_told_of_own_library`):

| Turn | Text |
|---|---|
| the Bot itself: its desk, a channel turn, a task run or hook, a scheduled turn or sequence on its own agent, a sub-agent that runs as it on its own agent | `conductor.knowledge_item` |
| its own worker (`mate_worker.is_own_worker_execution`): a hand-off, a scheduled turn, a sub-agent run on it | `worker.knowledge` |
| a delegate on any other template | none |
| a Bot with no member id, and its worker | none |
| a heartbeat, a chat that is no Bot's | none |

An incognito or temporary session gets its row's text, which says that such a chat adds
nothing. `test_every_caller_gets_the_text_its_record_calls_for` pins the table. At the
desk the text follows `conductor.crew_log_section`; elsewhere it follows the identity.
Both texts name what goes there with
`knowledge_add_document` (an SOP or runbook, a long write-up, a research result, a
retro), to search it with `local_knowledge_search` before that work is done again, and
what stays in memory; the worker also names the `source_uri` in its report's
`artifacts`. A Bot with no member id has no such library (its documents go to the Global
one), so it and its worker are told neither. That is why the text is not in
`worker.principles`: the worker template is shared and cannot tell the two apart.

Every crewmate-only concept and tool is named once in the conductor's own
system section: `conductor.crew_log_section` (`[YOUR CREW LOG, DASHBOARD AND
TOOLS]`), added after `[HOW YOU WORK]` at the desk, a phrase each: the crew
log and its readers (`crew_log_read`, `crew_log_list`,
`crew_log_projection`) and folds; the Dashboard tab as a page the Bot
owns and builds from folds, styled from its project and goal unless the user
asked for a style, with a missing fact recorded as a new crew-log event type;
the Kiro Crew docs search (`search_docs`, `find_ui` on `kirocrew-guide`, which
both the conductor's fixed servers and the worker's base config mount);
`work_ledger_record` / `work_ledger_read`, `save_goal_report`, `save_notes`;
the worker's kit, the capability card that adds to it, the Profile's
Permissions reaching its sessions, and its own worktree under the crew/
prefix. `test_every_crewmate_only_tool_is_named_in_the_assembled_conductor_prompt`
reads the tool names from the `kirocrew-mate`, `kirocrew-panel`,
`kirocrew-crew-log` and `kirocrew-work` server sources plus the guide and
session tools, and fails when the assembled prompt omits one, with an explicit
exempt list (`panel_templates`, `work_brief`, `work_report`,
`work_ledger_rebuild`, `offer_dashboard_page`). `offer_dashboard_page` is exempt
because its per-turn note names it (`dashboard/page_offer.py`), and its tool
description says to call it only when that note does. The worker's principles add one line: facts the
Bot's Dashboard depends on are recorded as crew-log events, through the
tools that record them. It also says its project directory is the Bot's
own worktree on `<prefix><crewmate>/<repo>` (`crew/` unless another prefix
is set, shown by `git branch --show-current`), to commit there and name further
branches under that prefix, to rebase onto the default branch itself when it
needs that branch's changes, and to check a branch with `git merge-tree` before
it pushes.

A Bot promises only what it knows it can do (bug-bash H4: it said "I'll
install Rust", hit the `pipe-to-shell` rule, then offered the chip "Ask for a
card to let you install it", which no card kind can raise).
`conductor.how_you_work` item 1 tells it to hedge an action a safety rule or an
approval can stop ("I'll try; if a safety rule blocks it I'll give you the
command"), and when one is blocked to put the exact command in a
`run-yourself` fence whose info string carries `summary="…"`, one factual line of what it
installs or does and from where (no persuasion; `worker.principles` asks the worker for the
same line), never offering to ask for a permission, setting or
card to get past it. An assistant chat turn draws that fence as the run-it-yourself card
(`RunYourselfCard`, [learn-cron-dashboard](learn-cron-dashboard.md#direct-terminal-commands-from-the-composer)):
the command verbatim, the Bot's summary when given, the fixed line "I can't run this, but you can.", Run in
terminal through the existing confirm dialog, and Copy, so a new user need not know where a terminal is. Any other surface draws the fence
as a plain code block, so text from outside the agent cannot pose as its hand-over.
The `denied_command` change-card kind was not used for this: it adds or toggles a
user deny rule, a settings change, while this is the person running one command. Item 5 says a suggested reply (an `[OPTIONS:]` chip) offers only
what the Bot can then do, never asks it for a card (a card that fits is
raised directly, since the card is the question), and carries no internal word
(card, worker, helper, a tool name such as `propose_change`); nothing else the Bot
writes to the user says worker, helper, session or dispatch either. Item 2 tells
the Bot that to the user it is one Bot: its workers are part of it, so work a
worker does is the Bot's own, and it never tells the user it cannot do a task or
that someone else must, but says it will handle it and reports the result. That
rule covers work a worker can do: a task a rule blocks, or one only the user can
supply something for, is still said plainly, as items 1 and 3 say.
`worker.principles` tells the worker to report a blocked command with the exact
command in a code block rather than look for a way around it. The refusal
itself also says this to any session: the `pipe-to-shell` category has its own
remediation class ([security](security.md), `deny_guidance.DENY_CLASS_REMOTE_SCRIPT`).
No gate moves. `test_crewmate_prompts.py` pins the wording, and
`website/src/components/chat/crewmateChips.ts` is the render-time backstop: in a
Bot chat (`ChatPane` with `crewmate`) a chip that asks for a card is not
offered. It matches narrowly: one of our card names after an article ("a change card",
"an approval card", and the same names per language), `propose_change`, or the H4 shape
"ask for a card" / "raise a card". A generic verb with a card noun ("Give me the card
number", "Make the cards bigger", "Change card colors") is the user's own task and is
kept; the matcher errs toward keeping. It is display only; the
transcript keeps the reply as written.

`scripts/crewmate_prompt_preview.py --fixture <name> [--piece <p>] [--diff | --write]`
runs the real assembly over a fixture in a throwaway data home and prints
every assembled prompt, offline; the fixtures and their goldens are in
`test/fixtures/crewmate_prompts/` (`all-met`, `card-waiting`, `worker-gap`,
`no-tools`), and `--diff` compares against the golden.

A member-mode slot's transcript is the Bot's whole working record: the
`[auto-nudge cycle N]` turns of its patrol loop, `[Cron notification …]` and
`[Subagent completion event]` envelopes, every tool call, and the say-nothing
reply a quiet Heartbeat, `[Worker report]` or work-ledger patrol turn ends on: a
patrol wake with no news for the user says nothing, and a finished task is
reported with its evidence (the Bot's own patrol rule in `conductor.patrol`). The Members page's chat pane shows **only what
the Bot says to the user** and the user's own messages. Everything else stays in the slot's history and is filtered at render time by `filterCrewmateChat`
(`website/src/components/chat/crewmateBubbles.ts`), which `ChatPane` applies
when its host passes `crewmate`. Ordinary chats never pass it and are drawn
unchanged.

What is hidden: rows with role `nudge`, `inject`, `subagent`, `tool`,
`tool_call`, `tool_result`, `thinking`; and an `assistant` row that is not
speech — invisible-only content (the bare U+200B the model is instructed to
answer a quiet turn with, `isHiddenInvisibleAssistantRow`), a row whose only
content is something this chat does not draw (the content-less row
`_attach_file_changes` writes for a quiet turn that only changed files, since
the chat draws no file chips, or a reply that is only a `[STEERING steer-…]`
note, since it draws no Steered chip), a gateway system
notice written under the assistant role (compaction, session reload), or an
injected workflow completion. A turn that ends without addressing the user is
therefore a turn whose final assistant text is empty: the model's own silence
is the signal, and no heuristic over the words decides for it — a row with
visible words is always shown, so a finding or a question can never be
filtered away. No "N quiet patrols" divider is drawn in their place. Rows the
user must see or act on stay: `user`, `error` — except the PENDING links of the
gateway's transient-5xx ladder (`meta.notice` of `transient_retrying` /
`transient_resuming`, `isPendingTransientNotice` in
`pages/chat/gatewayNotice.ts`), which are runtime notices in all but role:
the turn is already re-queued, and on a patroller they otherwise stack one
"Connection restored" card per retried wake with nothing of the Bot's
between them; the terminal `transient_give_up` keeps drawing because the person
must act on it — `file`, `mcp_oauth`,
`permission` (pending native and background-spawn approvals remain actionable),
question cards, change cards, the stop card (a `system` row of kind
`stop_event`, the record of the person's own Stop press, which breaks a run like
an error row), and the live `streaming` row. No `tool` row is drawn, a
`spawn_run` launch included: a Bot's chat runs on its conductor, which
hands work to worker sessions and starts no sub-agents ("Conductor and
worker" below), so delegated work shows as those sessions in the sidebar
(the 2026-10-17 crewmate-chat decision entry). What a call offers the person
is drawn without its row: the live browser and Computer Use cards, and an MCP
App (`components/chat/crewmateLiveCards.tsx`, "Bot chat" in `mcp-apps.md`).
Runtime `notice` rows and
compaction status cards are hidden rather than removed from history. When the
filter leaves NOTHING to draw although the transcript is not empty (a patroller
that has never spoken), the pane's empty hint is the Bot's — "<name> hasn't
said anything to you yet." plus a verb-first second line pointing at where its visible work is ("See what it is working on." — neutral about whether any worker exists yet, since the tab it opens may be the empty box, and never "sessions"). That second
line is a link when the host passes `onOpenCrewWorkLog` (the Members page does:
it opens Profile on Sessions), plain text otherwise — words that read as a
destination must be one. Never the fresh-thread "Session ready" line, which
would read as lost history beside a panel counting its wakes; and the drawer's
Recent activity counts the member's *runs* (`activity_chat_count`: one entry per
session the Bot ran — a patrol wake, a cron, a sub-agent, a chat you
opened), not "chats", so it does not contradict a chat that just said the
Bot has not spoken. Not "sessions" either: the RFC's vocabulary table keeps
that word out of user copy. The composer of a Bot's chat
addresses the Bot by name ("Message <name>…"), not the product. The
composer floats over the transcript like the main chat's (the dock
layout in
[page-layout](../../../website/docs/page-layout.md#decided-the-transcript-scrolls-under-the-composer-glass)),
so the conversation scrolls under the glass. The
pinned-prompt banner (Settings → Chat → pin last prompt) is never drawn in a
Bot's chat: `ChatPane` turns the pin off when handed a `crewmate`,
whatever the setting says. The banner exists for long agent runs in the main
chat, where the question scrolls out of sight while the answer streams; a DM
with a colleague has short turns, the user's bubble is one row back, the
working indicator already reports liveness, and a second floating
card under the floating glass header read as clutter (owner decision,
2026-10-09). Ordinary chats and split panes keep it. The roster row
beside the chat quotes the same thing the chat draws: its `last_message` is
SPEECH only (`last_speech_info` on the cold read, a
`member/message` event without `preview` for a machinery row on the live path —
see [member-event-log](member-event-log.md)), so a never-spoken patroller's row
is blank rather than quoting a shell command; recency still bumps on every row.
What counts as speech is spelled twice — the user's rows plus
`isCrewmateSpeech` in `crewmateBubbles.ts`, and `is_speech_row` in
`dashboard/system_notices.py` — and `test/fixtures/crewmate_speech_rows.json`
pins the two to one verdict per row from both test suites; a new status kind is
added to the fixture first. Status written under the assistant role is not
speech on either side: the compaction and session-reload notices, a workflow
completion envelope whose header parses (under the assistant role only — the
same text pasted by the user is the user speaking), and a sub-agent completion envelope
whose header (or the gateway's `meta` facts) parses — the Slack gateway writes
that last one as `assistant` on its delivery-timeout and orphan paths. Those three are the app SDK's
`isStatusRow` (`app-sdk/protocol/statusRow.ts`), which `isCrewmateSpeech` calls and the fixture's
`status` column pins. The roster's quote itself is spelled once:
`speech_preview` (`preview_text.py`: strip markdown, redact, cap with `…`) builds
it on the cold read and on the live `member/message` event alike, so the fold
and the read agree and the read's correction (below) fires only for a stale
pre-speech-only preview. That correction is a compare-and-append: it refuses
when the roster's quote or recency moved since the read observed it, so a
message the Bot speaks while a roster read is in flight is never
overwritten by the older answer.

While a turn runs (the slot's stream or its `running` flag), the chat does not
draw the turn's progress rows either; the working indicator is a TYPING
BUBBLE — three bouncing dots in the Bot's own gray bubble (the same
`.message-bubble.crewmate-bubble` fill, corners and measure as its messages,
so a theme restyling those restyles this), the iMessage sign that a reply is
being typed — with a status caption under it naming what the Bot
is doing right now, both rendered by `CrewmateLiveActivity` in the footer
column. The chat page's ghost-pose carousel (`ChatFooter`) is NOT mounted in a
Bot chat: `ChatPane` draws one or the other, never both, so a DM reads as
a conversation and not as a loader, and only one thing moves. The dots are
decorative (`aria-hidden`); the caption is the live region. The dots are the
`TypingDots` glyph; the thread panel's "is replying" row keeps its own smaller
pulsing dots, a status row outside this surface (a maintainer ruling). The
bubble folds by height (it stays mounted) while the reply's text is actively
arriving — that streaming bubble already carries the caret, and dots under it
read as a second reply coming — and while the caption reads `stopping` or
`compacting`, when nothing is being typed (the caption then pulses, with the
footer's hourglass for compacting, so the chat still visibly works); the same quiet rule `ChatFooter`
uses (`useStreamIdle`, `STREAM_IDLE_MS`) brings it back when the model pauses
mid-stream. The slots frame's `stopping` flag is a `useSlotActivity` input
(`resolvePillActivity` folds it with `streamState === 'stopping'`), passed by
both the pill and the pane, so a Stop from another tab reads "Stopping…" on
both surfaces from the one seam — as the footer the caption replaces did. The caption's text is the DM
header identity pill's OWN reading, through the one shared hook
`useSlotActivity` (`pages/members/useSlotActivity.ts` → `resolvePillActivity`
over the slot's live status record `slotStatusDetail` and the stream state,
labelled by the shared `toolStatusLabel`; a returned call needs no flag of its
own, because `sseToolResult` moves `slotStatusDetail` to thinking when the
named call's final result arrives, for every surface that renders it), so
the header and the chat read one moment from one seam and can never disagree
on WHAT the Bot is doing — only on when the chat line says it, see the
hold below. It answers
"what is the Bot doing now": the open call's
label while the call runs (`data-activity=tool`), the indicator's own
"Thinking…" once the call has returned or the model is reasoning
(`thinking`), the pill's other phase words otherwise (`writing`, `working`,
`delegated`, and — since no footer is mounted to say them — `compacting` and
`stopping`); and the line goes with the turn. Thinking is a Bot turn's
longest phase, so the thinking line does not stay the bare word: after its
first second it adds how long the Bot has been thinking, in whole seconds,
and from the first reasoning text the newest paragraph of its reasoning
since its last tool call (`components/chat/liveThought.ts`:
`currentThinking` reads the slot's live `thinking` rows, which this chat never
draws, back to that call, to the running turn's start, or to where the turn
before it ended (its reply, an error card or a stop card), and `thoughtLine`
cuts the paragraph to one line). The reasoning text follows the main chat's
show-or-fold setting for reasoning, Settings → Chat → Show Thinking Inline
(stored inverted as `collapseAllSteps`, read live through `useChatSetting`),
which folds a finished turn's reasoning rows away while it is off. With it
off, the default, the thinking line is "Thinking…" and the count, with no
reasoning text, although the main chat's live reasoning row keeps its
one-line tail either way. The text is masked as the status line masks a tool's
purpose (`sanitizeLlmOutput`, before the cut), whatever the owner's
credential-redaction setting is. That setting is off by default
(`DEFAULT_REDACTION_ENABLED` in `security/redaction_switch.py`) and decides
what redacts the reasoning on its way to the tab. With it on, the turn's own
stream redactor (`_thinkred` beside `_wsred` in
`dashboard/chat_turn/turn_entry.py`) redacts every reasoning frame for every
reader. With it off, that redactor stands down inside the chat turn's output
seam (`output_seam(CHAT)` in `dashboard/chat_runner.py`), so the owner's tab
gets the reasoning as written. A reader who is not the owner gets each
`chat_thinking` slice through the per-socket streaming redactor in
`dashboard/redaction_audience.py` (`for_socket`, `_streamed_frame`), which
runs only while the setting is off. Once the setting is on, a stream that
began while it was off stays on that redactor until the slot's `chat_done`. A
URL stays as written and is never a link. After a tool step the caption keeps
that step, marked done with a check, and the thinking line follows it on the
same row, so the reader sees what the Bot last said it was doing and what it
is thinking about now. The count and the thought are not announced
(`aria-live="off"`): the live region announces each step once. The chat line, and only the chat line, HOLDS each reading
(`components/chat/useHeldActivity.ts`): a tool call often returns in
tens of milliseconds, so painting the raw reading made titles flash past a
line that mostly said "Thinking…". Every step stays at least 600ms
(`HOLD_STEP_MS`); a tool step stays at least 2s (`HOLD_PREAMBLE_MS`) from
when it appeared before another step replaces it: a preamble is five to ten
words, read at about four words a second, and a longer hold makes a burst of
calls lag further behind the Bot. The thinking after a step replaces nothing
(the step stays before it), so it shows the moment the call returns and its
reasoning is never held back. When a hold ends the newest reading wins,
except that a tool which started and finished inside a hold still gets its
turn, as the step the thinking line follows (the line names the newest
step, never an older one); `stopping` and `compacting` — the user's own actions — swap at
once; a pending swap is dropped when a newer reading arrives or the line
unmounts. The hold is display timing only: the slot's status record and the
header pill (which reads `useSlotActivity` directly) are not delayed, so for
up to 2s the pill can name the next call while the chat line still shows
the step before it. The held step belongs to one Bot: the Members
page rebinds ONE `ChatPane` to the newly picked Bot without remounting
it, so `ChatPane` keys the indicator by slot and a rebind starts from that
Bot's own reading, never from the previous one's held step. The caption
has no spinner of its own — the dots above it carry the motion; a second
spinner read as a second "working" sign. The indicator is a status, not a
transcript row, for a reason that is part of the contract: the caption is one
fixed-height row (`h-5`, truncating), mounted for the WHOLE live turn and
never blank, whose text changes — so nothing moves while
the Bot works. Transcript rows mounting and unmounting above the
indicator hopped it by a row on every step, and the "hasn't said anything yet"
hint stays hidden while the Bot is live for the same reason. The one step
that never names itself in the chat line, even in flight, is the
`nothing_to_do` call (the line reads "Thinking…"): matched inside
the hook on the tool log entry's trusted identity (`tool_name` +
`mcp_server`, the `QUIET_END_*` constants `store/chat/selectors.ts` defines,
imported through the `store/chatSlice` facade), never on its title — the
quiet end has to look quiet from its first frame, applied or refused, and
since the header pill reads the same hook it reads "Thinking…" there too: one
reading, no fork. The chat line shows the tool label in full (`fullText`,
CSS-truncated, carried as `title`) where the pill clamps it to 40 chars.

While work runs, the conversation keeps the typing bubble and its status line
above, but draws no subagent progress bars or completion cards. Questions, errors, authentication requests and native/spawn approvals
remain visible and actionable. The header and task detail surfaces keep their
existing state sources; this is a conversation-only presentation rule, not a
change to execution or history. A queued message is drawn as the person's own
bubble WHERE IT WAS SENT, with no queue card and no interrupt control: the
order is strictly chronological, iMessage's rule, so a reply (even one to an
earlier message) that arrives after it draws below it, and it never moves to
the bottom. `withQueuedAsBubbles` draws the slot's queued rows in place from the
store order. The person's own send is one stable bubble from Send to drain: a
queued receipt keeps the optimistic bubble (`ChatPane` does not drop it), the
`queue_push` replaces that bubble in place -- same index, same `ts`, the
bubble's ts kept as `meta.clientTs`, marked `responsiveSend` (`appendCorrelatedQueue`)
-- a refresh that still lists the entry leaves it there (`hydrateQueuedBubbles`),
and the drain rebuilds the user row at that same index with the same `ts` and
key (`removeQueuedMessage`), so the row is never removed and redrawn (the
flash) and never re-keyed. Only these Bot sends drain in place; any other
drained entry is its turn's opener and still lands at the end. The transcript
keeps the same order: a send that waits behind a live turn
(`responsive_chat.write_row_at_send`) cuts that turn's running text segment
(not marked interrupted, the reply goes on) and writes the person's user row at
send time, and the drain reuses that row (`reusable_row`) instead of writing
one after the whole reply -- so the turn-end reconcile and a reload read the
order the chat drew live. The drain writes the time that turn begins on the row
(`stamp_turn_began`, `meta.queuedTurnBeganAt`), since the order of the rows does not
say which reply answers it. The send also records the row's durable position, so
a row the capped live window evicts during a long reply is still reused (it is
already in the transcript) instead of being written a second time. Its echo takes the queued bubble's place and key
(`reconcileOptimisticEcho`). No row is written for a send that starts its turn
at once, or while a stop is settling the slot. While a send's cancel claim is in
flight its row waits, and so does the row of any send that arrives during it;
both are written in send order once the claim settles, so a burst never lands
above the message that preceded it. A queued send whose row is already written
is part of the conversation, so the queue-edit and queue-cancel routes refuse it
(409 `queue_item_already_sent`) rather than leave the old row and add a second one
at the drain, or leave the row and hand the text back to be sent twice. Sessions
keeps the queue card, whose cancel still works for any send not yet written.

The typing bubble also shows from the moment the person sends, before the
turn that will answer is running (a queued send, or an interrupt-and-requeue,
starts that turn seconds later): `awaitingCrewmateReply` holds while the
pane's newest send still has its row (sent, queued or drained), its delivery
is not in doubt (`deliveryUnconfirmed`), and nothing after it has answered --
no assistant row (speech or the say-nothing row of a quiet end), error, stop
card, pending approval or change card. A pending link of the transient-5xx
ladder (`isPendingTransientNotice`) is not an answer: its card is hidden in a
Bot's chat and the turn is already re-queued, so the bubble holds until
the retried turn answers or the ladder's give-up row lands. A refused send's
bubble is gone, so it waits on nothing. A live turn that ends while the send
is not parked in the queue ends the wait too (the turn that answers it wrote no row); a turn that
ends while the send is still queued is the one before it. So does a slots
frame, while the slot is not live, naming a different turn than the one
current at Send (`turn`, or `turn_gen` after a gateway restart): the answering
turn began and ended between two coalesced frames. Until the answering
turn is live the caption reads the pill's `working` phase, never the slot's
stale status record from the last turn.

The composer reads the same wait as busy (`ChatPane`'s `composerBusy`), so
from the Send it shows Stop while empty, not the idle Send, and Resume is
withheld in both places (`useChatPaneContinue`'s `sendPending`). The DM is
never the store's active slot, so the store holds no pending-turn mark for it
the way ChatPage's `startLocalTurn` does; without the wait, the person's own
row, confirmed and unanswered, reads as an interrupted turn until a frame
shows the slot running.

The Bot `ChatPane` sends `responsive: true` on its normal Send request.
Submitting a native question's answer while its turn runs additionally carries
`steer: true`: the existing answer route, not a visible steer control. Idle
native/stateless answers start a next turn; blocking MCP asks keep their answer
endpoint and approval futures are untouched. The gateway validates the owner and the real member DM before
prioritising it; it uses the same session, queue and cooperative cancel contracts,
not a decision model or a fork. Both that path and a validated explicit human
steer receive reply-first/delegate-heavy-work principles as prompt context, not
as displayed or persisted user text. Pending approvals/questions can defer the
response rather than being silently rejected. An initial idle-admitted work turn
remains interruptible; a send to a running turn is steered in first and cancels
that turn only when the steer is still unconsumed after a 3-second grace, so a
tool call that finishes in time is not thrown away. A harness without steer
support, or a steer the backend refuses, queues the send and cancels at once:
the grace waits on a steer, and there is none. The priority answer admitted behind active work is protected
so a burst never cancels that answer: a later send is steered into it when the
backend accepts a steer, and otherwise waits. Several sends waiting behind one
turn drain together as one turn (`responsive_chat.dequeue_waiting_run`), whatever
`dashboard.merge_queued_messages` says: each keeps the row it was given where it
was sent, the turn anchors on the last of them, and the run stops at an
attachment, a possibly-delivered steer or a send with no written row. The prompt
principles ask for one reply to a burst that adds only what is new. A Bot chat
draws a requeued steer's queue entry as no second bubble: its send already has
its row. Cancellation is
not proof a tool or external side effect stopped. The full scheduling and recovery contract is in
[session](session.md#responsive-human-sends-in-a-bot-dm). Ordinary Sessions
and the reply-thread panel's separate reply endpoint retain their behavior.

How it is drawn: the Bot's messages form **runs**. A message carries NO
author line — no avatar, no name, no time row — and no avatar gutter: the chat
is a 1:1 thread with one speaker besides the user, and the DM header's identity
chip already names that speaker, so a per-run author line would be redundant; for assistive tech each message row is a `group`
labelled with the Bot's name, which draws nothing. Time is a centred line
between messages instead (`components/chat/CrewmateTimeDivider.tsx`): it sits
above a Bot or user message that comes `TIME_BREAK_MS` (5 minutes) or more
after the nearest timed Bot or user message above it (an error, stop or
browser card does not count), or on another day, so a run of quick
messages shows its time once; Settings → Chat → Show Timestamps off draws no
line, and neither bubble's hover row carries a time (#48329). A Bot reply's
action row sits to the right of its bubble, bottom-aligned, from the `sm` width
up (`AssistantMessage`'s `actionsBeside`); narrower it stays under the bubble.
Every other chat surface keeps its per-message time and its row under the
bubble. Every message is its
own FILLED gray bubble (`.crewmate-bubble`, no border, `w-fit max-w-full`) in
the full text column, left-aligned; like the user's bubble it fits its content,
so a short reply hugs its text and a long paragraph, a wide table or a long code
block grows to that column and stops there. The transcript row clamps the column
to `--mc-content-width`, so Settings → Chat → Content Width sets the bubble's
maximum width as it sets the user's bubble's (#30200). In the phone layout the
column fills the pane whatever that setting says, and the page row adds no right
inset of its own there, so the bubbles and the composer sit at the 16px page
gutter on both sides (website/docs/page-layout.md). A view the reader
switches (the raw markdown, a card's Raw view) or a card they open in place may
change the width, as content that needs more room does. A bubble holding a
block marked `data-fills-bubble` (a widget frame or its placeholder, a mermaid
or excalidraw diagram or its streaming placeholder, a PlantUML block, a link
preview card or the link paragraph it replaces while loading, an outermost
raw `<svg>` with a percentage width, or with a viewBox, no width and no height
or a percentage one, a `[GRILL:]` card, a warm brief's waiting cards; a nested
`<svg>`, KaTeX's own and any `data-fills-bubble` the message's own HTML
carries are never marked) spans the column, and a Bot's change card or guide
offer takes the same width (the reply-thread panel
has no Content Width clamp, so its Bot column holds a 72ch reading measure at
the bubble's 13px, and a long thread reply stops there); the user's bubble
opposite is filled with the theme
ACCENT (`bg-accent` / `text-accent-fg`, the `tone="accent"` variant of
`UserMessage`), the iMessage pairing, so colour tells the two
speakers apart before alignment does. The `user` entry that carries the tone is
emitted by `createTranscriptRenderers` whenever the host passes `crewmate` (or
asks to hide the steer badge). The Bot surface hides the Steered chip
and ordinary interruption markings; user messages remain plain accent bubbles.
The transcript retains its delivery metadata for identity and recovery. `--bg-hover` is the gray because
`--bg-elevated` and `--card` equal the page background in kiro-light,
highcontrast-light and everforest-light (the bubble would vanish), while
`--bg-hover` sits above the page in every shipped theme; in forced-colors mode
the gray bubble draws a border instead. The `.crewmate-bubble` rule in
`website/src/styles/chat-transcript.css` also scopes the surface tokens the reply's contents paint with
(`--bg-hover`, `--bg-elevated`, `--card`) one step off the fill for its subtree
— kiro-light's inline-code patch IS `var(--bg-hover)`, and so is every
`hover:bg-bg-hover` control, so on the bare fill they would vanish; kiro-dark's
literal code patch gets the same step by one scoped rule. Inside the accent bubble the
`user-bubble-accent` hook in `website/src/styles/chat-transcript.css` REDEFINES the theme tokens for the
subtree (`--text`, `--muted`, `--accent`, `--border`, the `--bg*` surfaces, …)
as values derived from `--accent-fg` — text and strokes as `--accent-fg` mixes,
surfaces as translucent black so a patch darkens the fill rather than pulling
it toward the text colour — so everything the message renders (inline code,
link pills, the sent quote card, whatever is added later) inherits readable
colours with no per-element rule; the fill itself reads `--bubble-accent`,
snapshotted from the outer accent on the bubble's parent. Links keep a link
signal (an underline) once their colour is the body colour. The single-chat
page's user bubble is untouched.
Consecutive bubbles read as one speaker through their grouped corners alone.
Corner rule on
the run's (left) side:
single = all corners full; first = bottom-left small; middle = top-left and
bottom-left small; last = top-left small; right corners always full. A run is
ONE TURN's bubbles (RFC screen 05): it breaks on a user message, on any row the
user sees between two messages (an error, a pending approval), and at a turn
boundary the unfiltered transcript still carries — a patrol wake, a cron or
sub-agent envelope between two replies — which `crewmateRunPosition` reads off
the unfiltered rows the `crewmateTranscript` getter the pane hands its renderer
returns; there is no time rule. A
turn's own machinery (tool rows, thinking, the wire-only `done`), a resolved
approval or a state-only row between two messages does not split the run, and a
streaming row continues it. A change card (`role: 'card'`) is the Bot's own
message and a member of the run: it is drawn inside `CrewmateMessage` at the
reply's width, so a card that opens the run carries the author line and a card
after an acknowledgement continues it, and the turn keeps one avatar. The
bubble is the ordinary `AssistantMessage` (markdown, `[OPTIONS:]` chips) with
the bubble surface passed in as `bubbleClassName`; the SDK's footer rule
(`renderAssistantBubble`) is shared, not copied, with two host overrides: the
run's last bubble (`single` / `end`) always carries the footer and its hover
actions — the SDK's own rule would withhold it when the next drawn row is
another reply, but in this chat a run only ends on a boundary the user sees,
so the run end IS the turn end — and the "Steered" chip never draws
(`suppressSteerAck: true`): delivery mechanics stay outside the conversation,
including a `[STEERING …]` acknowledgement from an explicit steer; the marker is still
stripped from the prose, and the main chat keeps its chip with the SDK's own
policy-block rule. The "N files changed" chips never draw either
(`hideFileChanges: true`): the mate's own writes (notes, scripts, its page)
are not file work the user reviews in this chat. `meta.file_changes` is still
recorded, and the main chat and worker sessions keep their chips. The UNFILTERED transcript the pane hands over as the
`crewmateTranscript` getter is read for the run position only; the getter is
called on every row render, so the renderer set keeps its identity while a
reply streams. User messages keep
their existing rendering apart from the accent fill above. The run position is exported
(`crewmateRunPosition`) for a reply-thread footer to reuse; no DOM attribute is
stamped until that reader exists. The reply thread's own panel
(`pages/members/ThreadPanel`, see history.md) is that reader: it draws the
Bot's replies on the same `crewmateRunPosition` / `crewmateBubbleClass`
rule; the user's replies are always singles.

**Session links resolve.** A Bot's prose names sessions constantly — the
worker it dispatched, the session it is answering about — as a `/chat?sid=…`
link, a bare slot key, or a short name (`chat-1380`). In this chat those behave
exactly as they do on the single-chat page: a plain click switches to that
session, a key chip is an affordance, and an unresolvable one stays muted text
with its href intact. A key of another shape, such as a cron-born session's
title-derived key (`_nightly-report-…`, possibly ending in `...`), resolves only
as the exact key of an OPEN session (`rosterKeyFrom`); a `chat-…` span never
takes that path, so a short name keeps its write-time pin and ambiguity refusal,
and a closed session of another shape is not probed. There is no second resolver — the
markdown renderer's own `SessionActionCtx` does the work on both surfaces, and it
gates on (`onSessionOpen` AND `sessions`), so what changed is only who supplies
them. `ChatPane` takes the triple as optional props and hands it to
`createTranscriptRenderers`, which spreads it across every row it draws: the
Bot bubble (through `renderAssistantBubble`'s host options, with the row's
`ts` so the short form can refuse a slot minted after the text naming it), the
Bot / steer-only user row (through `renderUserContent`), and the sub-agent / workflow
completion cards. A pane host that passes none of it — a side chat, an embedded
chat — renders those links plainly, as before.

What the Members page supplies is deliberate on all three counts. `sessions` is
built by `utils/sessionRoster.sessionTitleRoster` from the WS `slots` frame the
page already subscribes to, narrowed to the slots the DESTINATION can render
(`isChatPageSurface`) — the same builder `ChatPage` uses for its own roster,
because a chip offered here navigates there, and two copies of "which slots may
chip" is how the affordance and the destination drift apart. It is WITHHELD, not
emptied, until the socket is up and a real slots snapshot has arrived: absent
means "this surface does not know which sessions exist", which leaves the link
plain rather than live-looking and dead. `activeSession` is the DM's own slot
key, so a link naming the thread you are reading is inert. And `onSessionOpen`
navigates to `/chat?sid=…` — the same primitive the drawer's Driving-sessions
rows use — because a foreign slot belongs to the chat page with its sidebar,
history paging and composer; the DM never hosts one in its own pane.

**File and artifact links open in the member's side panel.** A Bot's
reply names what it made — a backticked path, a `/artifacts/<slug>` link — and
both open the way they do on the single-chat page: in the side panel docked to
this page, as a Files document tab or an Artifacts document tab against the DM
slot (`usePanelDocumentActions`, the chat page's own implementation, bound to
`confirmedSlot`; in overlay mode the panel reveals itself after the open). The
pane never resolves either itself: `ChatPane` takes `onFileOpen` and
`onArtifactOpen` as optional props and hands them to
`ChatMessageList`, whose per-row `MessageRenderContext` carries them to every
assistant row — the SDK default and the Bot bubble both go through
`renderAssistantBubble`, which passes them to `AssistantMessage` and so to the
markdown renderer. Capability by omission on both: a host that passes nothing
gets the renderer's own fallback — a path chip asks the OS to reveal the file,
an artifact link stays a plain `target="_blank"` anchor to the standalone view
— which is right for a side chat or an embedded chat and was wrong for the DM,
where the artifact a Bot just made opened in another browser tab, or
nowhere at all when the shell swallows the popup. The split-view pane still passes neither,
because its dock is `activeSlot`-keyed while pane focus
is not.

**A document in the member's side panel takes inline comments.** The side
panel owner (`useMembersPageSidePanel`) hands the panel `onSubmitComments` and
`connected`, as the chat page does, so a markdown file tab offers the selection
comment composer and the comment list, and an artifact tab its submit-to-chat
bar. The send lives in `useMemberDocumentComments`
(`website/src/hooks/`): Submit sends the batch the panel formats into the DM
through the chat-core transport (`sendTurn`), carrying the composer's busy-send
decision for that slot (`slotBusySteer`).
The target is `confirmedSlot`, read at the press: the slot the document
actions stamp every tab with, on a strip bucketed per member, so a batch
reaches only the Bot the panel belongs to. While the thread is
unconfirmed the panel withholds its document tabs with the other slot-bound
views, so Submit is not on screen, and `submitComments` sends nothing without
a confirmed slot. The page draws no optimistic row for the batch. Every
outcome shows feedback outside the DM transcript -- the Bot's DM stays
messages-only per `docs/decisions/2026-10-09-crewmate-chat-draws-messages-only.md`.
A failure goes through `showActionError` (an ErrorNotice banner above the
thread; in overlay placement it also closes the overlay, which would otherwise
cover the notice) and leaves the comments pending. `refused` names the
Bot, says the comments are still in the document and to send them again
(the server's reason is logged, never surfaced). `response-late` and
`transport-error` both show a delivery-unconfirmed notice that gives the rule
for the retry: send the comments again if they are not in the conversation
within a minute, because sending again sooner repeats comments that did arrive
(a minute is the bound the chat page gives for an unconfirmed message). Each
notice has two variants, picked by where the page placed the panel. Beside the
thread they say to send the comments again from the document, which is already
on screen. In overlay placement the failure has just closed the panel, so they
say to reopen the side panel and send them again. No variant names a button,
since the retry control is Submit All on a file tab and Submit on an artifact
tab. A delivered outcome sets the hook's status line (neutral text, drawn by
the thread column with `role=status`, auto-dismisses after 5 s), clears the
comments and clears any earlier failure notice. `dispatched`, `queued` and `unknown` (a 2xx whose body
could not be read, so the server took the request) all show "N comments sent".

## Conductor and worker

**No switch.** Every Bot runs this way. A new Bot gets its own file
when it is created, and every existing one is moved at startup by the migration
below, one way: nothing moves a Bot back.

A Bot whose binding owns its own file (`kiro_agent` names a spec found in
`~/.kiro/mates/agents/` and NOT in `~/.kiro/agents/`;
`mate_worker.is_mate_owned_agent`, an in-memory set
`refresh_materialized_agents` publishes beside the agent snapshot) is two
source-defined agents plus that file. Every creation path writes the file
through one writer, `mate_config.write_mate_spec` (`src/kiro_crew/mate_config.py`,
application code: it and every Bot module read agent specs and the MCP
switch-off through `agent_sdk.agent_specs`, never `kiro_crew.acp`, so the
agent-SDK boundary gate holds none of them), which adds it to that
set in the same call (`loader.publish_mate_agents`): the create route and the
`agent create` command share the copy-and-repoint `mate_config.adopt_own_file`,
and the startup migration (which also gives the first Bot its file) writes
through it too. The file is `~/.kiro/mates/agents/<id>.json`
(`mate_config.mate_config_path`), except for an id that, less any leading `_`,
starts with a Windows device name (`constants.WINDOWS_DEVICE_STEMS` before the
first dot, any case: `CON`, `NUL`, `COM1`...). Windows opens the device for
such a name in every folder, so a Bot called `Nul` could not be created there
(`409 bot_config_unwritable`); its file takes one more leading `_` (`Nul` is
`_Nul.json`, `_nul` is `__nul.json`). The rule is the same on every platform,
so a Bot folder copied between machines keeps working, and no two ids share a
file; a file an earlier build wrote under the bare device name (possible off
Windows only) keeps that name while it exists. A reader that resolves a Bot by
its id finds the file through `mate_config_path` or by the `name` the file
declares (the KAS projection, the worker merge). A reader that lists the folder
maps each file name back to its id (`mate_config.mate_id_of_file`: the overlay
pass, the platform-server repair) and skips an escaped name while a bare file
holds its id (`test/test_mate_file_device_names.py`). Instances with separate
data homes can share one Kiro home, so the writer records which data home wrote
each file (`~/.kiro/mates/owners.json`) and never replaces one another instance
wrote. The owner check and both writes
run under one cross-process lock (`mates/owners.lock`), so two instances
writing one name at once cannot both pass the check
(`test/test_mate_owned_config.py`). A file with no entry at all was written
before the record existed. The first owner check records it for this data home,
once and under the same lock, when this instance's `config.json` binds it
(`agents[<id>]` has a `member_id` and `kiro_agent` is `<id>`); a file no binding
names, or one checked while the config cannot be read, stays unowned
(`mate_config.crewmate_file_on_record`, `test/test_mate_owner_record_backfill.py`). So a Bot's first chat, the goal-setup turn included, is
already on the conductor. A name the set does not know at all (a file another
process wrote) is rescanned before the answer off the loop. On the loop a rescan
is scheduled and the answer is two file stats, never a directory scan
(`mate_worker._mate_file_on_disk`): mate-owned when the Bot's file
(`mate_config.mate_config_path(<name>)`) is a regular file and
`~/.kiro/agents/<name>.json` is not (on Windows the user-level `Nul.json` stats as the NUL
device, which is no file), so a Bot created a moment ago chats on the
conductor, never on its own file, and a user-level agent of that name stays
itself. A `member` record whose `template_id` names the Bot's
own file is read as the conductor (`mate_worker.member_chat_template`) by the
chat, the hand-off (`_dispatching_crewmate`) and `is_conductor_execution` alike
(`test/test_mate_conductor_every_create_path.py`). With the config at hand, the
chat and `is_conductor_execution` also read the member's CURRENT bound
`kiro_agent` (`mate_worker.member_record_template`): when that binding owns a
Bot file the record is the conductor, whatever older `template_id` it kept
(the pre-conductor `kirocrew-conductor`), with no record rewritten. Any other
member keeps the template its record names, so a shared-agent Bot's thread
runs the agent it recorded. A `template` record (a worker included) stays exact
(`test/test_mate_chat_agent_resolution.py`). A chat that keeps its record's
agent after its Bot was set to another one says so, once per chat and per new
agent (`dashboard/member_rebind_notice.py`): when a turn reuses a `member`
record and a new chat with that member would run another agent
(`member_template_id`), the turn appends a `notice` row (`meta.kind`
`member_rebind`, token `member_rebind_kept_agent` with `notice_args` `bot`,
`agent` and `recorded`, which the dashboard words in the user's language)
naming the Bot, the agent a new chat runs and the agent this chat keeps, and in
the Bot's own thread, whose chat draws no `notice` row, the flush after that
turn runs one hidden turn in which the Bot tells its user
(`mate_thread_wakes.offer_rebind_notice`, prompt `rebind_notice`, envelope
`[Agent change]`). Both agents are read in the thread hop that resolves the
record (`ResolvedBindings.new_chat_agent`), so a turn whose chat runs what a new
chat would does no more work for this. The agent told is kept on the session's
metadata line (`member_rebind_notice`) by compare-and-set, so a Reload, a resume
or a restart does not repeat it and a later rebind is told again; the record is
not rewritten (`test/test_member_rebind_notice.py`). In the Bot's own thread
the mark is set before the hidden turn, which is held in memory only: a restart
before it runs, or a hidden turn that fails, leaves that user untold. The three
parts:

- **The conductor**, `kirocrew-mate-conductor`, is what its own chat runs on.
  `mate_worker.member_chat_agent` maps the binding to it, and it is the one rule
  `member_template_id` and both member arms of `resolve_agent_bindings` read, so
  a Bot's execution record carries `template_id` `kirocrew-mate-conductor`
  and nothing from the file reaches the chat. A binding on a shared template
  runs that template, as before. **The conductor only dispatches**: its
  hand-off is a worker session (`session_create`, `session_send`,
  `session_read_message`), never a sub-agent. Its spec lists the sub-agent
  tools (`spawn_run`, `spawn_sub_agents`, `spawn_continue`, `spawn_steer`,
  `spawn_status`, `spawn_release`, `spawn_list`, `spawn_stop`, and `task_run` and
  `workflow_run`, which start work of their own;
  `mate_worker.MATE_CONDUCTOR_EXCLUDED_TOOLS`) in `excludedTools`, which both
  engines subtract from the session's tool list, and the `kas_subagents`
  preview never mounts KAS's own sub-agent tool on it, in any session
  (`kas_engine_subagents.hands_work_to_sessions`, which leaves out every
  conductor `crew_mode.conductor_agents` names too). Every other built-in stays,
  `execute_bash`, `fs_write` and `code` included (RFC amendment 2026-10-23): a
  quick command or a small edit it does itself, longer work goes to a worker.
  Only a session with a member key, the Bot's own thread, can get the session
  tools for that hand-off (`acp_runtime_start._member_session_key` also needs an
  `ACP_BACKENDS_MEMBER_DISPATCH` backend), and, when the owner set
  `worker_conducts`, a worker that thread opened ("A Bot's worker conducts only
  when its owner says so" below). Any other conductor session (the
  agent picker, a chat folder's `default_agent`, an agent channel, a Slack
  channel bound to the Bot) has no dispatch mount, so its sub-agent span
  resolves to the not-own-thread Delegation text
  (`sections._CONDUCTOR_ELSEWHERE_DELEGATION`, picked by `is_member_session_key`
  in `_resolve_agent_prompt`): no worker and no session tools, do the work in
  the chat, added abilities are not available there, and mention the Bot's own
  thread only as an option. A member key
  keeps `_CONDUCTOR_DELEGATION`, which points at `[HOW YOU WORK]` and
  `[CREW MEMBER OPERATING MODE]` (`test/test_context_subagent_block.py`).
  Its tool set is fixed by the
  gateway, whatever servers the user has: `mcpServers` keeps only the platform
  servers Crew launches (`mate_worker.conductor_mcp_servers`, the keys of
  `agent._MANAGED_MCP_SERVERS`), `includeMcpJson` is off, and no `tools` or
  `allowedTools` ref to any other server survives, so the user's own servers
  reach the Bot's worker only, through its file. On top of that filter
  it mounts the work ledger, `kirocrew-work`, which `build_agent_config()`
  skips as an `opt_in` server (`service_agents._mount_work_ledger`, the entry
  built by `managed_mcp._managed_opt_in_entry("mcp-work")` so it keeps
  `"type": "registry"` and the `KIROCREW_HOME` pin): `@kirocrew-work` in
  `tools` and the ledger conductor's grants
  (`agent._LEDGER_CONDUCTOR_WORK_GRANTS`, `work_ledger_read` /
  `work_ledger_record` among them) in `allowedTools`, through the governance
  ceiling, so a withheld verb stays mounted and prompts. Every Bot gets
  it (`test/test_mate_work_ledger_mount.py`). Computer use
  (`@kirocrew-computer`) and the browser tool stay, and so does `cron_add`,
  scripted jobs included. A Bot's
  scheduled AGENT turn does not run on the conductor at all: at every fire,
  `mate_worker.cron_worker_execution` turns the job's captured `member`
  selection into the worker's record shape (a `template` selection on
  `kirocrew-mate-worker`; member, store, memory mode and app kept) for a
  Bot whose binding owns its file, or claims it (`kiro_agent` is its own
  alias) while the file is absent and the Bot owner record names it for
  this data home (`mate_config.crewmate_file_on_record`, written with every Bot file and never pruned;
  `_claimed_crewmate_file`). A self-named binding to an installed, workspace or
  built-in agent was never on that record and keeps the member route. So does a
  Bot whose name a user-level spec in `~/.kiro/agents/` also declares, file
  present or not: its chats run on that spec (`member_chat_agent`), so its
  scheduled turn runs there too instead of on a worker that refuses the
  shadowed file. Only a spec that parses and declares that name counts: a
  same-stem file naming another agent, or one that does not parse, leaves the
  turn on the worker, which refuses it. Read from
  the gateway's live config, and
  `cron_fire._resolve_cron_agent` dispatches the worker in the Bot's
  workspace with no crew alias, as a hand-off opens it. An app's turn for one of its own Bots
  (`ctx.members.run`, [app-kit-platform](app-kit-platform.md) §54) runs on the
  worker the same way (`cron_worker_execution`, the app named on the record, in the
  Bot's workspace folder), starting on the model and effort a hand-off to that worker
  takes (`worker_session_defaults`; a model the harness refuses runs on the default), on a
  session of the app's own keyed under the Bot's thread
  (`members.member_app_turn_session_key`,
  `dashboard:member-<id>.memory-<store>.app-<app>`). That key is not the thread:
  `is_member_session_key` answers False for it, so it gets no session control, crew
  panel or member route, and the worker spec built for it
  (`mate_worker.worker_session_spec`, `mate_worker_app_turns`) mutes `kirocrew-cron`
  and switches off the `kirocrew-core` tools that start or wake other work. The crew
  delete's thread teardown still ends it, past the thread key's `.memory-` boundary. The job keeps its
  `cron:` key and principal, so the worker projection reads that Bot's kit
  (`worker_session_spec`) and the backend selection routes it to the Bot's
  backend. A 1.0 job (`template_id` `kirocrew` with the member id) takes the
  same path; the record its stable key holds is rewritten once by
  `cron_service.identity.rebind_cron_session_template`, compare-and-set, with no
  data migration. A deleted own file fails closed: the worker refuses the turn
  (`WorkerKitUnreadable`) instead of the conductor running it without the
  Bot's limits. A Bot still on a shared template, a non-crewmate job and
  a declared `agent_sequence` dispatch as before (`test_cron_crewmate_worker.py`).
  When the result CHANGED (the cron's `last_posted_hash` dedupe), the cron
  session reports to the Bot's thread as one of its workers
  (`mate_thread_wakes.note_cron_result`), recognised only on attested state:
  the job's own `cron:` key, a capture naming `job.member_id`, a turn on that
  Bot's worker (`test_cron_crewmate_report.py`). A run that ends quietly, as a
  worker's quiet turn does, reports nothing and leaves a pending report as it
  was: its turn completed `nothing_to_do` (named by the call's identity through
  `person_only_directive_refuser`'s `completed` set) and wrote no reply, with no
  early stop, refused directive or refused or unresolved call for its result to
  name (`cron_verdict._cron_quiet_end`, both the single-agent and the sequence
  site, the sequence on its last agent's turn; `test_cron_quiet_end_report.py`).
  Every other leg of the run's delivery is unchanged. Its report carries the
  worker report's unusable-server line, read from the cron session's own MCP
  report at delivery (`mate_thread_wakes.provider_mcp_payload`).
  The job is one worker whatever its session keys: a stateless job's runs
  (`cron:<id>:<run>`) replace one pending report under `cron:<id>`, as a
  persistent job's do, and the report names the newest run's key.
  Its built-in tools are the default template's (the shell, the file writer and
  `code` included): it may run a quick command or make a small edit itself, and
  hands longer work to the worker. Its own notes go through `save_notes`. The spawn admission gate
  refuses any spawn whose parent template is the conductor
  (`agent_policy.conductor_spawn_refusal`, checked first in
  `_vet_parent_available_agents`, so `spawn_run`, `spawn_sub_agents` and the
  durable pump's re-check refuse it alike, `agent_not_available`, pointing at
  `session_create`). A scheduled turn of a cron made in the Bot's thread is not
  that parent, though its capture names the conductor: the turn runs on the
  worker, and `POST /api/spawn`, which reads the capture, judges its spawn as
  that worker. `agent_policy.with_cron_dispatched_policy` takes the worker
  record the fire wrote under the job's key (same member, store, mode and app)
  as the agent that runs, for a capture on the conductor: the worker's
  `availableAgents` applies, the conductor's refusal does not, and an
  agent-less child takes the worker's record shape
  (`test_cron_spawn_dispatched_template.py`). The goal-setup nudge (`goal_setup.kickoff_prompt`) and the
  member working protocol (`context_assembly.member._MEMBER_HOW_YOU_WORK_COMMON`)
  hand research and long work to a worker session for the same reason, and
  they, the operating-mode block (`operating_mode_block`) and the heartbeat
  prompt all dispatch and END the turn rather than waiting or polling: without
  the ledger the worker's report wakes the thread, and no monitor loop is
  armed. **Ledger-tracked work is the one exception**, and only where the
  conductor's chat spec mounts `kirocrew-work` with `work_ledger_record`
  selected (`member_mate_tools.binding_ledger_off_reason` answers `""`). A
  governance ceiling that withholds the verb does not change that: the verb
  stays mounted and asks for approval when called. The mate conductor and
  worker installers mount their own `kirocrew-work` entry and never carry the
  default template's `disabled`, `disabledTools` or an `excludedTools` entry
  naming it, as conductor mode does (decision 2026-11-15). Where the chat's
  spec reads but does not mount the ledger, or cannot be read, the tracking
  sentence is followed by one line naming why tracking is off
  (`conductor.tracking_off_config`, `conductor.tracking_off_unreadable`), which
  the Bot says to the user when asked to track or hand off work. Where the ledger is mounted, the tracking sentence
  names `work_ledger_record` / `work_ledger_read` (`conductor.tracking_ledger`
  in place of `conductor.tracking`), and the operating-mode block appends
  `conductor.patrol`. A turn whose operating-mode block is withheld
  (`member_gates._member_dispatch_held`: this session lacks the `session_*`
  mount, or the backend cannot mount it) keeps `conductor.tracking`: it has no
  worker to hand a task to. There every task the Bot hands to a worker is tracked, a
  single task too, as on the conductor in conductor mode, and so is work the user asked
  to track; the tracking sentence says the same, and the goal-setup nudge
  (`goal_setup.kickoff_step2_ledger`) and the heartbeat hand-off
  (`goal_reminder._HEARTBEAT_WORKERS_LEDGER`) track their worker as an item too
  (`member_mate_tools.member_has_ledger_tools`). It opens by sending the Bot to the
  `goal-conductor` skill before planning such work, and to follow it for
  dispatch, patrol, verdicts and worker debate, as the conductor's own charter
  does. Then: record the goal for work with more than one item (a single task
  records none), then per item
  `work_ledger_record action=create`, `session_create`, `work_ledger_record
  action=bind`, `session_send`, binding before the seed. It also teaches the
  patrol: a self-armed `monitor_start`, only when the bind reply's `patrol=` is
  not `armed` or `existing (active-work-ledger)`, with `watch="work-ledger"`,
  `gate` left at its default (never `gate:false`), and no `interval_secs`,
  `max_cycles` or `max_runtime_secs` (a work-ledger patrol takes none from the
  model and runs every 300 s), and, when every item is terminal and nothing is
  queued, or the user says stop, ONE final
  report to the user before `autonudge_stop` in a later step. Those
  rules, and the verdict and close rules beside them, are not the Bot's
  own text: each is a placeholder filled from the root conductor's shared rules
  (see "The two conductors stay in step" below). A spec that does not mount and grant the
  ledger keeps the text above unchanged, and no loop is taught. The Bot
  conductor maps the `goal-conductor` skill (so `accept_eval.py` is in its
  skill scope), the `dashboard` skill its prompt names and the
  `skill_resources.WIDGET_POINTER_SKILLS` its `prompt.md` widget pointer leads
  to only when its spec passes the same check after the governance ceiling.
  The intended scope is
  those mapped skills alone, as on the conductor in conductor mode. For one release
  `skill_scope.MATE_CONDUCTOR_INHERITS_USER_SKILLS` stays on: the mapping is
  ADDED to the user's `~/.kiro/skills` and a trusted workspace `.kiro/skills`
  through `skill_scope.mate_conductor_scope`, which `agent_skill_globs` returns
  through on every caller (the session scope, the injection plan, the per-turn
  triggered-skill filter) and KAS's `deny skill` rule
  (`acp/kas_skill_scope._spec_globs`) calls too. No session-start notice or
  reply names these skills; a skill to keep is added in the crewmate's
  Abilities. The next release turns the flag off and removes it. Without the
  ledger the spec maps no skill and keeps the skills it inherits
  (`test_crewmate_prompts.py`, `test_mate_conductor_agent.py`). Who gets which
  MCP servers and skills is summed up in
  [Agent MCP servers and skills](../../architecture/agent-mcp-and-skill-reach.md).
- **The worker**, `kirocrew-mate-worker`, is what the conductor hands work to:
  its `session_create` opens the worker template on the Bot's own
  workspace, store and member identity whatever `agent` it names, because the
  gateway reads the caller from its attested execution record; only naming
  another Bot keeps that Bot's resolution, which refuses it
  (session-control.md, "What a created child inherits"). The worker's own
  unnamed children inherit the worker, unless the Bot's owner set
  `worker_conducts` and the thread opened that worker ("A Bot's worker conducts
  only when its owner says so" below), and it has no request tool ("What the
  worker lacks" below). It mounts `kirocrew-work` the same way as the
  conductor, granting only the worker's verbs (`agent._WORKER_WORK_GRANTS`:
  `work_brief`, `work_report`), so a worker bound to an item in its
  Bot's ledger can read its brief and report on it (`worker.principles`
  carries the same work protocol `kirocrew-worker` does, "The two workers stay
  in step" below); it is a base server,
  so a Bot's file cannot replace its entry (a switch-off is still a
  restriction, below). Each server an edition contributes
  (`McpToolingProvider.extra_mcp_servers()`) that the worker mounts gets an
  `@<server>` ref in `tools`, which `build_agent_config()` leaves out
  (`service_agents._register_edition_refs`); `allowedTools` gains nothing, so
  those tools prompt. Both specs are written from
  `build_agent_config()` on every gateway start
  (`service_agents._install_mate_conductor_agent` /
  `_install_mate_worker_agent`) into `~/.kiro/mates/agents/`, beside the
  Bots' own files and NOT into `~/.kiro/agents/`, so kiro-cli's own agent
  list does not show them (`agent_files.MATE_SERVICE_AGENT_FILENAMES`). Every
  reader follows them there: the KAS projection reads these two names in that
  folder before the user level (`acp/harness/kas.resolve_projected_spec`), the
  kiro-cli skill view does too, so the Kiro CLI harness, which lists only
  `~/.kiro/agents/`, can select them by their view
  (`acp/skill_projection_parts/preparation.prepare_native_skill_projection`), an
  array-backed host's session MCP read does too (`session_mcp._user_agent_spec`),
  and so do the capability catalog's and the migration's worker base and the
  copy of a Bot created on the conductor (`mate_config.source_agents_dir`).
  Their names are reserved in that folder: no Bot file may take either
  (`mate_config.write_mate_spec` refuses, `has_mate_config` answers False, the
  migration skips such a Bot with a warning), and neither is ever read as a
  Bot's own file (`mate_worker.mate_file_for_member`, the snapshot's
  crewmate-only set). A copy an earlier build left in `~/.kiro/agents/` is
  deleted at the next install when its `name` and `description` are the
  generated ones (that build rewrote it on every start); any other file at
  that name is kept, unread, with a warning
  (`service_agents._remove_user_level_copy`, `test/test_mate_service_specs.py`).
  Both are background-only in the agent catalog, and
  are in `agent_files.KIROCREW_DEFAULT_AGENT_NAMES`, so their sessions keep the
  default agent's context blocks.
- **The Bot's file** extends the worker only, and only by addition
  (`kiro_crew.mate_worker`): its `prompt` is appended after the worker's own
  prompt; `mcpServers` the worker base lacks are added and mounted in `tools`
  (a base server of the same name always wins); `resources` and `skills`
  entries the base lacks are added; `tools` and `allowedTools` entries are taken
  for the servers the file adds, and the file's EXPLICIT `@server` /
  `@server/tool` entries for a server the base declares but does not select
  (`mate_worker.base_server_selections`) are added too, so a Bot can switch on
  a base server's tools. A `*` in the file never selects a base server, and
  Crew's own managed servers keep the base's selection. Add abilities
  (`mate_worker_kit`) writes a template's selectors for such a server into the
  file the same way and lists them in its preview. A file that copies the base
  adds nothing.
  **An enabled app's server launches as the gateway registers it now:** for a
  server the file adds that an installed, enabled app declares
  (`mcp_sources._app_owned_mcp_keys`) and the agent config lists now
  (`bridges.registered_app_mcp_servers`, the entry an add copies), the worker takes
  that entry and keeps only the file's own `autoApprove`, `disabled` and
  `disabledTools` (`mate_worker._use_registered_app_launch_lines`), so an upgrade
  that replaces the app's install leaves no worker on a deleted path. A launch
  line set by hand in the file for such a server is not used. Every other server
  the file adds (the user's own, a registry install, one copied from an old agent,
  a disabled app's, an HTTP app server whose backend is down, an app server whose
  declared name has a `/`, because the alias it is mounted under can be another
  server's) keeps the launch line the file recorded, and the file is never
  rewritten. A server the user routes through the shared MCP broker gets its stub
  from the same line: the broker overlay pass applies the same re-point to the
  file's content before it wraps it (`mate_overlays._write_each`), so the stub
  starts the registered entry, not the file's old line.
  **A whole-server switch-off is a restriction, not an addition:** a file entry
  for a server the base declares that reads as muted (`mcp_cleanup.mcp_entry_is_muted`:
  any `disabled` but absent or `false`) is carried by name
  (`mate_worker.disabled_base_servers`, `worker_additions["disabledServers"]`), and
  the merge sets `disabled: true` on the BASE's own entry -- its transport is never
  the file's -- and drops every `allowedTools` grant on that server. The KAS
  projection does not declare a muted entry (`kas_agents._project_mcp_servers`), so
  the worker does not launch it (`test/test_mate_worker_disabled_servers.py`).
  **`hooks`, `permissions` and `toolsSettings` are carried exactly**
  (`mate_spec_policy.layer_policy`): each hook is added beside the base's, each
  permission rule beside the base's rules, and a `toolsSettings` entry is copied
  whole for a tool the base sets nothing for. An `mcp` `allow` the worker's
  `allowedTools` list would drop lands as that list's matching `@server` /
  `@server/tool` refs (`mate_spec_policy._carry_mcp_allow`), also for a server the
  base declares, whose own `allowedTools` refs the file does not carry; the
  ceiling then filters the merged list like any other grant. An unscoped
  built-in `allow` (`capability` and `effect` alone) on a capability one Crew
  tool name stands for (`kas_permissions.CAPABILITY_BY_TOOL`: `use_subagent`
  for `subagent`, `disclose_context` for `skill`) lands as that name
  (`mate_spec_policy._carry_builtin_allow`, `kas_tool_view.builtin_allow_tool`);
  a name-scoped one is never widened to it. Only when those entries cannot
  grant the rule exactly is it refused. **`toolsSettings` is an allowlist**
  (`mate_spec_policy.CARRIED_TOOLS_SETTINGS`, listed below with the keys an
  ordinary KAS session of the agent applies), each only when KAS's
  translation keeps every entry (`kas_tool_view.tools_settings_unenforced`).
  A carried `availableAgents` binds both spawn paths: KAS's own sub-agent tool
  through its `subagent` deny, and `spawn_run` / `spawn_sub_agents` because the
  spawn gate reads a worker parent's merged session spec
  (`agent_policy._bot_worker_allowlist`) and refuses when that spec cannot be read.
  Every other key or tool, in any form (`web_fetch.trusted`, a
  `use_subagent` key), is refused by name. One that cannot land as written
  (anything outside the allowlist, an entry for a tool the base sets differently or under another
  spelling of it, a `permissions` block KAS would refuse whole (an `allow` rule
  for kiro-cli's AWS tool, `use_aws`, `useAws` or `aws`, does not make it one:
  it is carried as written and KAS's projection leaves it out alone, while a
  `deny` or `ask` naming that tool still does), a built-in
  `allow` rule KAS's projection drops beside the worker's `allowedTools` list
  (`kas_tool_view.permission_allow_derivable`) that no `allowedTools` entry can
  grant exactly, a hook past the `spec_hooks._MAX_SPEC_HOOKS` (64) Crew fires)
  raises `SpecPolicyUncarried`, a
  `WorkerKitUnreadable`, so the
  worker is refused, naming it. A host that applies none of the three
  (`mate_spec_policy.applies_spec_policy`, KAS only) refuses a file
  that sets any (`resolve_worker_spec(refuse_spec_policy=True)`). Every other
  field (`tools` for built-ins, `model`) is ignored; a file whose `model` is not
  empty or `auto` logs one warning per Bot and value
  (`crewmate_harness.note_unread_file_model`), naming the Bot's Model and Worker
  model settings, which are what its sessions run on. Crew fires the worker
  session's merged spec's hooks on KAS (`spec_hooks._agent_spec` with the
  session key, via `mate_worker.mate_service_scope_spec`), on a chat turn and on
  a sub-agent or task-runner turn alike (`spec_hooks.provider_session_key` reads
  the key from a shared client or a dedicated provider's `_client`). A KAS session
  that runs the Bot's key as its agent (`agent.default_agent` naming it, say) is
  handed the file and fires its hooks (`kas_project_hooks.kas_handed_mate_file`).
  **Nothing from the file reaches the conductor:** a Bot's chat runs the stock
  conductor spec, hooks, permissions and tool settings included. Owner decision:
  `docs/decisions/2026-11-02-a-crewmates-worker-carries-its-template-policy.md`.
  **Per-tool limits are hidden, never a refusal:** every
  `mcpServers.<name>.disabledTools` entry -- the base's own and the file's,
  for any server the file names, a base server included -- becomes an
  `@<name>/<tool>` entry in the merged spec's `excludedTools`
  (`mate_worker.disabled_tool_refs`), and any `allowedTools` grant or
  `autoApprove` entry naming that tool is dropped. The KAS customAgents wire
  discards `disabledTools` from a server entry
  (`kas_agents._KAS_DISCARDED_ENTRY_KEYS`) but carries `excludedTools`, which
  the engine subtracts from the session's tool list, so the tool is not
  exposed and the session still starts; `ACP_BACKENDS_MEMBER_TOOL_LIMITS` is
  not consulted for a worker. **Saved restrictions do not widen:** the file's
  own `excludedTools` joins the merged spec's `excludedTools` whole, and so
  does every tool the user switched off on the dashboard's MCP page
  (`api_mcp_toggle_tool`, `disabledTools` in the user's MCP config) for any
  server the worker mounts, base or added (`mate_worker.globally_disabled_refs`,
  read through `mcp_discovery.list_servers`, first scope wins, the merge the MCP
  page shows; an unreadable config adds nothing). Every `allowedTools` grant and
  `autoApprove` entry naming an excluded `@server/tool` is dropped. The KAS wire
  carries only what the spec declares, so without this the page's switch would
  not reach a worker. The merge is one harness-neutral seam,
  `mate_worker.worker_session_spec`, which reads the Bot from the worker
  session's own execution record -- the identity `session_create` bound and
  vouched for at birth -- so a worker only ever carries its own Bot's
  additions. A binding that owns no file gives the worker base less its
  revocations; no record, no member, a binding whose own file is absent or
  shadowed, or an unreadable file or record refuses it (`WorkerKitUnreadable`). A harness reads that seam through its
  projection (`acp/harness/kas.mate_worker_projection`, which resolves the
  prompt KAS's way and hands the rest to the seam).
- **The worker runs on its Bot's backend, with its kit, or not at all.**
  A worker session is not a member DM, but `members.select_provider_backend`
  routes it like one: a key `mate_worker.note_worker_session` published -- at
  the child's birth in `session_create`, and on the record read every turn and
  resume prefetch makes before allocating (`resolve_session_agent_bindings`), so
  a restart keeps it -- takes its Bot's own harness pin
  (`agents.<name>.acp_backend`, see "A Bot's own harness" below) when it has
  one, else `agent.member_acp_backend` through the same gate (a stored `kiro`
  reads as KAS), never `agent.acp_backend`. The identity is
  positive: a `template` record on `kirocrew-mate-worker` with a member id
  (`mate_worker.is_own_worker_execution`). A record that no longer says so drops the
  key, on every read before an allocation and at an explicit selection's commit
  (`slot_guards._record_explicit_agent_selection`), so a session switched off the
  worker template leaves the Bot's backend too. The pin is that record, so the worker
  follows its Bot's backend for its whole life. It runs on a backend in
  `ACP_BACKENDS_MATE_WORKER_KIT` (KAS, claude, codex, pi; harness-parity.md),
  its spec carried the way a member chat's
  saved spec is -- KAS through its per-session projection, the mirrored hosts
  and pi through the session MCP projection, which reads the worker's own spec by the
  session (`acp.session_mcp._crewmate_worker_spec`). kiro-cli reads `--agent` off
  disk and cannot find the worker spec, so it is not in the set. `session_create` refuses a
  hand-off whose worker would run anywhere else (`capability_harness_unsupported`,
  with a remedy that follows how the backend was chosen; see "A Bot's own
  harness"), and the allocation refuses the same before
  spawn, plus a Bot whose file turns off single tools (`disabledTools`, or
  a server or native tool its own `excludedTools` names) on a backend outside
  `ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS` (`capability_tool_limits_unsupported`;
  KAS honours the limits as the worker spec's `excludedTools`). claude, in
  `ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS`, honours the MCP ones as
  `permissions.deny` rules read from the worker's own spec by its session
  (`acp.session_mcp_crewmate.crewmate_worker_deny_rules`), and, in
  `ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS`, a native-tool exclude its built-in
  table covers as a `tools` allow-list of the built-ins the worker keeps
  (`agent_sdk.claude_worker_tools.claude_worker_builtin_tools`), so it refuses only another
  native entry (a bare `@builtin`, `use_aws`), a wildcard, or a `disabledTools` that is not a list of tool
  names (`mate_worker.uncarried_tool_limits_of`). The worker's model pin is judged against the same backend
  (`mate_worker.crewmate_worker_backend`).

**The two conductors stay in step.** `kirocrew-conductor` (plain and child
conductors) and `kirocrew-mate-conductor` both conduct work through a work ledger, from
different installers and different prompt files. A conductor change lands on
both, or it lands on the parity allowlist with a reason. The rules both need
(dispatch and bind before the seed, a seed that names its deliverable instead of
writing it, the `watch="work-ledger"` patrol, the
interval band, the final report before the stop, acceptance by `accept_eval.py`, close,
reading the `goal-conductor` skill before acting on a goal and again after a
compaction, and the long-task and
team rules every turn needs: the item budget, sizing each wave from the independent
lines left and `resource_status` (the ledger's cap the only hard bound), one owner per
artifact and one integrator per output, merging two lines, reusing a finished
worker only for the next step of its own line, the plan reviewer, the `pr_merged` bar,
the hourly check on a quiet wake, routine incidents, reporting before a park, and
writing every time the person reads in the zone `[CURRENT DATE]` names, since the
GitHub and CI run log stamps a conductor reads are UTC and the work-ledger stamps
carry the gateway host's own offset, its wake times UTC) are written once,
in `agent_parts/spec_prompts.py` `_LEDGER_CONDUCTOR_RULES`: the root charter is
assembled from them (`_CONDUCTOR_PROMPT_SECTIONS`) and `conductor.patrol` names
each as a placeholder (`context_assembly.member.ledger_rules_block`).
How each conductor replies to a patrol wake is NOT shared: conductor mode,
watched live, gets one line that names an open ask without restating it and keeps
its `[OPTIONS:]` row unchanged (`_CONDUCTOR_PATROL_REPLY`,
also in the team lead's `_SHARED_CONDUCTOR_RULES_BLOCK`), while a Bot, read once or
twice a day, says nothing unless there is news (its own rule in `conductor.patrol`).
A Slack Conductor thread, where each reply is a new thread message, gets the quiet
rule too: `_CONDUCTOR_THREAD_REPLY`, picked per turn by surface (the dashboard
turn's `thread_runtime.conductor_thread_of`, passed to `build_message` as
`conductor_thread`) into the turn's guidance, so it is sent again after a compaction.
The shared
`wake_check` and goal-conductor step 6 point at "your patrol-reply rule", so each
side reads its own.
The root charter's `first_step` rule is NOT shared either. On the first message
of a new chat it puts the skill read, `resource_status`, `work_ledger_read` and
the goal record in one model step, and the dispatch in a later one, after the
host check's answer; every other turn reads the ledger before it records. It
rests on those tools being in the root conductor's `JOB_TOOLS` row
(`agent_sdk/tool_search.py`), where none needs a load. A Bot's tools are behind
the loader, its single task records no goal, and its thread keeps its ledger.
`test/test_mate_conductor_parity.py` roots at `crew_mode.crew_mode_agent()`, the
agent conductor mode runs, checks that every shared rule is in both installed
prompts, and compares the effective agents, not the spec
files alone: both installed specs put through the per-session projection
(`acp.kas_agents.to_client_custom_agent`), which for a Bot's thread adds the
session-level `kirocrew-dashboard` and `kirocrew-panel` with their grants. It fails on any root charter section,
MCP server, tool, auto-approve grant or mapped skill the Bot's conductor
lacks unless its `ALLOWLIST` names it with a one-line reason; on a Bot piece
that copies root charter text instead of naming the rule; and on an allowlist
entry that no longer names a difference. The check runs one way: what only the
Bot's conductor has (cron, guide and Bot servers, the default built-ins, its
front-desk wording) is not drift. Conductor mode chats run `kirocrew-conductor`
by default, the root conductor compared above. `goal-conductor/SKILL.md` points
at the shared rules ("your prompt's ... rule") instead of restating them, so a
`kirocrew-team-lead` that `agent.crew_mode_agent` names carries every shared rule
in its own prompt (`_SHARED_CONDUCTOR_RULES_BLOCK`, the same text). The same test
fails when the team lead's installed prompt lacks a shared rule, and when the
skill drops one of its pointers (`SKILL_POINTERS`), and when `goal-conductor` or
`team-lead` copies a shared rule's sentence instead of pointing at it.

**The two workers stay in step.** `kirocrew-worker` and `kirocrew-mate-worker`
both work one item for a conductor through `work_brief` and `work_report`, from
different prompt sources. The work protocol both need (brief first, the plan as
the first `progress` report unless the seed's budget is 15m or less and the item
opens no pull request, a false premise as `question`, a `budget:` overrun as
`progress` (`question` only when a decision is needed), the statuses and `reason`, which reports wake the conductor and `progress` before
it waits for something outside, once no later step has a part it can do without that, a needed conductor reply as a report and a turn end, never a `wait`,
`sleep` or file poll that holds back the reply, `done` as a claim staged from named files only, the `summary` bar, `decision` as the one instruction
field, dependent calls in a later step) is written once, in
`agent_parts/spec_prompts.py` `_LEDGER_WORKER_RULES`: `_WORKER_SYSTEM_PROMPT` is
assembled from it (`_WORKER_PROMPT_SECTIONS`) and `worker.principles` names each
as a placeholder (`mate_worker.mate_worker_prompt()`), after one line telling the
Bot's worker that its Bot is the conductor those rules name. A rule that is not
true as written for a Bot's worker stays a section of `kirocrew-worker`'s own: a
Bot's worker's turn end also wakes its Bot with a `[Worker report]`, so it is
never told that the report is the only wake or that a silent turn wakes nobody,
and is told instead that its Bot reads its reply too while only what it reports
reaches the ledger. `test/test_mate_worker_parity.py` fails on a worker section
that is neither a shared rule rendered for the Bot's worker nor allowlisted with
a reason, on a `worker.principles` placeholder that names no shared rule, on a
Bot piece that copies worker text, and on a stale allowlist entry. The worker
mount and grants are held by `test/test_mate_work_ledger_mount.py`. The ask core and worker tail
(`context_assembly/output_contract.py` `ASK_CORE`, `WORKER_ASK_TAIL`) are not
part of these rules: both workers append them after the coding rules (Ask cases
and reroute).

**A Bot's worker conducts only when its owner says so**
([rfc-bot-workers-conduct](../../request-for-change/rfc-bot-workers-conduct.md)).
`agents.<name>.worker_conducts` (`KiroCrewAgentConfig.worker_conducts`, off by
default, a strict bool: `PUT /api/agents/{name}` refuses a
non-bool with `invalid_worker_conducts`, `GET /api/members` carries it, and no
Bot tool writes it) lets each worker the Bot's OWN thread opens run as a
conductor for its item. Two facts decide which sessions that is, kept apart on
purpose (`members_parts/worker_conducts.py`): the *thread-born* lineage mark, an
in-memory registry beside the backend-pick table fed once per session by
`session_create` and `session_fork` (beside `note_worker_session` and
`note_new_worker`, from the caller's `member-<slug>` key: the thread's fork of its
worker is thread-born, any other caller's fork is plain), at restore by
`metadata_codec._read_created_by` and at a revive by `session_revive` from the
slot's VERIFIED `created_by` (an unverified claim marks nothing; when the session
tree confirms a restore's fenced claim later, `reconfirm_restored_creators` marks
it as it lifts the fence; a History resume, which restores no creator, drops the
mark); and the switch, read from the Bot's
record at every session start through
`members.conducting_worker_session` (marked, known as the Bot's worker,
`worker_conducts` true now; an unreadable or degraded config fails closed), never
stored on the mark. A conducting worker's own children are created by a `chat-`
key, so they are never marked: one conducting level, by lineage, whatever
`work_ledger.max_depth` says. A fork that conducts (the thread forking its worker
while the switch is on, `mate_worker_conducts.thread_fork_conducts`) is seeded
from the Bot's Profile like a created worker once its record is bound, instead of
copying the thread's trust. At the first turn a worker runs on the kit, its posture
becomes the stricter of what it holds and its Bot's Profile mode, never raised
(`crewmate_approval.tighten_for_conducting`: at turn admission beside the Profile
seed, predicted from the turn's config load, and again after the claim from what
the start mounted, recorded against that live session), so a trust a fork copied or a
mode set while the worker was plain does not carry onto the kit; a mode a person
sets while it conducts stands until its next start on the kit, and the sessions
that inherit the worker's mode follow the lowering. What a conducting worker
receives: the
session-control mount the thread has, keyed for both populations by the
provider's `_member_session_key` through `members.mounts_session_control` (the
crew panel keeps its thread-only test in `_mount_member_panel` and the client
composer's panel append; the start reads the key off the event loop, and the key
reads the switch from the cached config load the worker's spec reads, so the mount
and the spec agree; a KAS MCP re-inject and a later composition of the same client
on the other hosts, a respawn or relaunch inside a turn, keep a worker that started
plain unmounted, so the mount arrives only at a start, where its first turn is checked);
on KAS the mount names `@kirocrew-dashboard` in the
session's agent, and the projection adds the thread's `_MEMBER_DASHBOARD_GRANTS`
only for a member DM key (`members.is_member_session_key`,
`kas_agents.to_client_custom_agent`), so a mounted key it cannot place takes no
verb from it; the conductor-mode dashboard verbs
(`agent._CONDUCTOR_DASHBOARD_GRANTS`), the conductor's ledger grants
(`_LEDGER_CONDUCTOR_WORK_GRANTS`) and the `worker.conducts` prompt piece, layered
by `mate_worker_conducts.conducting_worker_kit` on the governed merge
`worker_session_spec` builds (before the Bot's revocations and held approvals
strip it, so a verb the owner revoked or a held limit covers keeps no
pre-approval, and through the governance ceiling; on KAS the projection hands
down whether the start took the mount, and the kit follows that mount rather than
a second read of the switch), plus the `goal-conductor` skill
only where the spec already maps skills; the own-child exemption
(`tool_approval._conductor_own_child_call`) for `session_send` / `session_close`
into a child it created, never by the worker template's name; and the hand-off:
`_dispatching_crewmate` answers the Bot's record for a conducting worker too, so
its `session_create` opens `kirocrew-mate-worker` on the Bot's store with its
`member_id`, Profile-seeded, counted by `Workers at once` and filed in the Bot's
home, whatever `agent` it names. Those parts read per call key on the kit the
worker's session started with, `mate_worker_conducts.holds_conducting_kit` (its
thread-born mark and its live provider's `member_dispatch_mounted`), never on the
live switch: a running worker keeps conducting, or stays plain, until its next
start, and a save that changes the switch brings that start by reloading the
Bot's workers (`agent_admin/crew_update.py` through
`crewmate_worker_reload.schedule_reload_workers`: an idle one at once, a busy one
at its turn end, the conversation kept). The switch sets no limit of its own:
`session_create`, `session_revive` and `session_fork` ask
`bot_worker_cap.worker_cap_refusal` whether it is on or off, so `Workers at once`
0 sets no limit and a limit the owner set is used as is
([session-control](session-control.md) "A Bot's own worker cap";
[decision](../../decisions/2026-12-22-conducting-bot-no-fixed-worker-cap.md)).
With the switch off nothing changes once the workers have
restarted: the worker's projected spec and
its session array are what they are today
(`test/test_mate_worker_conducts.py`, `test/test_worker_conducts_mount.py`,
`test/test_worker_conducts_mark.py`, `test/test_crew_worker_conducts_setting.py`,
`test/test_worker_conducts_cap.py`; the hand-off and the exemption in
`test/test_mate_worker_dispatch.py` and `test/test_conductor_own_child_approval.py`).
The `worker.conducts` piece is rendered from `_LEDGER_CONDUCTOR_RULES` exactly
as `conductor.patrol` is, so a rule every conductor carries is written once;
`test_mate_conductor_parity.py` holds the root conductor, a Bot's thread and a
Bot's conducting worker to that one copy. The owner sets the switch on the
Bot's Profile card (`pages/members/CrewProfileSettings.tsx`: a **Workers can
conduct** switch in its own group under the one holding **Workers at once**, the
RFC's §5.1 hint as its caption), which writes `PUT /api/agents/{name}`
`{worker_conducts}` for that Bot alone; an absent field reads as off, and a
refused write shows a notice under the group while the switch keeps the stored
value (`CrewProfileSettings.test.tsx`).

**A stale worker is released, not capped.** A Bot opens as many workers as
its work needs; memory is bounded by the cgroup `max_memory_mb`. A worker idle
past `session.timeout_secs` is stopped by the idle sweep like any session, its
conversation kept, and the next `session_send` resumes it through
`session/load` on the same execution record, so with the same kit. A long-idle
worker is archived by `dashboard.idle_slot_sweep_days` like any tab, and a
conductor's `session_send` to it revives it first (session-control.md). The
conductor reads `process: live | released` on `session_status`, and the worker
tab shows a released one with a small marker (`session-row-released`).

**Each Bot works in a git worktree of its own** (`kiro_crew.crewmate_worktree`,
`dashboard/crewmate_worktree_scope.py`), so two Bots handed one repository
never share a working tree or a checked-out branch. The gateway does three
things here and leaves every other git step to the worker's prompt
(`worker.principles`):

1. **One worktree per Bot per repository.** `crewmate_worktree.ensure`
   makes it at `<crewmate workspace>/worktrees/<crewmate slug>/<repo>-<hash>`
   (`path_for`: the slug keeps two Bots sharing a workspace apart, the
   hash two repositories sharing a name), on the branch
   `<prefix><crewmate slug>/<repo>` (`branch_for`), cut the first time from the
   repository's default branch (`refs/remotes/origin/HEAD`, else `refs/heads/main`
   or `master`, else `HEAD`; full ref names, so a tag never stands in for the <!-- wokeignore:rule=master -->
   branch). After that a worktree git registers at that place is used as it is,
   on whatever branch the worker has checked out; one whose folder was deleted
   by hand is deregistered and made again. A name segment the cleaning changed (or
   one over 40 characters) keeps a digest of the whole and is a legal git ref
   component. The prefix is `agent.member_branch_prefix`, `crew/` unless set
   (`crewmate_branch.coerce_branch_prefix`, at config load; a small leaf that
   `crewmate_worktree` re-exports, so config load does not import the worktree
   module): one trailing
   `/` is optional, and every `/`-separated part must be one the cleaning keeps
   as it is, else the default is used with a warning, so the branch is always a
   legal name and the slug and repository stay its last two parts. It is read
   from the config each turn: only a worktree made after a change takes the new
   prefix (one made again after its folder was deleted included; its old branch
   stays), and one that exists keeps its branch. A first part that names an
   existing branch (`main/`) makes git refuse the cut, so that repository gets no
   worktree, as for any refused one. A repository that contains the
   Bot's own workspace is not one it was handed and gets none. Neither does one the edition works in place
   (`AgentRuntime.works_in_place(repo)` answers exactly `True` for its checkout
   root; platform-context.md): its build needs the checkout where it is, so no
   branch is cut, no folder is made, and the worker's project is left as it is.
   The public Default answers `False`, so every repository gets a worktree, and
   an edition runtime without the method, or one that raises, answers `False`
   too. The repository is read from git's common
   directory, so a path inside another Bot's worktree maps to the same
   repository. An edition can instead give each worker its own worktree of a
   repository (`AgentRuntime.worker_worktree_subpath(repo)` names one to three
   folders; platform-context.md): it goes at
   `<crewmate workspace>/worktrees/<slug>/workers/<worker>/<folders...>`
   (`worker_path_for`; the worker is its slot key, cleaned like a slug) on
   `<prefix><slug>/<worker>/<repo>` (`worker_branch_for`), and only a worker
   turn gets it. After each `git worktree add` the gateway makes, in either
   layout, the edition's `prepare_worktree(repo, path)` runs; a raise undoes the
   add and that worktree is refused, and once the undo has removed the folder the
   edition's `release_worktree(repo, path)` runs, as after any removal, so what
   the failed prepare set up outside the folder goes too. From the add itself
   (`worktree add --lock --reason`) until `prepare_worktree` has returned and the
   gateway unlocks it, the registration is locked with its own reason
   (`crewmate_worktree._UNPREPARED_LOCK_REASON`). Git older than 2.33 takes no
   `--reason` there, so its add runs with a bare `--lock` and the registration
   carries git's own `added with --lock` (written under the C locale), which
   counts as the same mark (`_UNPREPARED_LOCK_REASONS`): no stop between the add
   and the prepare leaves the tree unmarked. The mark is read from
   `worktree list --porcelain`, which shows locks from git 2.31, so on an older
   git a tree a stop left marked still reads as prepared. The Default's
   `prepare_worktree` does nothing and is not run, so a worktree the public build
   adds gets no lock and no git step beyond the add. An unlock that fails undoes the
   add and refuses that lookup like a failed prepare, so no worker is handed a tree
   that is still marked after its prepare. A
   registration still locked so (the gateway stopped in between) was handed to no
   worker by a lookup, but a project a person picked can still lead a turn into
   it, so it is removed only once `is_provably_disposable` (below), with that lock
   no reason to keep it, proves it holds nothing. Then the next lookup removes it
   and makes the worktree again, a rebuild of a worker's worktree sends it to that
   lookup instead of reusing it, and a worker close or Bot deletion removes it
   (`--force` given twice, as git requires for a locked worktree) unless its own
   keep reasons hold, a live worker's folder among them. One that holds anything
   is refused by the lookup and kept by a removal, still locked. A folder that
   cannot be removed (Windows, a file held open) is refused, as never prepared,
   or as "not a worktree" when git dropped the registration while failing to
   delete the tree, and only for as long as it stays; each lookup tries the
   removal again, and deleting the folder by hand clears it: the next lookup
   lifts that lock with the stale registration and makes the worktree again.
2. **The worker runs there.** At the start of a worker's turn (a `template`
   record on `kirocrew-mate-worker` with the Bot's `member_id`; the
   conductor is left alone), after its Permissions are seeded and before the
   provider is claimed, turn admission (`chat_turn/turn_admission._turn_admit`)
   calls `scope_worker_turn`. It reads the repository from the paths the
   turn's message names (absolute or `~` paths, and drive paths on Windows; a
   quoted one is read whole; one not made yet is read from its nearest existing
   folder; `crewmate_worktree.paths_in`), then from the slot's project, and sets
   `slot.project` to the Bot's worktree of the first one in a git
   repository (the same subfolder when the path named one, unless that folder
   is a link out of the worktree or holds a control character or bracket). A
   path in the worktree the worker already runs in, or in that repository's own
   checkout, moves nothing. Once a lookup has found the worker in its worktree,
   later turns run no git: that answer stands in memory until the project is
   gone or in another checkout (a repository made inside the worktree or in its
   place), the Bot's workspace leads to another folder, or a message names a path
   in a git checkout. No answer is kept while the nearest `.git` is not the
   worktree's own, such as an unfinished one, or git cannot say that the worktree
   was prepared. A project a person picked for the session
   (`POST /api/chat/slots/{slot}/project`, the folder the slot already has
   included) is kept on every later turn and no worktree is applied over it,
   re-checked after the lookup so a pick made meanwhile stands. The pick is held
   on the `TranscriptBinding` beside `project` (`_ChatSlot._project_picked`), so
   every live alias on the transcript keeps and saves it, and a fork carries it;
   it is saved on the metadata line as `project_picked` and restored together
   with the project, only when that non-empty project is restored. An app's
   write to the route is not a pick and leaves the flag as it is. Clearing the
   project hands the choice back, and any other write that moves the project (a
   workspace or agent switch, an app, the `set_project` tool) drops the pick.
   The metadata line sits in the agent-writable data home, so an agent that
   forges `project_picked` beside its own `project` keeps that folder after a
   restart; this is an accepted exception, since the worktree keeps two Bots off
   one working tree and is not a security boundary. The binding is re-captured under the dispatch lock,
   and a session already running takes the deferred reset `set_project` uses.
   Git failing (or no sandbox) leaves the turn on its project. The
   repository's `aws.project_profiles` binding still applies in the worktree:
   the cwd is matched as the same path in the checkout, asked of git each time
   (`crewmate_worktree.source_path`; config.md, "Project AWS profiles").
3. **It goes with the crewmate.** Deleting the Bot, from the dashboard
   or with `kirocrew agent delete`, or a prune removing it (the agent sync's,
   the startup pass's) (`crew_removal._remove_member_leftovers`,
   `crewmate_worktree.remove_for_member`) lists `<workspace>/worktrees/<slug>` and removes each folder git registers as
   a worktree of its repository with `git worktree remove` (never `--force`),
   except one still locked as unprepared that provably holds nothing (step 1).
   A slug another live crew still derives keeps them all, as it keeps the
   goal check-ins.
   Each one, the Bot's shared worktree and a worker's own one under `workers/`
   alike, is removed only when
   `crewmate_worktree_disposable.is_provably_disposable` proves it loses nothing,
   every git read forced with `-c` overrides
   (`status.showUntrackedFiles=all`, `core.untrackedCache=false`,
   `core.ignoreStat=false`, `core.ignoreCase=false` so an untracked file differing
   from a tracked one only in case is listed, `core.fileMode=true` where the
   filesystem keeps the executable bit, which is read as git reads it at clone,
   by flipping the bit on a scratch file in the worktree's checkout and
   reading it back (a probe that cannot run keeps the worktree, rather than
   drop the override and risk hiding an executable-bit change), so on one that
   keeps none (FAT, exFAT, a WSL `/mnt/c` mount, Windows) the repository's own
   `core.fileMode=false` stands, and the other stat
   settings) so no
   repository or user config can hide state: git lists it, it is not locked
   (the gateway's own unprepared lock and its `locked` file aside), it
   is on a branch (not a detached HEAD), the worker's own one
   (`worker_branch_for`) on a worker's close and any branch on the Bot's deletion,
   the repository names no checkout filter, its own git folder (`git rev-parse
   --absolute-git-dir`, removed with it) holds only entries known to be safe
   once `status` is clean (`HEAD`, `ORIG_HEAD`, `index`, `commondir`, `gitdir`,
   `COMMIT_EDITMSG`, `FETCH_HEAD`, `config.worktree`, `logs/HEAD`,
   `info/sparse-checkout`, `AUTO_MERGE` while it names `HEAD`'s tree, as git
   2.47.3 leaves it after a finished rebase, cherry-pick or `pull --rebase` (the
   next commit removes it; naming anything else, such as the tree a popped stash
   merged in, it keeps the worktree), `REBASE_HEAD`, which a rebase that stopped and went
   on leaves and the commit check reads, and `refs/` and `logs/refs/`, which the commit check
   reads, except a `.lock` there: a ref write git did not finish, which no ref
   read lists), measured on git 2.50.1 from a fresh worktree and a commit, checkout,
   fetch, pull, reset, gc and sparse checkout, and on git 2.47.3 from a rebase,
   cherry-pick and `pull --rebase`: anything else (a paused `am`,
   rebase, merge, cherry-pick, revert or bisect, or a file a later git adds) keeps
   it and the logged reason names the entry, it has no settings of its own
   (`config.worktree`, which the removal deletes, holds nothing beyond what
   `git sparse-checkout disable` leaves and what `git worktree add` copied from
   the checkout's own `config.worktree`, which a recreated worktree gets again,
   and sparse checkout is off in it, so a worker's own identity or sparse
   patterns keep it; a read that fails keeps it), the checkout it was added from
   does not use sparse checkout (a repository whose checkout does gets no close
   cleanup: every worktree copies its patterns, and the kept one is logged with
   that reason; one a gateway stop left unprepared there is refused until it is
   removed by hand), no submodule folder holds anything
   (a checked-out submodule, files written into an empty one, which `status`
   never lists and `git worktree remove` deletes, or a symlink or junction
   standing in for the folder, which is never followed) and no gitlink is
   staged at a
   commit other than `HEAD`'s, read before any `status` so no submodule's own
   commands run (an empty folder, as `git worktree add` leaves every submodule,
   holds nothing; one that cannot be read keeps it), no commit, tag, tree or blob is reached only
   by the worktree's own `HEAD` reflog or its per-worktree refs (`refs/worktree/`,
   `refs/bisect/`, `refs/rewritten/`) and their reflogs, both endpoints of every
   entry (the old one read from the reflog files, so a commit an expired entry made
   is still seen through the checkout that moved away from it), or its own
   `ORIG_HEAD` or `REBASE_HEAD` or any line of its `FETCH_HEAD`, all read from its own git folder
   without following a link (`crewmate_worktree_history.history_commits`: a link
   there, a Windows junction included, a file it cannot read whole, a name in one
   that is not a full 40 or 64
   character object name, or refs not stored as files keep it; a git
   older than 2.45 echoes `rev-parse --show-ref-format` back and knows only
   files, so that echo reads as files), which go with it (branches, tags and
   stashes are shared and stay; `rev-list` reads those names offline, so it
   fetches nothing from a partial clone's remote; it reads them first for commits
   alone, then, only once every commit stays, with `--objects`, where a tag
   fetched by name keeps it even while a branch holds the commit it tags, as does
   a tag `fetch --tags` refused to move, and a tree or blob keeps it unless a
   shared ref holds it through tags and trees alone),
   `status` opens every folder (it only warns about one it cannot read),
   `status` shows nothing at all (untracked and ignored files included, never
   entering a submodule), and no tracked file flagged
   assume-unchanged or skip-worktree is edited or deleted (both hidden from
   `status`). An ignored file keeps it whatever
   ignores it (`.gitignore`, `info/exclude`, `core.excludesFile`): a `.env` or a
   notes file is ignored as often as build output, and no rule tells them apart.
   Any other answer, a git read that fails or times out included, keeps it and
   logs why. On the Bot's deletion every worktree of a worker that may still work
   in its folder (an open slot, a start still running there, or its key held or
   queued for, as a close's cleanup is from the close until it has handed the
   project over: `crewmate_worktree_scope.live_worker_keys`, read on the loop just before the
   removal) is kept whatever it holds, and nothing else in that worker's folder
   is unlinked or removed (its links, its empty folders, a link standing where
   its folder goes), since a clean worktree is no proof that nothing runs in it;
   `kirocrew agent delete` has no slot map, so it keeps every worker's own folder
   that way.
   Branches stay, and the repositories' own checkouts are never touched. A
   removal git leaves half done (on Windows, a file in the tree held open: git
   drops the registration and keeps the folder) is cleared as
   `crewmate_worktree_leftover.clear_half_removed` says; a folder still holding a
   file is kept and recorded in the sealed `worktree-leftovers/` folder
   ([security](security.md)), and the next lookup at that path removes it once
   nothing in it is held and it is as recorded (`crewmate_worktree_leftover.reclaim`),
   then makes the worktree again. The
   `workers/` folder is searched too. A worker's own worktrees also go, the same
   way, when its session is closed (`chat_api.slot_lifecycle.close_slot` calls
   `crewmate_worktree_scope.release_closed_worker` once the close commits, in the
   background, for a slot on `kirocrew-mate-worker` whose project no person
   picked). The cleanup and everything that starts work in a worker's folder
   hold the worker's key in turn, first come first served
   (`_holding_worker_key`), so they never run at once: the cleanup takes its
   place in line when the slot leaves the slot map, with no await between
   (`reserve_worker_cleanup`, run in `close_slot`'s pre-pop check), so a resume
   during the rest of the close (its teardown, the hand-back) waits for it; a
   close that does not commit gives the place back (`cancel_worker_cleanup`). It
   holds the key from
   its first read to handing over the project it moved; a worker turn holds it
   from its wait through the worktree lookup to taking the project
   (`scope_worker_turn`); and each start that reads the slot's project ahead of
   a turn holds it while it reads it (`settle_worker_project`: the eager spawn
   and resume prefetch, a thread reply, a side chat, a Kiro Workflows launch).
   Such a start keeps
   running after it reads, and a close cancels only the slot's own turn, so the
   cleanup, once it holds the key, first asks off the loop whether the worker
   has a folder of its own worktrees (`_worker_has_own_folder`): one that is
   there, or one an earlier close removed while the saved project still records
   that close's move (`worker_checkout_repo`), since a start on the worker makes
   that one again. A worker of the Bot's shared worktree (the Defaults) has
   none, so its cleanup ends there: it waits for no start and makes no slot
   closed, and an ordinary close on the public build changes nothing a start
   sees. The close a Bot's deletion makes does: before its sweep reads which
   workers are live, the deletion queues a mark of that worker's recorded exits
   (`fence_deleted_bot_workers`, through `_mark_exits_cleaned`, below), made at
   once when the key is free, so every slot of it that left the slot map since the
   previous mark counts as closed.
   Otherwise the cleanup waits for every start
   that settled before it to end before it removes anything; it never cancels
   one, and no new one can settle while it holds the key. A start that takes the
   key after such a cleanup, once its slot left the slot map, finds the slot
   closed and touches nothing (`is_closed_worker`, read holding the key from the
   slot map, where a slot still being built counts as open): it makes no worktree
   again, takes no move kept for a reopen and records no start, so a side chat
   and a thread reply end on one final note, the eager spawn starts nothing, and
   a turn looks nothing up. So does a side question queued behind such a reply,
   which settles only after the cleanup: a closed worker's side queue starts
   nothing. Every exit is recorded as the slot leaves the map (`note_worker_exit`,
   through `reserve_worker_cleanup` for a close), and a cleanup of a worker with
   a folder of its own marks the exits recorded before it
   (`_mark_exits_cleaned`), as a Bot's deletion does for each worker it closes
   (`fence_deleted_bot_workers`). The idle sweep's archive (`release_worktrees=False`)
   removes nothing, so a side chat or thread reply still on an archived slot goes
   ahead in its worktree, and its side queue drains; that slot counts as closed
   only once such a cleanup, from a later close of the worker reopened since, or
   a deletion of its Bot that closed the worker has held the key. A turn on a
   slot that left the map, closed or archived, runs where it is: it takes no
   kept move, makes no worktree again and looks nothing
   up (`scope_worker_turn`), since a worktree made then might have no cleanup
   left to remove it. No holder awaits anything but its own thread
   and, for the cleanup, those starts, which never ask for the key again, so a
   wait always ends; a waiter cancelled in line passes
   its place on once the holder ahead is done, and a holder cancelled while its
   thread runs keeps the key until the thread returns. A worker reopened while
   its cleanup runs, or a resume still building its slot, therefore waits for
   the whole cleanup, however long, and then starts on the project it left; a
   worktree the cleanup removed is made again by the turn's lookup on the
   worker's own branch. Other writers of the saved project are not held back (a
   slot save, a person's pick), so it may name the removed worktree again, after
   a restart too: a worker turn, holding the key, finds such a missing project in
   the worker's own folder and makes that worktree again at the same path from
   the repository the move recorded (`worker_checkout_repo`, carried by every
   save), a picked project included (`rebuild_worker_worktree`). A place with no
   `.git` counts as missing, so the folders an agent start made there again
   empty do not stop it: only empty folders are cleared, and one holding a file
   refuses the rebuild. A start that reads the project ahead of a turn rebuilds
   it too, before it reads (`settle_worker_project`), so it never starts in such
   a place, and puts a project a close moved into the checkout back in the
   worker's worktree the way the turn's lookup does, so a side chat or thread
   reply reads the worker's files and not the checkout's; a picked project
   stays. A project outside the worker's own folder, by its real path or through
   a link below the workspace, is refused and logged, and nothing is made for it.
   Every comparison of a saved project with the worker's folder is made on real
   paths, so a home or workspace reached through a link (`/home/me` leading to
   `/local/home/me`) closes, moves and rebuilds like any other. Every other path that runs a worker's key goes through
   turn admission (`chat_runner._run_chat`): a dashboard auto-nudge or monitor
   wake (`nudge_dashboard_fire`), a cron's message to its origin session
   (`session_deliver`), a queued message. The channel nudge, the parked queue a
   channel's forced stop hands on, and a cron's own run start sessions on
   channel or `cron:` keys only, which are never a worker's. The worker is recognised from its session's
   execution record, read off the loop with the durable record included, so a
   persistent worker or one restored after a restart counts. A turn or start that
   moves the worker into a worktree records the worker's own folder, slug, workspace
   and branch prefix in its history metadata (`_record_worktree_facts`), only after
   the new worktree exists and the saved project points at it; both the close's
   own-folder check (`_worker_has_own_folder`) and its removal (`_release_worker`,
   through `remove_worker_worktrees`) key on those recorded facts, falling back to
   the current config only when none were recorded. So a close still finds the
   worktree at the folder the worker actually used when the current config maps the
   worker to a different folder or to no Bot at all: a crew delete or a reload that
   dropped the Bot, or a reload that moved it to another workspace. Whether or not
   the Bot is still present, the close first moves a saved project inside that
   recorded folder to the same folder in the checkout, then removes the recorded
   worktree; the move needs only the worktree's repository, never the Bot's config
   row. A worktree the removal keeps (it holds work) leaves the saved project naming
   it, and a project that maps to no checkout folder keeps the worktree untouched.
   Bot deletion's sweep (`remove_for_deleted_bot`, then `remove_for_member`)
   removes disposable worktrees except those a live worker may still use, and that
   worker's later close moves and removes any such kept worktree. A worker that is
   not live but never had a close cleanup (an idle archive) gets the close's move
   first: its saved project, found in the transcript its folder names, is
   rewritten to the checkout under the same guard before anything is removed, a
   worker whose project cannot be moved (a pick, a folder only its branch has) or
   whose transcript cannot be read keeps its worktrees, and a worktree the sweep keeps gets its project back.
   A closed session whose saved project is in the Bot's shared worktree is moved the
   same way; a pick, an open session or an unmovable project there keeps that shared
   worktree, and a transcript that cannot be listed or read yet keeps every one of
   them; a closed one whose first line is damaged for good holds no project, since
   a resume reads the project from that line alone, and keeps nothing, while an open
   one keeps them all.
   The sweep also reaches a worker folder outside the Bot's current workspace
   (`_save_left_workers`, then `_remove_left_worker`): a worker that ran in
   a workspace the Bot was later rebound away from and never moved, or one whose
   close cleanup a crash cut short there, still has worktree facts naming that
   workspace, and a worker that did move keeps the folder it moved off among its
   prior roots (`worker_wt_prior`, below), which are read the same way. A folder counts only when its transcript is listed as this Bot's
   worker, its facts name this Bot's slug, and the folder is the very one that
   workspace lays out for this Bot's worker; it gets the close's move first and the
   same removal (any branch, only what `is_provably_disposable` clears). An open
   session, an unmovable project, an unreadable transcript, an incomplete listing
   or the CLI's delete keeps it, and a workspace gone from disk is skipped.
   Only the transcripts the session listing marks as a worker of this Bot are read:
   the worker agent, created by this Bot's thread or by a key that names no Bot's
   thread, or one with no agent, whose first line may be unreadable. The CLI's delete, which has no slot map, reads the transcripts from disk
   and keeps every shared worktree a saved project names, moving none. A saved
   project holding a NUL byte names no folder: it is logged and keeps nothing, so
   one such transcript never stops the sweep. The facts are
   recorded only after the move is established, so a resume that cannot establish
   the new worktree -- the worker's branch is still checked out in the old
   workspace -- keeps its old worktree, saved path and facts, so repository
   discovery still finds the repo. Recording a new root removes nothing, since
   the saved project may still name the folder the worker moved off until the slot
   is saved: that folder (a workspace rebind) joins the worker's prior roots in the
   same metadata write (`worker_wt_prior`, compared as real paths, so the same
   folder reached through a link is no prior root; at most 8). The worker's close
   cleanup removes each prior root the same way before its own folder (a
   crash-orphan sweep finds the worker by that folder, so it goes last)
   (`_release_prior_roots`: on the worker's branch, only what
   `is_provably_disposable` clears), keeping one that its recorded workspace
   leads somewhere else by then, that the folder it runs in now is, or that the project it
   closed on or the transcript's saved project lies in; a root that still stands
   stays recorded for the next cleanup. A close cleanup
   that finds a folder of its own records in the transcript that it is under way
   (`worker_cleanup_pending`, with its session key) before it waits for anything,
   and drops the record once its removal has returned; a turn of the worker, or a
   start that settles its project, drops it too, since the worker runs again. So a gateway stopped in between leaves a
   record, and the next close cleanup of another worker of the same Bot finishes
   that cleanup once its own key is given up (`_sweep_crash_orphans`): it lists
   the worker folders beside its own, takes only a worker whose transcript holds
   the record naming that worker and facts naming that very folder (an
   idle-archived or never-closed worker holds none), reads that worker's
   liveness on the loop in the step that takes its key (an open slot, a running
   start, a held or queued key skips it and keeps the record), and runs the
   close's own move-then-remove holding that key, so a resume meanwhile waits and
   then starts back in its own worktree. Until then such a worktree stays; Bot
   deletion sweeps it in the Bot's current workspace and in any other workspace
   its recorded facts or prior roots name.
   When the saved
   project sits in one of the worker's worktrees it is rewritten to the same
   folder in the repository's checkout FIRST (only while the saved project is
   still what the close saved and no pick was saved since: a pick is never moved,
   so its worktree stays), and only then is anything removed,
   so a restart at any point resumes on a path the next turn's lookup can use: it
   reuses the worktree if it is still there and rebuilds it on the worker's own
   branch if it is gone. A saved project in the worker's own folder that maps
   to no checkout (a layout other than the edition's current one), or to a
   checkout folder that does not exist (a folder only the worker's branch has)
   or that a symlink on the way leads elsewhere (out of the repository, or into
   another one), keeps every worktree of that worker. The move also records the
   repository in the saved project's metadata (`worker_checkout_repo`, which a
   slot save carries forward): while the saved project is still that path, the
   next turn finds the worktree from that repository and the folder's path in
   it, never from what the checkout holds there by then. So a checkout folder
   gone, now a file, a link out of the repository or into another one, another
   repository itself, unreadable, renamed in case, or absent on the branch the
   checkout switched to, before the close or after it, still resumes the worker
   in its own worktree's same folder. When the cleanup finishes having removed
   the worktree it points a live slot of the worker still on the old path at the
   checkout path, unless a person picked that slot's project; a cleanup that
   kept the worktree (it holds work) puts the saved project back in that
   worktree (its root when the worker removed the project folder itself, found
   by the worktree's `.git` above it) and, when that guarded restore lands,
   hands the restored path back like any other move, so a live slot reopened on
   the checkout path returns to the worktree; with no live slot yet
   it keeps the move in memory (at most 256 entries, oldest dropped first) for
   the next holder of the worker's key. A turn on a picked project waits in line
   too, and two quick closes clean up one after the other. A project a cleanup
   moved while a turn waited is handed to the turn like a lookup's (its binding
   refreshed, a provider started elsewhere reset), even when the lookup then
   finds no worktree. A worktree on a
   branch other than the worker's own is kept by the same predicate, since one
   made again would start on the worker's own branch. The idle sweep's archive keeps them
   (`release_worktrees=False`). Each folder of the worker holding a
   `.git` within three levels is a worktree candidate; a symlink or a Windows
   directory junction at any traversed component is never followed
   (`is_link_or_junction`, not `os.path.islink`, which misses a junction), and
   each folder is checked again as the walk descends into it, so a folder swapped for a link
   or junction after it was listed cannot redirect the walk out of the
   worker-owned tree. Only once every worktree found in the worker's folder was
   removed are its links unlinked, their targets left as they are
   (`unlink_link_or_junction`), and its folders left empty removed: a worktree
   that stays is used again, and the edition's layout around it (a dependency
   link, a folder it made) stays with it. After each removal the edition's
   `release_worktree(repo, path)` runs.

Git runs through the follow-up card's sandboxed runner
(`handlers/worktree._run_git`): no hooks, no fsmonitor, and a repository
declaring a checkout filter is refused. On Windows it also sets
`core.longpaths=true` (`_git_long_paths`, which the code channel's capped
reader `git_ops.run_git_capped` passes too), so a worktree holding a tracked
path past 260 characters is made, read and removed whatever the user's git
config says, and a run worktree's flagged-file check (`_in_folder`) reads such
a file by its extended-length spelling. A failed git call is reported with git's first
`error:` or `fatal:` line (`_git_error`), not the progress line `worktree add`
prints before it. The folders sit in the agent-writable
workspace, so the gateway makes a new worktree's folder through no-follow
descriptors (`pinned_fs.open_pinned_descendant_dir`) and, after a failed
`worktree add`, removes it only by descriptor and only while it is still the
folder it made (`remove_tree_pinned`, by `(dev, ino)`), then drops the branch
it cut (`test/test_crewmate_worktree.py`). On a platform that cannot pin a tree
walk (Windows), where that descriptor-bound removal refuses, the empty folder is
removed by a guarded `os.rmdir` of that same folder while `os.lstat` still shows
it is a directory (never a link or junction) whose `(dev, ino)` is the one made,
so the next turn builds the worktree as on POSIX. A folder the add already
wrote files into stays, and its registration keeps git's own `initializing`
lock (a killed add never clears it), so `ensure` refuses a registered folder
locked with exactly that reason as an add that did not finish rather than
handing the worker a partial tree; a lock with any other reason is used as it
is. The same state follows a SIGKILL of the gateway's process group, or a host
crash, during any add. Once git's `locked` file for that tree is older than any
add runs (`handlers/worktree._GIT_TIMEOUT`, 120 s; `ensure` holds that path's
lock, so only a git that outlived its gateway could still be adding there), the
lookup removes the tree by descriptor along its own path, so a link on that path
removes nothing, has git drop the registration with its lock, and makes the
worktree again on the branch it was registered on, whatever
`agent.member_branch_prefix` now says
(`crewmate_worktree_disposable.remove_dead_add`). It removes it
only while every file and link in it is one of HEAD's with HEAD's blob and mode,
or for a file the start of that blob (git makes a file, then writes it, so the
add's death can cut one short), read from the open file, offline; once git has
written the tree's index, which it does only after its checkout, every one of
HEAD's files must be there whole; and while its
own git folder holds nothing else the removal would lose, as any Bot worktree
removal asks (on a branch, an index staging nothing beyond HEAD, no commit only
that folder reaches), its `index.lock` an empty file (git writes the index into
it only after the checkout, so one with content is a write it did not finish).
A build before the refusal handed such a tree to the Bot's worker, and what
that worker wrote, changed, staged or committed there keeps the tree. A younger
lock keeps the refusal, and so does that tree where a tree walk cannot be pinned
(Windows); the refusal names why. A stale registration, whether
a Bot worktree's or a run worktree's folder deleted by hand or a half-made
add's, is dropped by path (`handlers/worktree._deregister_missing`:
`git worktree remove <path>`, only once the folder is gone), never by
`git worktree prune`. That git runs inside the sandbox, which hides every
session's scratch root, so a repository-wide prune reads every scratch worktree
of the repository another session keeps there as prunable and deletes its
metadata while that session still works in it. No gateway code runs the prune
(`test_the_gateway_never_runs_a_repository_wide_worktree_prune`).

The same module also makes the worktree an isolated `spawn_run` worker runs in
(`isolate: "worktree"`; `make_run_worktree`, `remove_run_worktree`): detached,
beside the repository as `<repo>-wt-<run id>` rather than under a Bot's
workspace, with no branch, and maps it back to the repository in `source_path`.
Its rules are in [subagent](subagent.md), *Isolated runs: a worktree of their own*.

**A worker reports back on its own** (`dashboard/mate_thread_wakes.py`), so the
conductor dispatches and ends its turn. Every top-level turn end calls
`note_turn_end`, a structured monitor's wake included once it reached the
provider: it runs at `_prompt_depth` 1 to keep recovery inside the watch's one
turn, but no outer frame ends it (`_TurnExit.monitor_wake`). When the slot's `_created_by` names a live Bot thread and
this process witnessed the link (`_lineage_minted`, or `_reports_to_creator`
stamped by `session_send`), the thread is woken with ONE hidden turn
(`mate_welcome.dispatch_hidden_turn`, `human_seen=False`). A thread that is still coming
back after a restart gets the report once it is there; the record on disk has it from the
turn's end, so a stop before that loses nothing. The turn is built by
`report_prompt`: the `[Worker report]` envelope, the worker's title and key, and
its reply scrubbed (`member_goals.scrub_text`), capped at 4,000 characters (held
cut, with its cut flag) and fenced between `<<<worker reply` / `>>>end of worker
reply` as data. A worker session's report also hands the Bot the link that opens
that session in its side panel, beside its thread
(`/members?member=<Bot>&session=<key>`, built once by
`member_message_notes.thread_url`), and tells it to link the session with it when
it names the session to the user (`worker_report.session_link`); a scheduled
run's report has none. When the Bot's thread is mirrored to a Slack thread or
Discord DM, where a dashboard path opens nothing, the path is put over the
configured dashboard origin, or the tunnel when `slack.use_tunnel_url` opts in
(`dashboard.urls.configured_link_origin`, read off the loop for a mirrored thread
only, before the batch's other lines are built); with no origin a mirrored thread's
report gives no link. A mirror the owner disconnected keeps its binding but gets no
reply, so it does not count. The Discord DM binding and the Slack thread link are
sent to on their own, so the thread counts as mirrored while either one is
connected (`_mirrored` reads each one's own pause check, `mirror_is_paused` or
`slack_mirror_is_paused`). An unmirrored thread's report always gets the plain
path, which the dashboard opens in place whatever `dashboard.url` says
(`_session_links`). Under the reply,
when the worker slot's stored MCP report
(`mcp_report_payload`, read at the worker's turn end; for a scheduled turn,
the cron session's own report, read at delivery) names servers of the
worker's that its session cannot use (only servers the worker spec mounts, read
off the loop before the wake; one it declares without selecting its tools is one
it lacks), one line names each with how: sign-in missing or expired (a failed
server whose reason reads as a missing or rejected credential,
`agent_sdk.drivers.acp.is_recoverable_auth_failure`), failed to start, waiting
for authorization, started with no tools, or the reason a server Kiro Crew
withheld from the session was recorded with (the report's `withheld` key,
`McpSessionReport.record_withheld`: kept out by your MCP registry, switched off
in an MCP config, its url is not https, removed by the worker's latest
settings, its feature is off, it has no command or url, one of its tools is
switched off and this harness cannot switch off one tool, the worker's folder has a
`.claude/settings.local.json` Kiro Crew does not govern, pi refuses its name, pi rejects
its transport or would expand an env or header value), and the host's own registry drop and a
switched-off server from its `states` (`mate_capability_catalog.session_unusable`,
`unusable_line`, `dispatch.worker_unusable`; a server with no record is never
named; names
only, never the failure text, which is the server's own output), and says a gap
on one of them is not a missing capability, so the conductor tells the user what
to fix instead of asking to add a server the worker has. A mounted server named
as waiting for authorization (only that bucket: a failed server with a credential
reason may need a key or profile a chat sign-in does not start) also gets a
sign-in line (`mate_capability_catalog.sign_in_line`, `worker_report.sign_in`),
because a worker's sign-in link or notice shows only in the worker's own
dashboard chat and the Bot's thread (and the Slack thread or Discord DM mirrored
from it) shows only the Bot's reply: it tells the conductor to tell the user, in
that reply, that the owner of the Crew opens the worker's chat and, when it shows
no sign-in button, sends it a message naming the server. The chat is named by its
dashboard link (`mate_thread_wakes._sign_in_where`, built off the loop like the
code channel board's, `board.links.link_builder`: the configured origin or the
opted-in tunnel, never a click token, since the reply can reach a thread other
people read), or by its session key when no origin is configured; no sign-in URL
is ever put in the prompt. Only a worker with a chat on this gateway gets the
line (a scheduled run's report has none), only a server whose name is already in
the summary's plain character set (the owner sends it verbatim and it is given
whole), and the lines are built again when a report changed during the link
read. Each
server is named once per Bot thread (`_mate_sign_in_told`, in memory), across
reports in one wake and across later wakes, until a worker report of that Bot
lists it as `ready`, which makes a later sign-in news again. A worker turn that ends
through an applied `nothing_to_do` and
wrote no reply text (a quiet loop cycle; the turn's `_terminal_directive_applied`
with an empty `_turn_full_reply_text`, carried as `_TurnOutcome.quiet_end`)
records no report and wakes nobody, and a report already pending for that worker
stays as it was. The check reads the turn's whole reply, because a tool call
flushes the text before it out of the trailing segment: a worker that writes and
then calls `nothing_to_do` still reports, as does an empty reply without
`nothing_to_do` (`worker_report.no_reply`). For the same reason the report
carries the turn's newest reply row that holds text (`_TurnOutcome.last_answer`)
when the text after its last tool call is empty or only a steering ack, so a
worker that writes its answer and then calls one more tool reports that answer. The wake ends on one Dashboard line
(`page_line`, read off the loop just before the turn starts), because a worker
report is where a dispatched job's state changes and the check-ins that
otherwise ask for the page run only with a goal and a switch on: a page in force
with fields the Bot writes
gets `worker_report.dashboard_fields`, naming those fields and asking for them
to be written with `dashboard_write` before the turn ends; a tab still on the
suggestions page gets `dashboard_agentic.SUGGESTIONS_LINE`; no line with
`agent.crew_panel` off, or for a
page whose every field is folded. Above that Dashboard line, a Bot whose chat
mounts the work ledger and whose session holds the dispatch tools gets
`worker_report.board` (`board_line`, read off the loop beside it; the live
session's `member_dispatch_mounted` decides, the configured
`member_has_session_tools` only when the session reported none, so a session
that withheld the mount is not sent to a patrol rule it was never taught): before it ends, it reads its whole open board and acts on every
stale row and every report it has not answered, since a wake names only the item it is about
and a busy Bot's turns are mostly worker reports. A thread closed (`is_closing`), removed or
replaced while that read runs gets no wake, and its reports stay pending.
After a restart or a revive, when the in-memory witness is gone, the crew
log's session tree (gateway-written at the child's first turn,
`mate_thread_wakes._lineage_names`) naming the thread as the worker's parent
stands in for it; with the crew log off or its tree not yet loaded the
fallback answers no, and that worker's report is not delivered.
Transcript metadata alone wakes nothing. A busy thread keeps one
pending report per worker (`_mate_wakes`, counting turns) and its flush waits on
the thread's own turn task, so a turn end wakes the Bot once. The
pending reports are also kept on disk (`dashboard/mate_pending_reports.py`, the
`worker-reports` member record). One writer task per dashboard state owns every
read and replacement of `pending.json`; callers only change `_mate_wakes`, bump
the shared generation and wake that writer. The writer's first step reads the
existing record, merges it into memory with the newer in-memory report winning
while stored turn counts are added, and schedules every pending thread. The full
dashboard starts it after slot restoration, and the API-only/Slack-only server
starts it after binding. A later start call schedules every still-pending key,
so a report loaded before its slot existed is flushed once boot publishes that
slot.

The writer snapshots the durable-tagged entries in the pending map, strips the
private tag and writes that snapshot off the event loop. The tag is decided when
a report is recorded: the report is durable only when the durable pending
entries, every durable batch currently in delivery and the new report fit
together. A batch whose turn is starting counts as one in delivery. A loaded entry is
durable. A new report that does not fit stays in
memory and logs one warning. A larger replacement that does not fit carries its
last durable form as its disk representation; that form leaves the file only
when the pending entry is popped for delivery or a later replacement fits.
Generation waiters learn whether the snapshot containing their change landed;
cancelling a waiter never cancels the writer. A failed write wakes waiters with
failure and arms one retry after `PENDING_WRITE_RETRY_SECS`. A shutdown drain
that sees that cached failure requests one immediate attempt and waits for it
under the drain's existing overall deadline. A record that cannot be read is
never replaced.
Invalid content is moved aside as `pending.json.damaged-<UTC time>` and reads as
none. Every successful replacement syncs the record's directory and its parent.
A blocked or timed-out replacement leaves the previous atomic record intact.
Graceful shutdown, the in-place exec restart and the Slack `/kirocrew restart`
exit each drain under one bounded deadline after turns stop. The drain synchronously closes delivery removals as
its first operation, then keeps following new generations until no report is in
delivery and the generation stays unchanged. Removals stay closed for the rest
of that process, while ordinary saves and the repair write for a declined batch
remain available.

Delivery asks the writer to move a thread's reports into the in-delivery view,
bump the generation and wake the write, then waits for that write to
land before it dispatches. The record then holds the batch under `waking`, apart from
the waiting reports, and keeps it there while its turn is prepared
(`mate_limited_reports.note_wake`, `unsent`). The move and the drain's close are synchronous on the
event loop: whichever runs first is complete before the other observes state.
A move after drain starts is refused without changing the pending map.
Pending-report checks,
slot rehydration, scheduling and the startup merge consult that view, so a report
cannot disappear while its delivery write runs, unless its Bot is deleted then (below). Startup does not remove a report
until the saved record has merged; that merge schedules every key. Delivery then
re-checks the thread, slot, holds, waiting card or notice and higher-priority
turns. There is no await between those final checks and
`dispatch_hidden_turn`. If the write failed, dispatch was declined, the flush
was cancelled, or the slot changed, the batch, unless a delete dropped it, leaves delivery and is merged
back in one synchronous step (`return_from_delivery`) without overwriting a
newer report, and the writer is woken. The fit check of a merged entry runs
after the batch has left delivery and after every returned report is back in
pending, so it counts each returned report once. A
newer report keeps its own admitted disk form (the declined report's form only
when the newer one was never on disk) until the merged entry, with the added
turns, passes the same fit check; that check runs for every merged entry. The
batch's reserved room means an unchanged durable batch always fits when put
back. The next ordinary thread event schedules another flush, and the first
successful write after a failure schedules every pending thread. The batch
leaves the record in the turn itself, just before its prompt goes to the model: the
transport awaits `mate_limited_reports.before_send` as its last wait before the write, after
the session is ready, Kiro's request limit gate let the prompt go and the request is built
(`request_limit_gate.before_send`). That write is the boundary a restart keeps. It is not made under the
transport's write lock, which every chat on that engine shares. A gateway that dies before
it still has the batch on disk: the next start reads it back and gives it. The turn is marked
as in flight (`turn_marker`) in that same last wait, just before the batch leaves, so a start
after such a death finds no cut turn that the batch would wait behind. One
that dies after it can never give the batch twice; what it can lose is a batch whose
prompt was about to go out. A batch that cannot leave the record is not sent, and the turn
ends with an error. A wake turn that ends before its prompt went out, for any reason (a Stop,
also one while the prompt waits for the write lock, a failed engine start, a refused gate, a
turn that never got its background permit), leaves its batch owed as a refused wake does
(below), but the wake of an app or the owner's program does not wait behind it; with a retry queued, that retry's end decides, and while the app stops the record
keeps the batch as it is. A queued retry does not outlive the process, so it never repeats
what the record gives. A wake a usage limit refused owes the
batch again (below), so in the cases where the Bot had received it, it is given twice. A cron result schedules its flush
before waiting for its own generation's write attempt and returns reported even
when that attempt failed, leaving the report held for the writer retry.

The file holds at most 8 MiB. A report admitted as durable is never evicted to
make room for another report. A report that does not fit stays in memory, so a
restart before it is delivered can lose it, as it did before persistence.
Kept reports are keyed by the thread key, which carries the private memory store every
create allocates afresh, so a Bot re-made under a deleted Bot's slug has another thread
and is never given them. A re-create that adopts the deleted Bot's kept store
(`adopt_memory_store`) takes its thread, and with it the reports the delete did not
drop (below). A delete made from the CLI while a gateway runs drops nothing that
gateway holds, so the adopt, which the gateway runs, drops the reports it still holds
for the thread before the new Bot is made, and fences the open sessions that thread
created: what they report later is never held (`mate_thread_wakes.hand_over_thread`,
from `retire_stale_member_slot`). It also drops what the thread's running report wakes
carry and the thread's marks and asks (`mate_limited_reports.forget_thread`), so a limit
that refuses such a wake owes the adopting Bot nothing. The adopt is refused with the reports unchanged while
boot is still restoring slots, the thread key is being built or closed, or its live
thread cannot be closed without another live, building or closing thread taking the
key. Once those checks pass, the hand-over reserves the key against a resume until its
record write finishes, releasing the reservation on every outcome. The fence takes
every worker the thread started before its close ended, including one held outside the
live slot table by a close in flight, and every restored worker whose creator the
session tree has yet to confirm as that thread. The fenced sessions are kept in the
record file beside the reports under its own key-count and key-length bound, so a fenced worker a restart restores, still naming the
thread as its creator, stays fenced without consuming the report cap. A hand-over whose
fence does not fit that bound is refused, since a worker fenced in memory only would
report to the adopting Bot after a restart. A send from the thread to a fenced worker
(`session_send`, the creator's live witness) lifts its fence only once delivery accepts the
message, and the lift is written before the send is acknowledged: the adopting Bot now
drives that worker, so its later reports are held for it (`mate_thread_wakes.lift_fence`).
A send whose lift is not kept on disk still succeeds and says so (`fence_lift_unconfirmed`,
carried on its broadcast row and spelled out in the `session_send` and
`session_broadcast` replies), so the sender does not deliver the message twice. A lift's
pending write generation is forgotten once that write lands. A send already in flight when its thread
is handed over lifts no fence, since that fence belongs to the adopting Bot.
A flush whose thread's reports were dropped while it read the thread's page starts
no wake.
`start_dashboard`'s start passes (`server_runtime/start_around_tabs._start_after_tabs`) read the kept reports back only after the upgrade-notice pass
(`offer_notices_then_restore_reports`), so a thread owed a notice gets it first. At start the writer merges the kept reports back before its first write. For the same worker, the newer in-memory reply, cut flag and unusable-server
metadata stay, while its turn count includes the stored turns. Each thread's
delivery is scheduled: a busy thread waits for its turn, a paused Bot for Resume,
and a person's Stop, which is held in memory, does not outlast the
restart. A kept report whose thread had no slot at read-back is scheduled when
`rehydrate_slot_from_history_async` publishes that slot, whether the user opens
it, a check-in loads it, or the deferred-slot retry builds it. A restored parked
send that is still held does not hold the reports back, so they can be delivered
before it. One the startup drain accepted keeps the thread busy, and when that drain ends
(`_release_boot_acceptance`), the reports of every thread it accepted a card in are
scheduled, outside the drain's accepted card ids, so a report turn never sends a card
the start let go. While memory is not prepared no report is taken for delivery: a
preparation under way is waited for, and a failed or stopped one leaves the reports
pending and kept for the next start. A missing or closed slot leaves the report pending, and
so does a thread its slug's DM binding no longer names (a Bot deleted and made again
under its name while the old thread stayed open): no report turn starts there. Deleting a Bot drops the reports
held for its threads once its workers have closed (`crew_removal._forget_reports`,
the `worker report` rows of the delete's report), and a start drops the kept reports of
a thread whose slug no crew on disk derives (`mate_pending_writer._claimed_threads`, for
a delete no gateway saw). Both keep every report while another live crew derives the
slug or the roster cannot be read whole (`member_roster.roster_slugs`). A delete also
drops a batch whose delivery write runs or whose turn is being prepared, so it starts no wake, and what its threads' running report wakes carry and their marks
and asks (`mate_limited_reports.forget_bot`), so a limit that refuses such a wake owes
nothing and wakes no chat. The same flush delivers the refs an installed app sent
the Bot (`app_wakes`, written by `dashboard/app_bot_wake.py`, see
[app-kit-platform](app-kit-platform.md) §32c) as one turn with crew-log actor
`app`, after an owed upgrade notice and after the reports. The refs of the machine
owner's own program wait there too, under a name no app can have, and run as their own
turn ([learn-cron-dashboard](learn-cron-dashboard.md), "Waking a Bot in its own chat").
While the app is stopping
(`mate_welcome.app_is_stopping`) no hidden turn starts and reports stay pending.
A spent usage limit holds reports too (`dashboard/mate_limited_reports.py`): while the thread ends on a usage-limit row
whose reset is still ahead, or which names no reset, or one already past when the row was written, and is under 20 minutes old
(`usage_limit_pause._LIMIT_MET_SECS`; `limit_continue.limit_hold_left`), the flush
starts no report wake, and when a usage limit ends the wake that carried reports
(`note_limit_refusal`, called where `turn_failures._on_acp_error_card` writes the card), with no tool row and no reply the chat draws before it
(`system_notices.is_speech_row`: a gateway notice, a completion row or an empty reply is
none; a reply worded like a completion is a reply, `_is_answer`), they are owed again. When the row that the refused wake started after is gone, an answer
cannot be told and they are owed too (`_carried`, in memory; a newer report from the same worker
stays the one sent and counts both, and a wake takes over the older reports of its workers that a
closed chat's wake still carries, and tells the Bot their turn ends too (`_superseded_turns`), so none follows a newer one; the record keeps the taken-over report as it was admitted until the larger count fits, also when its batch comes back; a count that does not fit stays in memory). The record is the slot's, not the key's: a closed chat whose
turn ends late takes no report from the chat opened again under its key, and the reports a limit
refused it go to that chat. A server
that wake was the first to name for a sign-in is named again when they are sent again. A workflow or
sub-agent completion the gateway writes after the limit row does not end the hold
(`system_notices.is_gateway_completion_row`, told by the tag the gateway puts on the row, not by its wording). A tool row after the limit row does (`_end_rows`): that turn got past
the limit. When a server error queues the wake again on
the same live session, that retry's end decides whether the reports are owed; a retry on a
new session keeps none, since that session is sent the chat's history with the reports in
it. A limit only another chat met
(`usage_limit_pause.hold_in_force`) holds no report. A held or refused batch starts no turn by
itself: no timer sends it. Once a limit held it, declined its removal write or refused its wake
(`mark_held`, until a flush takes the batch), it and any app's or owner's program's wake behind
it go out only with a flush that an ask in that same chat asked for while the hold was over:
a turn end or report there, or a wake someone asks for (an app's wake request or the owner's
program's, also one refused because that caller's queue is full, or a person's Resume of the
Bot; `ask_flush` keeps the chat and whether its hold held at
the ask; `_may_send_held`), so a row written later, such as a session switch, or a chat rebuilt
since does not change what the ask was, and never one the record's writer, a chat
rebuilt after a close, the look-again of the owner's program's waiting refs (`recheck`,
on a settings change, and 30 seconds after a close still under way, a read that could not tell
whether the Bot can be woken, or a failed start), the late turn end of a chat closed under the same key, or an ask from inside
the hold starts. A flush whose ask came inside the hold sends nothing even when it runs past the reset
(`_held_when_asked`), and marks the batch. A flush a pause or a changed chat stops leaves the
ask for the next one. The marks and asks live in memory: after a restart the hold the thread's rows show and the
cut-turn fence below keep an owed batch back, and once that hold is over only the fence does.
A report for a thread a start rebuilt and nobody opened judges the hold at its ask from the
tail read at the start, which carries no reset. Each
refusal writes its own limit row and rings the bell, as any turn the limit ends does. Once the reset or that window passes, or a later turn
(a person's message, the card's Resume) moves the chat past that row, the next ask delivers
them, and any wake behind them goes in the turn after.
Reports owed again go back into the kept record as new reports do
(`mate_pending_writer.put_back`), so a restart keeps them; one that comes after their wake's
prompt went out still loses them, as for every wake (above). After a
restart they wait as reports an earlier process held do, so while the chat ends on the
refused turn's card its next turn end, or a new report, delivers them. A report counts as
held by an earlier process only until this one gives it a turn, so the refused turn's own
card never reads as a turn the stop cut. A limit that lands while the delivery is written puts
the batch back, and a closed chat's late refusal in that moment joins the wake going out.
A person's Stop holds the thread the same way: `POST /api/chat/slots/{slot}/stop`
without an app token marks it (`hold_after_stop`, `_mate_stop_holds`, in memory),
and until the next turn starts in the thread (a person's message, a scheduled
check-in, a cron or patrol turn, a queued entry: the dispatch gates in
`chat_turn/turn_dispatch_gates.py` call `release_stop_hold` for every turn
that is not a re-run, a saved prompt's turn (`/prompts get`, run at depth 1)
included, never for a refusal retry, a replay or a recovery turn, or a stopped
agent-started turn that opens only to send its cancel) the flush starts nothing,
so a report, a user action, an app wake or a notice that was waiting or arrives
meanwhile stays pending, and the release schedules its delivery for the end of
that turn, whatever its depth, as above (an upgrade or kept notice keeps its own
rule, the next idle turn end); an app's wake meanwhile answers `queued`. The
existing caps still apply while it waits (twelve user-action lines, one report per
worker, ten refs per app). The hidden turns the flush and the goal-setup nudge
would start are held, so they never end a hold themselves. A Stop the server
declines (a compaction holding the session) holds the thread all the same. A stop
by an app token or by `session_stop` holds nothing, and the thread's queue and its
check-ins are as before.

**The user's answer reaches the Bot** (`dashboard/mate_user_actions.py`). A
card press or a Run in terminal click starts no turn, so the Bot that put the
card or the command in front of the user is told what the user did. Each answer is
one line queued on that Bot's own pinned thread
(`mate_thread_wakes.queue_user_action`, at most 12 waiting, the oldest dropped), and
the thread's flush delivers every queued line as ONE hidden turn
(`dispatch_hidden_turn`, `human_seen=False`) once the thread is idle: no turn
runs and no queued entry would start one, a restored card nobody chose not
counting (`mate_thread_wakes._idle`; after a
person's Stop, once the next turn that starts in the thread has ended, as above):
after an upgrade notice, before worker reports, never as a steer into a running
turn. The turn is the
`[User action]` envelope, `wake.preamble` (its language sentence naming the
configured tag, `mate_welcome.with_language`), `user_action.head`, the lines and
`user_action.guidance`, which says these are facts about what the user already did,
not a new request, and to end with `nothing_to_do` when they change nothing.
- **Cards.** A user step through the card hook
  (`handlers/change_cards._note_card_step`, after the step's record is saved) and a
  Decline (`api_cards_cancel`, after its save) are read by
  `mate_user_actions.step_outcome` from the record before the step and after it: an
  Apply that reached `applied`, `partial` or `failed` (each stamps a new
  `finished_at`), an Undo that reached `undone`, or an Undo the route refused or that
  was refused as changed since apply (`undo_failed`). A middle step of a plan, a
  waiting poll, a replay and a refusal that put the card back say nothing. The wake
  turn is a hidden gateway turn, so it carries the `[CHANGE CARD RESULTS]` block for
  every status the thread has not heard (`chat_turn/turn_dispatch_gates`,
  `take_unreported`), and the card's line does not restate it: an answer that block
  reports is the fixed `user_action.card_answered` line pointing at it, queued once
  however many cards were answered (`card_line`). Only an answer the block cannot
  carry names the card's title, kind and error message, flattened and with brackets
  defused: an Undo that was refused or failed (the status stays `applied` or
  `partial`), and an Apply retried after a reported failure that failed again (the
  status stays `failed`). Expiry, a closed
  conversation's retirement and hiding a finished card are not the user's answer and
  say nothing.
- **Every other chat continues by itself.** A card raised anywhere but a Bot's own
  thread (a plain chat, a conductor chat, a chat linked to a channel thread, a Bot's
  worker) gets no note: its Apply, failed Apply and Undo start one gateway turn there
  once it is idle (`dashboard/card_continuation.py`, the `[Change card result]`
  envelope), and its Decline starts none. That turn and the one a finished terminal
  command starts share their idle wait (`dashboard/gateway_wake.py`). See
  [learn-cron-dashboard](learn-cron-dashboard.md), "A card's outcome continues the
  asking chat".
- **One note per answer.** An apply whose route already wakes the Bot marks the
  request `mate_user_actions.REQ_CARD_OWN_WAKE` and sends no second note: the
  milestones card's `schedule_milestones_nudge`, the page offer's write-and-apply
  wake, and `_complete`'s capabilities nudge when it was scheduled
  (`schedule_capabilities_nudge` returns whether it was). A `crewmate.goal` card's Apply and Undo send no note at all,
  whatever its plan's steps, because `rfc-crewmate-goals` §3.8 has a new goal wake
  through the goal-setup nudge and an Undo or a small edit send nothing; its
  Decline and a failed Apply or Undo get the note. A `crewmate.key_results`
  (milestones) card's Decline sends no note: `rfc-crewmate-heartbeat` §3.2 has the
  Bot hear it once at its next turn through `[CHANGE CARD RESULTS]`. The other
  kinds' Decline and Undo get the note like every other kind.
- **Run in terminal.** The dashboard host reports what became of a Run in terminal
  click originating in a transcript of its own slot: its main transcript, or a
  chat pane showing that slot (a worker opened from a Bot's Sessions pane), each
  of which names its slot as the command's origin (`RunInTerminalOriginSlot`); a
  SideChat, another slot's window, a reply thread or an app embed is not reported
  (`POST /api/chat/slots/{slot}/terminal-run`,
  `handlers/mate_terminal_run.py`, owner-only, app tokens refused): ran in a new tab,
  copied instead, or failed and why. The line names the run-it-yourself card or code
  block and fences the command, scrubbed and cut to 1,000 characters, between
  `<<<command` / `>>>end of command` as data (`terminal_line`).
- **What the run printed.** A run that names its new tab (`session_id`; the host's
  Run in terminal and the message box's `!` command, source `composer`) is watched
  by `dashboard/terminal_run_output.py` instead of being told at once. The tab
  marks where the command starts (`_TerminalSession.run_output_from`, the output
  offset at its first submitted line) and where a second submitted line cuts it
  short (`run_output_next`, set at the first typed key after the command, before
  its echo is recorded, and reported as such: whether it starts an answer the
  command asked for or a type-ahead command, what follows is not only the
  confirmed command's; the terminal's own replies to queries do not count; when
  what came before the typing already shows the command ended, judged by the
  line editor's state at that key (`run_editor_reading_at_next`), the run is done). zsh takes no readiness barrier, so
  a zsh run counts only from the line editor's bracketed-paste "off" mark, noted
  as each PTY read is recorded (`run_output_accepted`), so a fast command's output
  cannot push it out of the scrollback first. One function decides that a run has
  ended (`collect`'s `ended`), by one of two rules: the tab's own end mark ("When a
  run has ended" below), else what the terminal shows. By the second, the
  run has ended when the shell holds the terminal's foreground again and the
  output is quiet, and for a shell that writes bracketed-paste marks only once
  its line editor reads a new line at a prompt (`run_editor_reading`, so a
  builtin waiting for input such as `read` is not done). Outside a Bot's own thread
  the live terminal must be in the mode a line editor reads with, too
  (`line_editor_reading`), which nothing a command prints can fake; that mode alone
  tells it for a shell that writes no marks, and for one with no line editor the same
  prompt drawn again. A question looks the same as a prompt there, so without the
  shell's own end mark (OSC 133) only a plain command ends (`_is_plain`: lines of
  words and closed quotes joined by `&&`, `||`, `;` or `|`, no reserved word, `read`,
  `$(...)`, here-document, `exec`, `source` or `eval`), and with or without that
  mark only at a line with the first or last sign of the prompt it was typed at (a Bot's own thread, which gets one
  line and no later one, takes any such line, and a child's return in an unmarked shell); what is queued for the next
  message is brought up to date each time the shell reads a line again, and when the
  watch ends; a command that exits its shell has ended, unless the
  shell read a line again before (an `exit` typed later is not the command's); after
  Ctrl-Z a prompt ends nothing; after 120 s it is queued as still running, as
  pending context that starts no turn, and its end is watched for 24 hours more, then
  taking that note back if no turn read it (a Bot's own thread instead gets its one
  line then, or at the first key typed, and is watched no further); a tab closed
  or a shell that ended before the command did is reported as cut off there, never
  as finished (a zsh run whose shell never
  marked the command says its end could not be told). Escape sequences (erase-to-end-of-line applied at the cursor first), the
  shell's echo and its prompts are dropped (the bracketed-paste marks first, else
  only a leading echo; each line-editor read between the lines of a multi-line
  block is dropped and the next prompt's paste-on mark ends the output, and at the
  end one prompt frame goes at most, its upper lines only while they match, and
  none when the last paste-on mark opens a fresh line, as bash's does, since the
  cut there already left the prompt out), the
  output is scrubbed and then cut
  to the last 200 lines and 16 KB, and a cut drops a leading key body, short lines
  included, that a PEM footer closes,
  and the exit code is the shell's last OSC 133 `D` mark when only the next
  prompt (its height, whatever path it shows) follows it (a mark inside the output is not the run's), else the line
  says the shell reports none; the tab's own mark comes before both. The line (`user_action.terminal_ran_output`, or
  `terminal_typed_output` for a `!` command) fences the command and then the
  output, scrubbed with the same scrubber and with its closers and every prompt
  boundary marker neutralized, between `<<<terminal output` /
  `>>>end of terminal output`. A Bot's own thread (its conductor chat) gets it as
  its `[User action]` line in place of the plain "ran" one; every other chat (a
  plain chat, a conductor mode root, a folder's conductor, a worker) gets it as
  pending context (source `terminal-run`, 24 h) at once. Its frame calls it
  program output, data the agent may quote (`TERMINAL_RUN_FRAME_CONTRACT`, chosen by
  an entry key only this module sets, never by the `source` label), not
  operator context to keep silent about. A run that was typed into is delivered
  when it ends too, with what it had printed by that typing (kept from that moment,
  `run_output_typed_at`) and no exit code, since a later mark may be another command's.
- **When a run has ended: the tab's own mark.** The dock's own Bash writes an OSC 133
  `D` mark before every prompt, with the exit code and an id
  (`handlers/terminal_bash_prompt.py`; how the hook stays is in
  [learn-cron-dashboard.md](learn-cron-dashboard.md), "Terminal input readiness"). The
  transport takes each mark out of the output as it is read (`_take_end_marks`), so the
  id reaches no client, scrollback, log or chat, and counts it for the run
  (`run_marks`, `run_end`). The shell makes the id itself: 16 bytes of `/dev/urandom`
  read with the system's own `od` (`command -p`, never one from the user's `PATH`), on every Bash, never `$RANDOM`. When that cannot be read there is no id
  and no mark, and the second rule decides. It says the id once, with the tab's random
  token, just before it is ready (that is taken out too). A recording, a profile's text
  and a file shown with `cat` do not have that token. An id said before the shell's own
  is replaced by it, and one said after readiness ends all trust in marks for that tab.
  What is left is a program that the user's own profile starts and that is written for
  this: it can read the token, say an id and readiness early, and end a run typed in that
  moment. An id put in the environment would be open to the same program, and to every
  later one through `/proc` on Linux; this one is in no program's environment. Only the shell's
  own variables hold it (`set` shows it). `exec bash` loses it with the hook, a nested
  Bash has neither, and a reconnect keeps the tab's shell, id and count. A recording holds none: another tab's
  has another id, and this tab's own output never has its marks. The marks go to the
  terminal itself, and none is written while the shell's own output goes elsewhere
  (`exec >file`) or from inside a function (a `cd` that runs `$PROMPT_COMMAND`; starship's
  own is let through). Bash writes
  one mark for each complete command, a blank or comment line included, so a run of N
  lines writes at most N. The run is over (`run_marked_end`) once there is a mark for
  each line sent, or, with fewer, once the line editor has taken every line sent
  (`run_lines_taken`), reads a new one after the last mark, has taken none since, and the
  output is quiet (its paste marks say so, Bash 5.1+). Part way
  through a block (`run_part_done`), output is not quiet while the PTY reader waits for a
  slow browser (`output_busy`), the quiet time starts again after it, and a key typed or a
  tab closed in that time ends nothing by the prompt: the one known then may be between two
  lines. A run with no mark of ours never meets this. Typing settles a run that has fewer (`_settle_run_end`): a key while the
  shell's editor reads, or a line sent under a run of several lines, and no later mark
  completes it, since that may be a later command's. An answer typed into a running
  command of one line changes nothing: the next mark is its own. The output ends at the mark, so no
  prompt is looked for. What the tab holds then is kept with the mark (one copy a tab, at
  most the scrollback and one read) until the run is read, so a prompt hook that prints more
  than the scrollback does not push it out. "Paste marks" below are the line
  editor's: Bash 5.1+ writes them unless the user turned them off.

  | Command | Our mark came | Paste marks | Ended | Exit code |
  |---|---|---|---|---|
  | One line: plain, loop, `$(...)`, comment, `read` or `sudo` answered | yes | either | at the first mark | known, unless another prompt hook runs before ours (direnv; starship and bash-preexec keep it) |
  | One line that asks (`read -e`) or is unfinished, also once answered | no, or not counted | either | no | - |
  | One line Bash refuses before it runs (`!x`: event not found) | no | either | no | - |
  | N lines, each a command | N marks | either | at mark N | the last one's |
  | A loop, function or here-document over several lines | fewer than N | yes | the editor has taken all N lines and reads again | the last one's |
  | The same | fewer than N | no (Bash before 5.1, macOS 3.2) | no: a missed turn | - |
  | A block whose last line asks, or where `read` (not `read -e`, whose line the editor takes) or a program takes a later line of it as input | fewer than N | either | no: a missed turn | - |
  | Any that may leave work behind: a lone `&`, `>(` or `<(` in its text, quotes included (`cmd &`, `(cmd &)`, `make > >(tee log)`) | not counted | either | by what the terminal shows, so no; a plain command with a quoted `&` does | not known |
  | Any that changed `$!` (a function that starts a job), or in a shell whose own output or errors go through a reader (`exec > >(tee log)`) | no | either | by what the terminal shows | not known |
  | Ctrl-Z was typed into it, or the mark says it was stopped (128 + `SIGSTOP`, `SIGTSTP`, `SIGTTIN` or `SIGTTOU`, as after `kill -STOP`); a command that really exits with such a code too | any | either | no | - |
  | It exits its shell | no | either | with the shell; a Bot's own thread hears that the tab closed | the shell's |
  | Any, the hook lost before the shell was ready | - | - | it is never typed (#7657) | - |
  | Any, no random source, a `PROMPT_COMMAND` array before Bash 5.1, text chained behind our line there (`&& history -a`), `set -T`, or `BASH_XTRACEFD` with `set -x` | no | either | by what the terminal shows | another tool's mark, else not known |
  | Any, the hook lost after that (`exec bash`) | no more | either | by what the terminal shows | another tool's mark, else not known |

  A run that may leave work behind ends by the second rule alone: the end of its line is
  not the end of its work or its output, and a missed turn is the safe side. The text
  search is plain and reads no quotes; what it does not see (a function, a prompt hook)
  changes `$!`, and then no mark is written for the rest of the tab. A job another
  program starts (`bash -c 'x &'`, a daemon) is not known. The mark has no exit code when a tool runs our line after its
  own code and keeps no status we know (starship and bash-preexec keep one).
- **One turn starts for it** (decided in `docs/decisions/2026-12-24-the-agent-continues-by-itself-when-a-terminal-command-the-user-ran-ends.md`;
  `dashboard/terminal_run_wake.py`, the same
  `enqueue_or_run_prompt` path as a workflow's follow-up: an `inject` row,
  `injectKind: terminal_run`, drawn as a "Command finished" note). The queued entry is the
  record: a turn that starts first (the user's message, a queued one) takes it, and
  then none starts, so an output never has two. It waits a second, so runs that end
  together share a turn, and until the chat is idle: no turn, queued message, open
  approval or question (a card its turn went on without is not one), sub-agent holding
  messages, or Pause. A person's Stop holds
  the runs sent before it, in every tab of the session and with or without a turn
  running (`terminal_run_wake.hold`, a mark on the `Run` each terminal tab keeps from
  its opening); the person's next message in the dashboard
  lifts it, a turn the gateway or an agent starts does not. A batch is held only if
  each still-queued run is. While held, at a spent usage limit, or when the tab
  was closed under the command, no turn starts and a row says the output goes
  with the next message (`terminal_output_waiting`). Discarding the conversation
  without replay drops its terminal output and owed turn, in every tab of that
  session, and so does binding the chat to another session. A closed chat,
  a stopping gateway and a restart start none. The turn has no user authority and takes the chat's own approval mode, like
  every other turn (`2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`);
  the output approves nothing.
- **When nothing is delivered.** A note the queue refuses (full, or still credential-shaped)
  is said in a notice row in that chat (`gateway_notice`'s
  `terminal_output_not_queued_full` / `_secret`, so it reads in the dashboard's
  language). A copied or failed run, or a tab that is not
  read, sends no output, and outside a Bot's own thread a row says so
  (`terminal_output_not_read`). A
  `!` command is told only with its output, and a tab that is not this chat's, a
  ConPTY or Session Environment tab, or one already watched is not read (the plain
  line, as before). The watch keeps the chat it started for: a chat closed and
  opened again under the same key during the run gets nothing. The watch lives in
  memory.
- **Only the owning thread.** Apart from a run's output above, the card's recorded
  `slot_key`, or the route's slot, must be a Bot's own pinned thread (`is_crewmate_thread`); a card or a command
  in the main assistant's chat, a worker's or an app's tells nobody new, and the
  miss is logged at debug. Lines live in memory.

**Adding abilities to a Bot** (`kiro_crew.mate_worker_kit`, owner-only
`GET/PUT /api/agents/{name}/worker-kit` and `POST .../worker-kit/preview`,
handler `dashboard/handlers/member_worker_kit.py`): the owner picks another
agent, and its `mcpServers` (with `autoApprove`), `resources`, `skills`, the
`allowedTools` for servers the add writes, and the `tools` selectors for those
servers are unioned into the Bot's file, governed before the write. The same
add runs for a Bot an app just made when its `ctx.members.create` names one of
the app's own agents (App Kit level 63,
[app-kit-platform § 54](app-kit-platform.md)), with no `without_write_fallback`,
judged and applied on one plan, and refused when it would grant anything (an
approval the file did not hold, `runs_unasked`, or a grant-only tool setting);
its Security Event Log row then names `app:<name>` and source `app_context`
(`apply_reporting`'s `caller` and `source`) instead of the owner and the
dashboard. The add
is purely additive: anything the file or the worker base already has is skipped,
never replaced. The one exception is the file's `prompt`, the Bot's single
**behavior directions** slot, which the worker merge appends after the worker's
source-defined prompt: an agent whose own spec names a prompt writes that prompt,
minus any opening text the worker base already carries (`_directions_of`), over
whatever the slot held; an agent with none leaves the slot alone. The preview
shows the text (`directions`) and a `prompt` row, `added` into an empty slot,
`replaced` over other directions, `skipped` when they match; the slot records no
source agent. There is no kit record and the file does not track the agent; the
file is the sum of what was added to it. A new Bot's file is minimal
(`mate_config.write_mate_config`): its name and empty additions, written without
reading any agent file, so everything it can do at first comes from the worker
base. An instance import writes that same minimal file for each imported Bot
whose `kiro_agent` is its name (`portability_bot_crewmates.restore_crewmate_files`),
never a file from the archive: the archive carries no crewmate file, because one
can hold grants and launchable MCP servers. It calls
`write_mate_config(name, only_if_absent=True)`, which makes `write_mate_spec`
check under the owners lock it already holds that no file is at the path and
write nothing when one is. The file is staged and then published by
`owner_only_files.publish_staged_once`, the tree's one stage-then-link publish, all
under the owners lock, so a file that appears after the check
is not replaced either. On Windows it is published by `os.rename`, which refuses a taken
name there and needs no hard link. Where the filesystem has no such publish (one with
neither hard links nor an atomic no-replace rename; a mount without hard links that
keeps files readable by others)
nothing is written and the part is `not_written` with `write_failed`, while the
import goes on with the other Bots. An existing file (this instance's or another's)
stays byte for byte. Whether a file already at an imported Bot's name counts as the Bot's own
(`kept`) is the own-file rule of `portability_bot_crewmates.restore_crewmate_files`. A
file whose owner record names another data home (`mate_config.crewmate_file_foreign`)
is never own or free, minimal or not. A user-level agent file of the Bot's name is
checked first and decides the part on its own (below). Otherwise an owner record that
cannot be read fails the write before the path is checked (`write_mate_config` reads
the record first), so the part is `not_written` / `write_failed` whether or not a file
is there. With a readable record, a file is the Bot's own when its name is in
`owned_names` (the names of the Bots this install had as the same Bot before the import,
not their slugs, since a crewmate file is named by the Bot's name and two names can
derive one slug); or when
the file is minimal (`portability_bot_types.is_minimal_crewmate_file`, read through
`crewmate_file_state`: `name` is the Bot's and every other key holds the empty value
of its own type, so the boot migration's shorter file counts as well as
`mate_config.minimal_mate_spec`; it grants nothing whoever wrote it); or when the
owner record already names this data home (`mate_config.crewmate_file_recorded_here`,
a pure read, unlike `crewmate_file_on_record`, which would record a file the
just-installed roster binds) AND this install had neither config file before the import
(`fresh_home`), so a backup restored into a fresh data home on the same machine keeps
its own file. Any other existing file is `not_written` with `held_by_other_bot`. That
includes the first crewmate's boot-time file on a host whose user-level Kiro MCP
config names servers the default agent keeps: the boot migration seeds it from the
default agent, which carries those servers
(`mate_config_migration._default_template_file`), so it is not minimal and a Replace
with the settings picked onto such a newly booted install (it has a `config.json`, so
the archive's `mate` lands as a Bot not here as the same Bot) reports the archive's
`mate` held, while on a host with none the seeded file is minimal and `kept`. A Merge
that keeps this
install's `config.json` judges a Bot it would add by the same rule before it adds it
(`crewmate_name_held`, where an owner record that cannot be read counts as
`held_by_other_bot`) and does not add a Bot whose name is held; the scan runs for
every archive name, but what it finds never stops the same Bot. A Replace keeps a live
`config.json` unless the settings are picked (`include_settings`). A Replace that
keeps it over the archive's decides the roster by the Merge's step, with the same scan.
A Replace that
installs the archive's `config.json` (the settings are picked, or this install has
none) takes the archive config as given and rewrites nothing in it, and a Merge into an
install with no `config.json` installs the archive's, with each Bot its
`config.local.json` adds or re-identifies entered (`merge_roster_step` then imports
its whole roster; when that install fails, no Bot is imported and each is
`config_rejected`); neither runs that scan. In the table a fresh data home had neither
`config.json` nor `config.local.json` before the import; the same Bot was here before it (`owned_names`); a
Bot not here as the same Bot lands in an install that has a `config.json` but not this
Bot (another Bot of that name may be there); and a Bot new here lands in an install
whose config lacks the name. Each cell is the `crewmate_file` status / reason
of an archive Bot whose `kiro_agent` is its name; in the last column, for a Merge and
for a Replace that keeps the settings,
it follows the roster step's row, "added", or is that row, "skipped" with its
reason. `test_portability_bots_crewmate_table.py` runs the import for every cell and
checks that this table says the same:

| At the Bot's name before the import | Fresh data home (Replace or Merge) | Same Bot here (Replace or Merge) | Replace with the settings, Bot not here as the same Bot | Merge, or Replace that keeps the settings, Bot new here |
|---|---|---|---|---|
| no file, owner record readable | `written` | `written` | `written` | added, `written` |
| minimal file, no owner entry or one for this data home | `kept` | `kept` | `kept` | added, `kept` |
| file with additions, no owner entry | `not_written` / `held_by_other_bot` | `kept` | `not_written` / `held_by_other_bot` | skipped `held_by_other_bot` |
| file with additions, owner entry for this data home | `kept` | `kept` | `not_written` / `held_by_other_bot` | skipped `held_by_other_bot` |
| any file, owner entry for another data home | `not_written` / `foreign_owner` | `not_written` / `foreign_owner` | `not_written` / `foreign_owner` | skipped `foreign_owner` |
| any file, owner record unreadable | `not_written` / `write_failed` | `not_written` / `write_failed` | `not_written` / `write_failed` | skipped `held_by_other_bot` |
| no file, owner record unreadable | `not_written` / `write_failed` | `not_written` / `write_failed` | `not_written` / `write_failed` | added, `not_written` / `write_failed` |
| user-level agent file of that name | `not_needed` / `user_agent_named`, notice `runs_on_user_agent` | `not_needed` / `user_agent_named` | `not_written` / `user_agent_named` | skipped `user_agent_named` |

Every `not_written` cell puts `bots` in `refused_merges` and gives the Bot an `items`
line saying its crewmate file was not written (for the first 200 Bots by name; the
rest are only counted, [config](config.md)). Every skipped cell puts `bots` there
too: that Bot is not here after the import. The file at the Bot's name is left byte
for byte in every cell but `written`. Where the part is `not_written` for a reason other than
`user_agent_named` and a crewmate file is at the name, the Bot is in the installed
roster as its own agent and resolves to that file, so it runs with that file's grants.
A Replace that keeps the settings also puts `bots` there when a Bot this install keeps
lost its memory store to the replace ([config](config.md)).
A Replace that installs the archive's `config.json` and a Merge into an install with no
`config.json` keep an archive entry whose
`kiro_agent` names another agent as given, so no cell applies to that Bot: its part is
`not_needed`, whole, and it runs on whatever that agent name resolves to
([security](security.md#bots-in-an-instance-export-and-import)). A Merge or a Replace
that keeps
this install's `config.json` adds such a Bot as its own agent (`merged_entry`), so it
is a Bot whose `kiro_agent` is its name and the last column applies; a same Bot it
keeps stays on this install's entry.
The owner record is read by `mate_config._read_owners` through
`_read_owner_bytes` (a pinned parent, a no-follow open of a regular file only, without
blocking, at most `MAX_OWNERS_BYTES`) and decoded as strict UTF-8. The import decides
from that record whether an existing crewmate file, which can carry grants, is a Bot's
own, so a link, a FIFO, another non-regular file or an oversized record at
`~/.kiro/mates/owners.json` is an unreadable record (`MateConfigError`) and the file is
never adopted: a plain read would follow a link to whatever JSON it names, and would
wait forever for a writer on a FIFO, hanging an import whose data home is already
written.
No writer stores a record over `MAX_OWNERS_BYTES`. The three writers
(`write_mate_spec`, `_record_unowned_file` and `restore_mate_config`) build the record
with `mate_config._owners_bytes`, which counts the bytes the file will hold
(`atomic_write.text_bytes`, CRLF where text mode writes it) and raises
`OwnerRecordFull` (a `MateConfigError`) when they are over the limit. The bytes are
built before any file changes and are the bytes written, so a write that would pass
the limit changes nothing: `write_mate_spec` raises before it writes the crewmate
file, `_record_unowned_file` answers `False`, and `restore_mate_config` puts nothing
back.
The name must be safe first (`portability_bot_types.safe_path_component`:
no slash, backslash, NUL, `:`, `<`, `>`, `"`, `|`, `?`, `*` or control character,
no leading dot, and not a Windows reserved device name: `CON`, `PRN`, `AUX`, `NUL`,
`COM1` to `COM9` or `LPT1` to `LPT9`, in any case, with or without an extension),
`mate_config_path(name)` must sit
directly inside `mate_agents_dir()`, and it must not be a mate service name
(`unsafe_name`); a `MateConfigError` is reported (`foreign_owner`, `write_failed`),
never raised. A Bot whose name a user-level agent file declares
(`mate_config.user_agent_named`, read with the spec pins of the import's own config
view, `user_agent_named(name, pins=...)`, so the check never loads the config through
the loader's write-back) gets no crewmate file: it runs on that file whatever the
import writes, because a user-level file of that name wins
(`mate_worker._mate_file_on_disk`; main's rule, from #23010 and #24894). Its part is
`not_needed` with reason `user_agent_named`, which is whole, when this install had the
same Bot (its name is in `owned_names`) or had neither config file before the import
(`fresh_home`): a legacy template crew the agent sync wrote, restored onto its own
install or into a fresh data home on the same Kiro home, runs on the person's own
agent as before. A Bot accepted only through `fresh_home` also gets the notice
`runs_on_user_agent` (`restore_crewmate_files(notices=...)`), so the import says the
new Bot runs on the user-level agent of its name rather than on a file from the
archive; the notice names no file, because the declaring spec may be `<name>.md` or a
file of another stem. Any other Bot of that name is `not_written` with
`user_agent_named`, and a Merge or a Replace that keeps this install's `config.json`
does not add
such a Bot: one whose name is free here is skipped `user_agent_named`
(`crewmate_name_held`) unless an earlier roster check finds another reason, and one
whose name an entry here holds gets the taken name's reason (`name_taken`, unless its
entry has no `member_id` or does not validate; [config](config.md) lists them, and the
three cases that judge no Bot). A Replace that installs the archive's `config.json`
keeps such a Bot in the roster and reports it
not whole, and nothing is renamed. The
export lists the Bots whose crewmate file was not minimal
(`crewmate_files_customised`), and the import's
`portability_bot_crewmates.crewmate_file_notices` gives each of them whose file THIS
import wrote (status `written`), and each Bot new to this install whose kept file is
minimal (`_minimal_file_bots`, from the crewmate step's own `minimal=` set rather
than a second read), the notice `starting_abilities_only`: the Bot arrives with the worker base only, and abilities
added on the exporting host can be added again here. A preview writes nothing and lists each `added` and each `skipped` item,
plus every auto-approval the add writes
(`allowedTools` rows, from any of three channels: an `allowedTools` entry, a
server's `autoApprove`, and an `mcp` or unscoped built-in allow in `permissions`,
which the worker merge writes into the worker's `allowedTools` as
`mate_spec_policy.mcp_allow_refs` or `kas_tool_view.builtin_allow_tool`'s tool
name unless the worker base already grants it) and every tool the template newly
excludes. Its `runs_unasked` says whether the add lets a tool run without a
prompt: a newly selected tool that meets one of those grants, or a new
`permissions` allow no `allowedTools` ref expresses (a scoped or excluded one KAS
keeps, an unscoped shell or file one Crew's gate answers itself), or a new
unscoped built-in allow, whose tool name lands in the worker's list; a `deny` or
`ask` rule never counts. The apply needs the preview's `revision`
(`_plan_revision`, binding the file and the result shown) or answers `stale_revision`. Each approval row an apply writes is recorded as granted again (see *A revoked approval stays revoked*); when the worker base cannot be read at that moment, a `permissions` allow re-grants nothing, since the preview leaves out the ones the base already grants. The template's
`excludedTools` join the file's, and its `hooks`, `permissions` and
`toolsSettings` are layered into the file (`mate_worker_kit._carry_policy`), less
every hook, rule and tool setting the worker base already holds
(`mate_spec_policy.without_held`: Crew's own and the user's hooks reach the
worker through its base), and
listed as `hooks` / `permissions` / `toolsSettings` preview rows, one per hook,
rule or tool entry; they run on the Bot's worker only. Before either gate, a
grant-only `toolsSettings` key the Bot's worker already grants is left out of
the copy (`mate_worker_kit._without_held_grants`,
`mate_spec_policy.HELD_GRANT_SETTINGS`), proved against the worker the Bot runs
once the add lands: the base and the template merged without it, less the tools
the Bot's file excludes and the approvals its owner revoked (stripped after the
merge, as `resolve_worker_spec` does): `web_fetch.trusted` when the worker's own
`allowedTools` derive a bare `web_fetch` allow (`allow_granted_by_spec`), and
`subagent.trustedAgents` when every entry is a literal name that a carried
`subagent` allow with no `exclude` lists in its `match` (a pattern is never
proved covered). Before that, a tool the agent sets under two or more kiro-cli
spellings of one alias group (`shell` and `execute_bash`, `write` and
`fs_write`) is folded into one entry under the key kiro-cli reads first
(`mate_alias_fold.fold_alias_settings`), keeping the stricter value of each
key: the union of deny lists (`deniedCommands`, `deniedPaths`,
`web_fetch.blocked`), the intersection of grant lists (`allowedCommands`,
`allowedPaths`, `web_fetch.trusted`, `trustedAgents`; a spelling that does not
set one grants nothing), the narrower `availableAgents` (one spelling's list
when the other sets none), `denyByDefault` when either sets it, and
`autoAllowReadonly` only when every spelling sets it. A write `fallbackAction`
counts as kiro-cli's default `"interactive"` on a spelling that does not set
it: `"deny"` on any spelling wins, otherwise every spelling must give the same
value (left out when none sets it), and a disagreement is refused by name.
A deny is read as the gate reads it (`kas_permissions._write_falls_back_to_deny`:
any case, or a value that is not a string), and the fold writes it as `"deny"`.
When the request carries `without_write_fallback: true`, a disagreement with
no deny folds to the first value other than `"interactive"` instead, and the
check of what the worker keeps leaves it out as it does an unshared value,
recorded in `left_out` under the folded key. Any other key is kept
only when every spelling sets it the same. The fold never allows a call that
either spelling alone would not; a key it cannot combine (a different value
with no rule, a value of the wrong type, an entry that is not an object) is
refused by name as `toolsSettings.<first spelling>.<key>`. Unlike
`mate_spec_policy.fold_shell_settings` (upgrade and repair, which reproduce
the spelling kiro-cli ran under), Add abilities keeps only what every spelling
grants, so a folded worker can be narrower than an ordinary kiro-cli session
of the agent, never wider. A fold shows on
that tool's own `added` `toolsSettings` row as `merged_from` (the spellings),
one muted line under the row's name; it adds no row of its own. Nothing is left out when the revoked
approvals cannot be read. Each one
left out is a `skipped` `toolsSettings` row
("Already has", id `<tool>.<key>`), so the worker behaves as the agent declares
and no prompt appears or disappears. This runs at kit time only: the worker
merge still refuses `web_fetch.trusted` in a file, so a hand-edited one fails
closed at session start; a `subagent.trustedAgents` no allow covers is carried
as written. Owner decision:
`docs/decisions/2026-11-07-add-abilities-leaves-out-a-grant-the-worker-already-holds.md`.
The worker carries the `toolsSettings` keys of
`mate_spec_policy.CARRIED_TOOLS_SETTINGS`, the same ones an ordinary KAS session
of that agent applies: shell `deniedCommands`, `allowedCommands`,
`denyByDefault` and `autoAllowReadonly`, read and write `deniedPaths` and
`allowedPaths`, the write tool's `fallbackAction`, `web_fetch.blocked`, and
`subagent.availableAgents` and `trustedAgents` under the `subagent` spelling
only. `subagent.autoAllow` and `subagent.defaultAgent` are carried as written
too (`mate_spec_policy._CARRIED_INERT`): neither KAS nor kiro-cli's documented
sub-agent settings read them, so an ordinary session of the agent ignores them
and the worker does the same. So are `use_aws.allowedServices` and
`use_aws.autoAllowReadonly`: kiro-cli reads them, but no engine on a Bot's
worker does (KAS has no AWS tool and no `toolsSettings` slot, and Crew's
`autoAllowReadonly` readers are shell-only), so the worker behaves as an
ordinary KAS session of the agent; `use_aws.deniedServices` is still refused by
name, and a Bot moved on upgrade counts `use_aws.allowedServices` as a grant
(`mate_restriction_carry._GRANT_ONLY_SETTINGS`), as does the Kiro CLI helper
check: a helper whose own spec sets it for a tool its Bot holds is refused, as
one that sets `autoAllowReadonly` already is. Owner decision:
`docs/decisions/2026-12-01-an-agents-aws-tool-allow-and-grant-settings-no-longer-block-it-on-kas.md`. Crew's gate answers the shell keys, the `allowedPaths` and a write
`fallbackAction` of `"deny"`, whose `spec-write-allowlist` row refuses every
write-tool call of the worker's own agent that no usable `allowedPaths` entry
covers, unasked; KAS turns `trustedAgents` into a `subagent` allow. A write
`fallbackAction` value KAS's translation does not apply (anything but a deny and
the default `"interactive"`, such as `"allow"`) is refused by name, and so is
every other key (`fallbackAction` on another tool, `web_fetch.trusted` in a
file, a key Crew does not know). A shell
`allowedCommands` or a read or write `allowedPaths` is carried whole even when an entry of it is one Crew
cannot read, since that entry grants nothing and the call asks. A
`deniedCommands` list is carried whole too. When an entry of it is one neither
KAS (a glob in the entry's `permissions`) nor the gate (`kas_spec_denies._refusable_deny`)
can judge, such as a top-level `a|b` (it reaches KAS as one glob per branch,
`kas_deny_alternatives`, but those globs are narrower than the entry's own regex,
which anchors only its outer ends) or an entry in syntax Crew does not read
(`\p{L}`), the worker's projection
records those entries under the Crew-only `_crewShellUnjudgedDenies` key
(`kas_spec_denies.with_unjudged_denies`, set for `kirocrew-mate-worker` only),
the session handle stamps them on its own agent's requests
(`AcpEvent.spec_unjudged_denies`), and the gate's `spec-unjudged-denies` row,
placed with the deny rows, refuses every shell call of that agent that is not
read-only (`gate_spec_tiers._command_is_read_only`). A grouped alternation such as
`(a|b) .*` or a repeated group `(a|b)+` reads alike in Rust and in Crew's reader,
so the gate judges it per command and against the whole line (`spec-denies`);
because that judge reads only pieces that end at a word and the line whole, the row
still holds a command such an entry matches by any leading piece, or cannot tell,
unless `spec-denies` refused it
(`kas_tool_view.unjudged_denies_for_command`, `allowed_commands.denied_text_match`).
The same holds for any judged entry whose text holds one of
`UNGRANTABLE_COMMAND_CHARS` as regex syntax: a `$` assertion past the end anchor
(`touch [a-z]+ .*done($)`) or a named group's `<` and `>`
(`Pattern.syntax_ungrantable`, which a branch's `|` sets too).
An entry that writes one of `UNGRANTABLE_COMMAND_CHARS` in any branch or class
(`(yes|rm [a-z]+;.*)`, `x[;a]y`, `rm .*;.*`) is not judged
(`Pattern.writes_ungrantable`), however plain its other branches, and holds every
such call. The row refuses rather than asks
because a worker runs under its Bot's Permissions, and under Trust an ask is
answered for the person; no gate result forces a person's answer
(`hooks.confirm_tools` only withholds a grant). An ordinary session with the
same spec keeps asking, as before. The preview and the kit view return those
entries as `unenforced_denies`, and the pane names them as written, in code font,
under one sentence saying this Bot refuses every command that is not read-only;
the finished add adds where to see the list again (this section), and the
section shows it while the file holds one, naming the control that lifts it in
the words its row shows: **Remove** on the terminal's blocked commands under
**Tool settings**, in the Abilities section's Added band, with the config file
only as a second way. It names no file key, and never says the control is above:
the same pane shows after an enroll, outside the Abilities section. Owner decision:
`docs/decisions/2026-11-13-a-bots-worker-carries-the-agents-tool-grants.md`
(`test/test_mate_worker_carries_tools_settings.py`).
Every gate-readable deny that KAS does not carry travels in the same worker
record as an object containing `key`, the raw `entry`, `conditional`,
`past_bound`, and `whole`. The same objects travel through the session handle
and `AcpEvent.spec_unjudged_denies`; the existing Crew-only key is stripped from
KAS's wire payload. Classification never comes from entry text. The session
notice pipeline serializes these objects as JSON across its `list[str]` API,
then formats them only in `spec_keys_notice`. Both gate rows use
`platform.spec_denied_gate.shell_denies_match`: a match is refused by
`spec-denies`, a definite no-match keeps the normal approval policy, and an
unknown result holds a worker's non-read-only command at `spec-unjudged-denies`.
The judge reads each command of a plain chain and the whole line, each entry
anchored at both ends as kiro-cli reads it; a match in either refuses, and a
definite no-match needs both
(`2026-12-19-a-shell-deny-regex-also-refuses-a-command-line-it-matches-whole.md` in `docs/decisions/`).
Unknown includes redirects, commands it cannot split that no entry matches whole,
chains containing `#` or `[[`, a whole-line read the match budget cannot finish,
and non-ASCII commands against ASCII-only patterns. The preview and the kit view
return these conditional entries as `conditional_denies`, apart from `unenforced_denies`
(`mate_spec_policy.conditional_denies`), and the pane names them in a second
group, "Blocked commands it can check only in simple form", under a sentence
naming the command shapes the worker then refuses. Truly unjudged entries still
hold every non-read-only command. Ordinary sessions continue to refuse only
definite matches. On a Bot's worker (`kirocrew-mate-worker`) the session-start
notice (`spec_keys_notice`) says the worker refuses those commands unless they
are read-only, instead of "no effect" or "runs without a refusal"; an ordinary
session's notice names what still runs without a refusal.
A named bundle (`policies`) beside the agent's `rules` is left behind and the
rules are carried, as the upgrade path reads it: KAS's projection leaves a
bundle out, and a bundle only expands into allow rules, so leaving it narrows.
When a Bot's own template policy names one (`mate_spec_policy.layer_policy`),
the bundle is left out and its `deny` and `ask` rules land; an `allow` beside it,
or a new `allow` layered onto a file whose own block names a bundle, refuses the add as `permissions (allow rules beside a policies bundle; write them out without the bundle, or use allowedTools)`.
The add is refused,
with a `detail` naming the field: `template_restrictions_uncarried` when one
cannot be kept exactly (`uncarried_restrictions`, `toolsSettings.<tool>` for
one tool's entry, `permissions (<why>)` with KAS's own reason for a block it
would refuse whole, `kas_tool_view.permissions_block_refusal`), and
`template_policy_backend_unsupported` when the
Bot's worker backend (`mate_worker.crewmate_worker_backend`) is not KAS. An apply that changes the file's hooks, permissions or tool settings
reloads the Bot's live workers onto it (`crewmate_worker_reload`, a busy
one at its turn end), since a live KAS session keeps the batch it registered.
An apply that copies a gateway-routed server (the rewriter's own rule over
`mcp_gateway.stub_servers`) writes the file inside the gateway's overlay refresh,
as the capabilities change card's save does
([mcp](../../architecture/mcp.md#bot-overlays)), and reloads the workers the same
way; when the refresh does not publish that server's stub, it restarts the MCP
broker alone on the saved settings (a Share press's restart: open chats keep their
conversations), and it answers `gateway_restart_required: true` only when that
restart does not bring the server up either.
Other refusals: `not_a_mate_file`,
`template_unreadable`, `template_required`, `revision_required`,
`invalid_spec`, `413 spec_too_large` when the file would grow past what the
agent file reader opens (`hooks.MAX_FILE_BYTES`, counted on the bytes the save writes, where a newline is two bytes on Windows; `detail` names the largest
field, a server by name, `file` says where the Bot's file is, and nothing is written), and `503 capabilities_unavailable`
for a GET whose read did not finish in time. Each code reads as a localized sentence
(`components/crew/workerKitErrors.ts`), never as the code. A
`template_restrictions_uncarried` whose `detail` is only the write tool's
`fallbackAction` (any write spelling) offers **Add without auto-run writes**: a preview and
apply that send `without_write_fallback: true` leave that key out of the bot's
file (only a value the worker refuses; a carried deny stays), so a write no
`allowedPaths` entry covers is answered by the bot's approval mode (it asks
unless that mode skips asking), and list it in the preview's
`left_out`, whose tool row reads "<tool> (without auto-run writes)". The agent's
own file is not changed. A second line names the field to set to deny in the
agent's file, whose path Customize > Custom agents shows (no dashboard screen
edits `toolsSettings`), and the retry button reads **Try again after editing**.
The surface is **Add
abilities** in the editor's Abilities section (`components/crew/WorkerKitPane.tsx`,
only for `mode: "mate"`): picking an agent previews at once. A `stale_revision`
or `revision_required` apply makes a fresh preview for the same agent and keeps
the reason above it, because re-picking the same agent fires no change; a failed
preview offers **Try again** and **Cancel**. A finished add says so under the
picker ("Added N to <name>."), says a gateway restart is needed after an apply
that answered `gateway_restart_required`, and when it granted auto-approvals it says those
tools now run without asking and offers **Open Approvals**, a button with an
opaque `--bg-elevated` fill and a `--border-strong` edge so it reads on the green
tint before any hover. Its rows name items through
`components/crew/workerKitLabels.ts`, grouped by kind in a fixed order under a
counted heading, added before skipped (`components/crew/workerKitGroups.ts`),
each change word a badge tinted by its hue with a hue-coloured glyph, the word
itself in `--text`; a tool selector reads as what the worker can use ("Can use
every jira tool"). An add changes the file, and the Bot's gateway overlay when
it copies a gateway-routed server and the gateway's refresh applies: a running
worker keeps the abilities it started with unless the add reloads it (above), since
`acp/harness/kas.mate_worker_projection` reads the file at session start. Every "Built from" shows a template's name, never an id
(`components/crew/builtFromName.ts`); a Bot that owns its file shows the
generic "Mate" label (`builtFromName.mateAbilitiesLabel`). The Abilities
section and its Tools / MCP Servers / Skills / Resources lists read one set,
the WORKER's merged rows (`mate_capabilities.worker_summary`, the view's
`worker.rows`); a skill row carries no label, and the pane names a `skill://`
row with the preview's own `workerKitLabels.skillLabel`. Every other resource
the worker loads (one that is neither a catalog skill nor `skill://`) is a
`resources` row, so a `file://` resource an add copied in is listed with a
Remove of its stored `resources` row. The Customize > Bots roster
(`pages/kiroCrewAgentsPageRosterLabels.ts`) names bindings the same way and
shows **Memory store** as "Private to this crewmate", "Shared" or "Open to
check".

**Existing Bots move at startup** (`kiro_crew.mate_config_migration`, off
the loop before the slot restores, never gating readiness). Every Bot whose
`kiro_agent` does not name its own file is a candidate
(the 2026-10-28 owner decision in docs/decisions, every Bot on a user-level agent moves to the conductor
supersedes the 2026-10-27 entry). A binding with an empty `member_id` is not a Bot
(an old `assistant`, the built-in `kirocrew-conductor`): skipped silently, except a used
row a person or a package sync wrote on a user-level spec Kiro Crew does not own. Such a
row (`source` `kirocrew`, `package` or `aim`; not `default`, the default agent, a legacy
built-in or an app's row) whose DM thread holds a turn (the evidence the synced-crewmate
prune keeps a row on) is first given a `member_id` and its own V2 store
(`_move_with_identity`, `provision_member_memory(upgrade=True)`) once its Bot file is
written and proven, published together with its repoint in one compare-and-set (a failure
before that publish retires the allocation), the id allocated as the upgrade allocates it
so it keeps the name-derived slug its DM binding and member directory already use; a row
that stays keeps the memory it had. A conversation from before the move keeps the template
and store its own record names, so the notice says a new chat starts on its conductor, and
the agent the Bot ran on stays one a kiro-cli start is checked on
(`moved_from_agents`, read from the ledger's `threads.<name>.from`). A row never chatted
with is left for the prune. Its roster rows follow the rule for
any row the person did not create: `GET /api/members` ships it with
`dashboard_created` false and the page lists it once `has_dm_message` holds,
and `GET /api/agents` (the pickers) lists it only when its DM thread holds a
message (`mate_worker.is_legacy_binding` names the candidates; no name is
special-cased). Otherwise the search still reaches it.
A Bot already on the conductor (the first Bot) owes no notice and has
no kit; its file is the default template's additions (`_default_template_file`).
Otherwise its source is the agent `kiro_agent` names (a shared template or its
`crew-<hex>` copy), read with its prompt inlined and governed, and the file is
what it adds to the worker base (`migration_file`, via `worker_additions`):
prompt, servers the base lacks with their approvals and selectors, skills, and
its restrictions. Before any write, `plan_move` merges the planned file as a
worker session would (`differences`; `dry_run` is the same as one sentence)
and sorts what differs (`docs/decisions/2026-10-27-every-used-crewmate-moves-to-the-conductor.md`).
A **loosening** keeps the Bot where it is: a grant the worker would gain or a
switched-off server it would start. A `hooks` entry, `permissions` rule (not
allow-only) or `toolsSettings` entry the source adds to the base (except an entry made
only of keys that grant, such as `allowedPaths` and `allowedCommands`, which is no limit;
an entry that also limits, such as `denyByDefault`, keeps its grants as its exceptions) is never a reason
to stay and is never dropped (`mate_restriction_carry.carry_restrictions`, `mate_held_rules.split_policy`):
each one the worker keeps exactly is written into the Bot's file and runs on KAS
(`mate_spec_policy.layer_policy`). A hook written as a hook document (the array
form) is written as the object-form entry Crew fires the same way, with its
`timeout` in seconds as `timeout_ms`, and one switched off (`enabled: false`) is
left out, since it runs nowhere (`mate_spec_policy.object_form_hooks`); an `agent`
action, a trigger with no object-form event and `confirm: true` have no such entry.
A document with a name of its own keeps the name the old agent's `hooks` governance
list knew it by, `<old agent>/<Event>/<name>`, in the entry's Crew-only
`_crewHookName` key (`mate_spec_policy.hook_names`), so a rule written for that
name still applies on the worker; one whose name the list cannot use alone (two of
its documents share it) has no such entry. Its number on the old agent
(`<old agent>/<Event>/<n>`) is not kept: like every carried hook, it is numbered
on the worker. The Bot's own sessions can edit its file, so the key alone names
nothing: the name is honoured only from the Bot-move ledger's rows for that Bot
(`migrated.json` `carried_hook_names.<member_id>`, each a name with the event,
command and matcher of the entry carried for it, `hook_event_governance.carried_identity`,
sealed read-only to every sandboxed process).
The move and the repair write a Bot's rows under the ledger lock with its hold
(`mate_restriction_carry.record_carry`), from the old agent's own documents and
only for an entry the carry wrote, never from a key the file already held; a
failed repoint undoes them with the hold, and a person's release of a hold keeps
them. A repair that leaves the file as it is (nothing missing, or a recheck that
keeps its hold) still drops each row for a name the old agent does not give now
for an entry the file holds.
A Bot's worker session reads its Bot's rows, for the `member_id` its merged
spec was built for, in both readers that judge its hooks by name (the turn's
`crew_fired_spec_hooks` and the sub-agent cover's `kas_target_hooks.session_hooks`;
`mate_restriction_carry.session_hook_names`); every other reader (a user-level,
project or folder agent's turn, a sub-agent target) reads every entry by its own
number, and so does the worker for an entry the rows do not list, one a template
copied included. While the ledger is damaged on disk (a file that cannot be read,
or a row of that Bot of another shape or missing a field), or the session's record
or its member id cannot be read, that name cannot be confirmed: a `preToolUse`
entry whose `_crewHookName` holds a name fails both readers as a spec that cannot be
read does (a gated turn's tool calls are blocked, the cover covers nothing), and
such an entry on another event does not run; a ledger file that cannot be read also
makes every call of a Bot the ledger names ask a person (below). No spec Crew sends
kiro-cli or KAS carries the Bot file's hooks.
Each other one, and every one of a Bot whose
worker backend applies none of them (`applies_restrictions`), is **held** instead,
never written in a form that would stop the worker from starting. A held
restriction is recorded with the capability it speaks about (`migrated.json`
`held_rules.<name>`, with the Bot's `member_id`; the move records it once this
start has written and proven the Bot's file, just before the repoint publishes,
and the repair before it rewrites the file, refused while another instance keeps a
Bot file of that name (`mate_config.refuse_foreign_file`); an unrecordable one
keeps the Bot where it is), and on KAS an `ask` rule for that
capability is carried in its place so KAS sends such calls to Crew. On claude, a
Bot's worker session carries a `permissions.ask` rule for each built-in a held
capability covers, and `mcp__<server>` for each of its servers under a held `mcp`
limit, on every claude session attributed to that Bot, a helper it spawns
included (`mate_held_rules.claude_ask_rules`, read off the event loop by
`acp/client_claude_session._prepare_claude_held_asks` before each envelope and sent by
`acp/client_claude_session._claude_session_meta`; on a shared claude process the session
reads them in `acp/claude_shared_session.ClaudeSharedSession.prepare` and
`acp/harness/claude.ClaudeHarness.session_meta` adds the `mcp__<server>` asks for the
array that start sends), since claude's `default` mode
runs in-project Read, Grep and Glob without a permission request. Under a held `mcp`
limit such a session also runs with `strictMcpConfig` (`mate_held_rules.claude_holds_mcp`),
since its asks name only Crew's servers and a server from the user's own claude
config would otherwise run unasked. A held hook on an
event that sees no call before it runs (anything but `preToolUse`, read from an
array-form entry's `trigger`) is recorded and
named in the notice, but no call falls under it (`mate_held_rules.NO_CALL`). The
`ask` rules the held restrictions need are written before any carried restriction,
so a full policy holds a carried rule rather than drop a needed ask. A held
capability also loses the Bot file's allow rules for it, which makes room; an ask
that still cannot land leaves it with no ask and no allow, so KAS sends the call to
Crew's gate. A held
restriction applies to every identity the session is known by (its transcript
record, the identity this process vouched for, the Bot its agent name resolves to),
so a rewritten transcript cannot hide one. The worker spec a moved Bot's session
runs on keeps no pre-approval (`allowedTools`, a server's `autoApprove`) of a
capability its held limits cover, nor any blanket one (`*`, a glob, `@builtin`)
that would cover it, nor a `permissions` allow rule for it from the Bot's file or the
template, nor, under a held `subagent` limit, a `toolsSettings` `trustedAgents` list (`mate_held_rules.strip_held_approvals`, applied
in `mate_worker.resolve_worker_spec` beside the owner's revocations), so on
kiro-cli and KAS such a call sends a permission request that Crew's gate holds. On KAS
a child the Bot starts under its identity, a named `spawn_run` agent or an
`availableAgents` target, gets the same: its own spec loses those pre-approvals and
gains an `ask` per held capability (`mate_held_rules.held_child_spec`, applied in
`acp/harness/kas.KasHarness.session_extras` and
`acp/kas_subagent_targets._project_target`). A child spec that cannot be narrowed
once the Bot is known to hold limits is refused (`mate_held_rules.HeldLimitsNotApplied`:
the session does not start, the target is not registered), never started with its full
pre-approvals. Each ask is added only while KAS
still reads the child's `permissions` block (`agent_sdk.kas_tool_view.permissions_block_readable`,
which counts rules after each long `match` is split), since KAS refuses an
over-cap block whole, denies included; an ask left out still asks at Crew's gate. Kiro CLI reads a
helper's spec from its own file, so nothing can narrow it there: while the Bot
holds a limit, a helper it starts on Kiro CLI whose spec (the workspace's, else the
user's; the user's is read only when the workspace holds no spec of that name)
pre-approves a held capability, or cannot be read, is refused at `session/new`
with a plain reason (`mate_held_rules.kiro_cli_helper_refusal`, run off the loop
from `acp/harness/kiro.KiroHarness.session_extras`). A held read limit, or one of
unknown capability, refuses every such helper, since Kiro CLI reads inside the
session folder unasked. A helper that pre-approves nothing held starts as before,
and its held calls ask at the gate.
The Bot's worker, its other sessions and other Bots' helpers still start. While
`migrated.json` is complete but cannot be parsed, only the Bots its text still names are held
(`mate_held_rules._ledger_names`, by member id or, for an entry with none, by name); a file whose bytes cannot be read, or one cut off before the closing brace every save ends with (an empty one included; a save cut short leaves it, since `_write_ledger` rewrites the record in place), holds every
Bot. A file that does not parse is read again under the ledger lock first, so a read racing a save sees the saved record. Once a Bot's rules are read, an error matching a call against them holds
that call (`held_for`). A Bot whose worker runs on Kiro CLI
still reads files inside its own folder without a permission request, as any
Kiro CLI agent does, so its notice says that when it holds a read limit
(`mate_held_rules.held_sentence`, `kiro_cli`). A
row
this move gives a `member_id` has its held restrictions recorded under that id.
Crew's
approval gates then never approve a call it covers without a person, except under a
live YOLO, which answers it as it answers any other call (`mate_held_rules.held_for`,
`past_yolo`): the dashboard decision treats it like a card's turn
(no hook auto-approve, trusted pattern, trust-reads, session trust or scoped grant;
the card shows, and under Trust its yes covers that limit for the rest of the session,
in the chat and its sub-agents, `dashboard/session_approvals.py`), and the unattended path (`llm_helpers_parts.tool_approval`)
skips the hook auto-approve rung, asks the caller's approver inside `held_call` (an
`auto` cron's `auto_job_approver` then falls back to its card) and refuses when the
surface has no approver, a READ_ONLY turn (a Side Chat) included. The other approval ladders do the same: the native Slack
ladder (`slack/handler_runtime/permission_ladder.py`), the channel transports'
`messaging.driver.TurnDriver` (which asks its decider inside `held_call`), agent channels (`channel.py`), the shared ladder
`tool_permission.settle` (sub-agents, the task runner; each names the agent its run started, so the Bot
that name resolves to is found for a run whose record carries no member id) and the background approver
(`slack/gateway_runtime/turn_approvals._interactive_approval`) skip every
auto-approve rung but YOLO for a held call and ask a person, or refuse with no one to ask.
A held `subagent` limit also makes Crew's own spawns ask, at spawn admission: every
spawn admitted there whose parent is the Bot's session (`spawn_run`, `spawn_sub_agents`,
`spawn_continue`, `/api/spawn`; the Bot found as the tool gates find it) skips the gate's own YOLO,
`approval_mode="auto"`, Trust and `hooks.auto_approve_subagent_spawn`, and its approval
prompt is a held call, so only a person, or for the Bot's own limit a live YOLO with no
card shown, answers it (`mate_held_rules.held_spawn_limits`;
[subagent](subagent.md), Spawn flow). A
call is placed under a capability by the tool the harness stamped on it
(`toolName`, KAS's `toolId`, claude's built-in; a qualified id such as
`claude#WebFetch` is read under the kiro-cli names `agent_sdk.spec_hooks.spec_hook_tool_names`
gives it) and its ACP kind; a `fetch` call
whose tool was not told falls under `web_search` as well as `web_fetch`. A
call whose capability cannot be told falls under every
held restriction; every other call behaves as before. A restriction is held as
narrowly as Crew can read it (`mate_held_scope`): a hook whose matcher, folded through
kiro-cli's own aliases (`useAws` and `aws` are `use_aws`), names a known built-in no
capability covers (only `use_aws` today) is recorded as `tool:<kiro-cli name>` and
holds that tool's calls only, and strips only that tool's pre-approval in any
spelling (a `toolsSettings` entry on such a tool still holds every call, since a
harness with no such tool reaches what it limits through the shell); a `permissions` deny or ask on `fs_read`/`fs_write` with only a `match`
list, and a read or write `toolsSettings` entry whose one limiting key is
`deniedPaths`, keep those `paths` when every one is absolute after `~` (no variable,
no glob character Crew does not read). Such a limit holds only the calls of that
capability whose target, as written or through any link, is the folder each pattern
starts in (the path itself, or the folder before its first wildcard), lies below it,
or is a folder above it; the call's own folder anchors a relative params target when
the shared extractor permits it. That holds more than a glob matches, never less.
Targets come from the shared `edit_target_candidates` extractor: params paths, every
`patchText` file header and the diff block; an unanchored or truncated result stays held,
and so does a read with an Image entry (`image_paths`, or `paths` in kiro-cli's agent
engine) or a batch entry that names no scanned path, since the extractor does not read those.
A matcher that is a tag, a case variant, an
unknown name or more than one tool, a rule or setting that limits more than paths or
names a relative path, and a call whose target cannot be told (no path, a variable, a
relative path with no folder, a cut-short scan, a link resolution that stalls, a
Windows path with no drive) are
held as before. Records an earlier release wrote wider are narrowed once at
startup from the old agent (`mate_held_rescope.rescope_held_limits`, ledger key
`held_scope_rechecked`); the recorded text must itself name the same tool in its
hook matcher or every candidate path of the same capability. A recorded
`toolsSettings` text names only its tool, so its paths are read from the old agent's file.
It never widens a record, and a Bot whose old agent cannot be read keeps its record
and is tried again. A dashboard card a held limit raised carries a notice naming
the limit (`mate_held_rules.card_notice`, with each complete text redacted at the
call site before truncation, and the final notice redacted too), so
a person under Trust can tell why it asked, and names the "Asks you first" section
of the Bot's Profile tab, which lists its held limits and ends them (left out while
the record cannot be read, since that section cannot load then). The governance ceiling still
governs the merged worker spec. A Bot an earlier release moved without its old
agent's restrictions gets the same carry at startup
(`mate_policy_repair.restore_dropped_policy`, run from `migrate_existing_crewmates`
before the moves). It, the mount repair and the platform-server repair read
and write each Bot file under the mate-dir `agents_spec_lock` that an owner's
Abilities edit takes, so neither undoes the other. A Bot with a held restriction owes one notice in its own chat
(`mate_upgrade_notice.mark_policy_owed`, `upgrade_notice_policy`, delivered after a
moved notice still owed) and one bell note linking to its page
(`mate_thread_wakes._notify_held`, `i18n` id `bot_limits_held`); both say which
limits are held and that the Bot keeps asking. A held hook on an event that sees no
call (`NO_CALL`) never makes the Bot ask, so the chat notice names it apart as one
that no longer runs, and it alone owes no bell note (`mate_held_rules.held_sentence`,
`asks_for`). A save of the Bot's approval mode does not clear a hold, since an
`auto` cron's approval does not depend on that mode. The owner, or a Shared Crew
teammate, ends all of a Bot's held limits from the "Asks you first" section of its
Profile tab (`mate_held_rules.release_held`, under the ledger lock and only while they still
equal the list the page showed; one SEL row). The page shows each text and each `paths` glob with its
credentials redacted (`mate_held_rules._as_shown`, a registered `redaction_paths` sink),
and the release compares the same redacted view. The release
then removes the bare asks the hold wrote into a KAS Bot's own file, keeping any the
old agent states (`mate_policy_repair._without_bare_asks`), and reloads the Bot's live
workers onto the approvals the hold stripped (`dashboard/crewmate_worker_reload.py`).
Otherwise a hold ends only when the
move undoes one it just recorded because its repoint failed
(`mate_restriction_carry._drop_hold`), or when the one-time recheck of a Bot held on
every call, below, finds it no longer needed. Every read-modify-write of
`migrated.json` runs under `mate_ledger_lock.ledger_lock` (a thread lock plus a
`migrated.json.lock` file lock, since two gateways with their own data homes can
share one Kiro home), so one writer cannot erase a hold another records. A sandboxed agent process gets the ledger read-only, so only the unsandboxed gateway writes it ([security](security.md), "The Bot-move ledger is sealed read-only for every sandboxed child"). A Bot whose repoint fails stays on its old agent, which still
enforces its own limits, so the hold the move recorded for it is cleared again,
only when the entry still carries the `member_id` it was recorded under
(`mate_held_rules.drop_held`); the next start that moves it holds them again. A repaired Bot is
checked once (`migrated.json` `policy_checked`). A `permissions` block that names a
bundle (`policies`) beside its `rules` is read as those rules alone: KAS expands a
bundle into allow rules on its own side, so leaving it behind only narrows, and
each rule is carried or held under its own capability (`mate_held_rules._pieces`).
An earlier release held such a whole block under every capability (`ANY`), so one
deny in it made every call of the Bot ask, Trust included; a Bot held on every call
is checked once more (`migrated.json` `held_every_call_rechecked`), and a hold that
read no longer needs is dropped after its deny is written into the file. An earlier
release also held each array-form hook entry, a `*` matcher one on every call, and
that recheck kept such a hold while it listed the Bot, so a Bot held on every call is
checked once more under its own marker (`held_array_hooks_rechecked`), with the same
rules. A recheck whose hold asks for the calls the recorded one asked for (the
same capabilities and paths, however worded) and covers each limit the file
lacks owes no notice: the worker asks as it did. A Bot this release moves is listed under every recheck marker at once: its
carry ran on this build, so no recheck reads it again. The two loosenings are cured
first: a server the source switched off is written `{"disabled": true}`, and a
grant the worker would gain is taken out of the file (`_strip_grants`), so
nothing the old agent lacked is ever granted; the user gets it only through
the capability card (`request_capabilities`, `mate_capability_catalog`).
A `tools` or `allowedTools` entry the old agent held through a broader one of
its own is no gain (`_covered_by_source`, via `mate_worker.covered_by`): `*`
covers every `@server` and `@server` covers `@server/tool`, so a server the old
agent mounted through `*` keeps the `@server` its file spells and stays callable.
A Bot whose file already declares one of its own servers (not the worker base's,
not Crew's own, not switched off) with no `tools` selector for it, while the
old agent the ledger names (`threads.<name>.from`) declared and mounted it
through `*`, gets back the `@server` the move withheld at startup
(`mate_mount_repair.restore_withheld_mounts`, run from
`migrate_existing_crewmates` before the moves). The old agent is read at the
user level, as the move read it; when no readable agent of that name is left
there, it may be a Bot's private copy the move retired, which every Bot that
ran on it names as its old agent, so that copy is read instead.
`_retire_shadow` writes the first free one of
`~/.kiro/mates/retired/<name>.json`, `<name>.1.json`, ..., so the last of that
run is the newest move's copy; it is read governed, its prompt left out. Only
a selector that is not literally one of the old agent's own `tools` entries is
restored: the move kept every literal one, so a literal `@server` or
`@server/tool` missing from the file is the user's choice and stays out. The
result is checked with `differences` first and never adds a gain the file did
not already hold; a server the old agent never selected stays as it is. Each
Bot is checked once (`migrated.json` `mounts_checked`), so a selector its user
takes out later stays out.
A **loss** (a grant the source had beyond the base that the worker cannot
carry, such as a built-in tool the base does not mount, or its prompt) no
longer keeps it: it moves, and its one upgrade notice names what it lost and
what was withheld (`change_notice`, `MigrationReport.moved_with_changes`).
What the base withholds by design is no loss (`_by_design`, 2026-10-19 owner
decision). An agent that cannot be read is no reason to stay either: the
Bot moves onto the default template's file (`_default_template_file`,
`MigrationReport.moved_from_default`), and its notice says
the agent could not be read. An agent whose spec parses but cannot be read
governed (its `file://` prompt does not resolve) still has its stated limits
read raw, and the default template's file never loosens them
(`_fallback_keeping_limits`): a server it switched off is written
`{"disabled": true}`, a tool it excludes or disables goes into
`excludedTools`, and a grant it never had is taken out. Its hooks and
`permissions` / `toolsSettings` restrictions are carried or held as above. Governance applies as before: the source is read
governed, and the worker session still passes POLICY ∩ PROFILE. A Bot
whose id is also a user-level agent's name is moved only when that agent is its
own private copy (a fork whose lineage is private to it and that its binding runs,
`_crew_owned_shadow`): the copy is moved to `~/.kiro/mates/retired/` and its
lineage dropped just before the repoint (`_retire_shadow`), so pointing the binding
back and moving the file back is a rollback. Any other user-level agent under its id
is not Kiro Crew's: the Bot stays and is told once, and that spec is never
written. A Bot named after a spec Kiro Crew generates is skipped. Its file would
never be read, and giving it another file name breaks every reader that knows a
Bot's file by its binding key (`mate_capabilities.binding_is_mate`,
`member_mate_tools`, `mate_worker._claimed_file`, the revocations keyed by file id). Any other binding
with no `member_id` stays out of the migration: a `member_id` on a store that is not
its own V2 store fails every turn (`memory_stores.require_member_memory_store`), which
is why a minted row gets its store with its id.
A Bot left where it was gets one WARNING (`MigrationReport.dry_run_failed`)
and is tried again next boot. A written file is read back and checked against
the same loosening rule. The ledger keeps
how each Bot moved under `reasons.<name>`.
Only after every candidate is proven are bindings repointed, one at a time:
the ledger entry (`~/.kiro/mates/migrated.json`, `threads.<name>`) is written
first as intent, then the binding is repointed (the create path's locked
write), then the Bot is marked moved, so a crash in between still owes its
thread pass. A moved Bot is known by name and `member_id`
(`migrated_ids`), so one deleted and made again under the same name is a
candidate again; a name a ledger from before the ids lists stays moved. A
ledger that exists but cannot be read, or is not an object, moves nobody and is
left as it is, with one WARNING, until it is fixed or removed
(`LedgerUnreadable`): read as empty it would move a rolled-back Bot again
and the next write would drop the thread passes it still owes. Nothing is deleted: setting `kiro_agent` back rolls the Bot's
new chats back; threads already moved stay on the conductor.

**A start with nothing to move is cheap.** The pass runs before the chats come back, so
its scan reads the user-level agents folder once whatever the number of Bots
(`agent.claimed_agent_names`; a name no spec claims is shadowed by none, and one that is
claimed still gets the full lookup), and asks whether a synced row was ever chatted with
before it looks up that row's spec. The scan, and only the scan, runs inside
`build_reuse.one_build`: a move grants tools by governance answers it must read fresh.
The channel transcript pass before it tests each file's name before its link status.

**Its pre-upgrade threads move with it**
(`mate_config_migration.repoint_moved_threads`, after the repoints and on every
boot that still owes it). A thread's own execution record names its old agent,
so the pass rewrites, by compare-and-set (`bind_session_execution`), each
persistent `member` record on the Bot's DM transcripts that carries its
`member_id` and runs the `from` agent: only `template_id` becomes
`kirocrew-mate-conductor`, so memory routing stays. Others are left alone.
`repointed` lists the keys moved; `done` is set once every thread was read
(`test/test_mate_config_migration.py`).

**A moved Bot tells its user once** (`kiro_crew.mate_upgrade_notice`).
The migration writes `members/<slug>/worker_notice_owed.json` after a repoint.
The gateway offers it to each open Bot thread after the slots restore
(`offer_upgrade_notices`), or at a thread's first turn end, and claims it with
`O_EXCL` on `worker_notice_claimed.json`, so it is posted at most once, as one
hidden turn (`NOTICE_PROMPT`, `[Worker upgrade]`) ahead of any report. It names
where the user sees what the worker can do and adds more (Edit Bot,
Abilities). A
Bot the pass left where it was (`dry_run_failed`, `skipped_no_source`,
`copy_failed`, `repoint_failed`) owes its own notice instead
(`mate_config_migration._tell_kept`, `members/<slug>/worker_kept_owed.json`),
naming why: the dry-run reason as written, else a plain cause. It is claimed
once the same way (`worker_kept_claimed.json`), so a Bot still left behind
at a later start is not told again. A Bot that moves later drops its
unclaimed kept record (`clear_kept_owed`), and a kept notice is never claimed
once a moved notice is owed or claimed. A Bot moved with a loss, a
withheld gain or an unreadable agent has its sentence stored in the owed record
(`changes`); the same one notice then appends it (`notice_prompt`,
`upgrade_notice_changes`) and tells the conductor to raise any withheld grant
with `request_capabilities` on the user's next message. One claimed while the thread is busy
waits for its next turn end, like a pending report
(`test/test_mate_upgrade_notice.py`).

**What the worker lacks, the conductor asks for.** A worker that lacks a tool or
a skill says so in its report; it has no request tool (its spec lists
`@kirocrew-mate/request_capabilities` and `@kirocrew-mate/find_capabilities` in
`excludedTools`, `mate_worker.MATE_WORKER_EXCLUDED_TOOLS`). Its source-defined
prompt is the default prompt followed by `mate_worker.mate_worker_prompt()`
(`service_agents._install_mate_worker_agent`): a task that needs a tool, server
or skill it does not have is reported, not worked around, on a first line
`MISSING CAPABILITY: <what> -- <why>` (`mate_worker.MISSING_CAPABILITY_PREFIX`).
The `[Worker report]` the Bot's thread receives finds that line in the
excerpt (`mate_thread_wakes.missing_capability`, Markdown emphasis and quote
marks tolerated, bounded) and adds one line naming the gap and pointing at
`find_capabilities` and `request_capabilities`. A worker that states the gap in
prose instead gets the same line when one line of its reply says a step is
blocked (or could not be done) and names the tool or server it lacked ("blocked
on issuetracker (no issuetracker tool)"; `mate_thread_wakes._blocked_for_a_tool`);
a blocked step that names no tool, or a tool named with no blocked step, adds
nothing. The conductor also learns what
its worker can use when it hands work off: the result of its own
`session_create` and `session_send` to a worker of the same Bot (both
attested execution records: the caller a conductor, the target a
`kirocrew-mate-worker` record with the same `member_id`) carries
`worker_capabilities`, the worker's MCP servers and the servers this gateway has
loaded that it lacks and the user has not switched off (one switched off cannot be
added, so it is not offered; `dashboard/crewmate_dispatch_capabilities.own_worker_note`,
`mate_capability_catalog.dispatch_summary`: steps 1 and 2 of `find_capabilities`,
names only, cut to a plain character set, twelve on the worker's line and eight
on the gateway's, then `+N more`; the registry stays on demand), which the MCP
tool appends to its reply. `work_dispatch` makes both calls and appends the note
once, the seed's (the newer), or the create's when the seed carried none. A server of the worker's
that the worker spec withholds from every session on its harness, decided from the
spec before any session starts (`mate_capability_catalog.spec_unusable`, the
start's own rule: on KAS, `kas_spec_projection.spec_withheld` and each entry the
spec itself switches off, which KAS is never handed, named "switched off" as the
session's report names it; on claude and codex, `session_mcp_withheld.spec_withheld`),
or that the target
worker slot's MCP report says its session cannot use, is left off the worker's
list and named in a sentence of its own instead (`dispatch.worker_unusable`).
The spec answers on `session_create`, on a send that starts a new session and
after the worker closed; the report adds what only a start learns (failed to
start, waiting for authorization). Every other caller and
target gets nothing, and nothing is added to the conductor's per-turn context
(`test/test_crewmate_dispatch_capabilities.py`). Before telling the user a
source is missing, the conductor checks what the worker and the gateway can
reach, also when the ask names no system (what users said, reported or
complained about lives in some source): `find_capabilities`, or a worker handed
the question of where it lives (`conductor.mate_tools_identity`). Every
conductor, a Bot's or not, can also ask before it dispatches with
`worker_capabilities` (`kirocrew-dashboard`,
`GET /api/session-control/worker-capabilities`,
`dashboard/handlers/worker_capabilities.py`): for the worker its next
`session_create` would open -- the Bot's own worker for a Bot's chat or its
conducting worker, else the named agent's spec in the caller's project -- the
server names, or for a `query` a yes or no with the matching servers or tools
and the switched-on gateway servers the worker lacks
(`mate_capability_catalog.lookup`, names only, 30 per list then a count). A
`query` is answered for skills too, because a conductor's own skill scope is its
mapping and it cannot see a skill only its worker reaches: the matching skill
keys in the worker's scope (`skills`) and the installed
ones outside it (`gateway_only_skills`), with who adds one -- the Bot's own
Abilities for a Bot's worker (`skill_added_by: bot`), else the agent whose
mapping the worker runs on (`skill_agent`; the stock worker mirrors the default
agent's). The worker's scope is read as `session_create(skills=...)` reads a
child's (`agent_discovery.child_skill_globs`, then the loader's keys under it;
`worker_capabilities._worker_skill_keys`), on the harness the worker starts on
(a Bot's worker on its Bot's backend, `mate_worker.crewmate_worker_backend`,
unless the caller names one). So the answer follows the worker's real scope: a
Bot with no skill added reaches the whole catalog; an
unmapped custom agent on Kiro CLI beside a `~/.kiro/skills` or trusted workspace
tree reaches only those trees; a Bot with skills added reaches only those. A
Bot's worker never runs on Kiro CLI (`mate_worker.worker_kit_backend_refusal`).
On KAS the skills KAS loads by itself count too
(`agent_sdk.harness_skills.self_loaded_skill_names`, read from the scope KAS's
own deny rule is built from): the default trees for a worker no rule narrows,
and for a mapped worker the skills its own `permissions` allow by name. KAS
names a skill by its front matter and the catalog by its key, so a catalog skill
KAS loads under that name is reached, never offered for mapping. `worker_has`
stays the server and tool answer: a skill match is reported beside it and never
turns a missing server into a yes. Keys only, 30 per list
then a count, listed whole or counted (`skills_unlisted`), never a description,
a path or a body, and no skill is loaded into the caller
(`mate_capability_catalog.lookup_skills`). A scope that cannot be resolved, or a
catalog still building, answers `skills_unread` instead of a "no"
(`test/test_worker_capabilities_skills.py`). One
rule names it, for a skill the user names that the conductor cannot load
itself: the conductor asks with the skill's name as the `query`, then with one
word of it when nothing matches. It passes the same `agent` and `backend` it
will dispatch with: with no `agent` a caller that is not a Bot is answered
about its own agent, and with no `backend` a Bot is answered for its own
harness (`worker_capabilities._answer`). When the
answer shows the worker can load that skill, it writes the name the answer
lists in the brief (the user's wording when the answer shows no name), passes
on unchanged what the user said about how to use the skill, and writes none
of the skill's content. When the skills could not be
read it asks again once. Otherwise it tells the user what the answer says. It
never writes a substitute. A Bot's chat carries the rule in
`conductor.operating_mode`, and both conductors read the same rule, word for
word, in goal-conductor's `references/dispatch.md`
(`test/test_crewmate_prompts.py`). The reference adds that there the brief is
the seed. Its description is deferred like every
tool's. The gateway
adds nothing to a reply that says something is unavailable; the hand-off note
above already shows the catalog. Once the catalog
names the addition the work needs, the conductor raises the card straight away
(its prompt and the `find_capabilities` description say so): the card is the
question to the user, so the chat does not ask first. On the worker-report
wake, which is not a user turn, only a card whose additions are all servers
this gateway already runs is admitted (`member_self._gateway_servers_only`);
any other `request_capabilities` is refused there (`not_user_turn`), so the
conductor tells the user and raises the card on the user's next turn. The conductor reads
the catalog with `find_capabilities` (`POST /api/member/self/capabilities`,
`dashboard/handlers/member_capability_catalog.py`, any turn in the Bot's
own thread, refused `not_a_crewmate` elsewhere and `no_crewmate_file` for a
binding that owns no file), which answers in order: `worker` -- what
`resolve_worker_spec` projects for this Bot (servers, the tools each runs
without asking, the tools switched off, skills; `mate_capability_catalog.worker_has`;
a server only counts when the worker's `tools` select it, `mate_worker.server_selectors`,
because declaring a server is not mounting it);
`gateway` -- servers (`mcp_discovery.list_servers`) and skills (the capability
editor's own catalog) loaded here that the worker lacks (`gateway_lacks`; a server
declared but not selected is one it lacks, so a card can switch it on); and,
for a `query`, `registry` -- `mcp_discover.search_registry`, the search behind
`/api/mcp/discover`, with every provider field redacted. Each row's descriptive strings then lose C0/C1 controls (tab and newline stay) and the bidi override and isolate controls, RTL letters kept, and are redacted again when that changed them (`_registry_text`); a row with a control or bidi override/isolate in its lookup `id` is omitted rather than renamed. An answer with rows carries `registry_note`, one sentence naming them third-party text to read as data. It never returns a
transport. The conductor then calls `request_capabilities` with a draft naming
`additions`: `{server, source: "gateway"}` copies this gateway's own entry
(`_find_server_spec_anywhere`, minus `autoApprove`, `disabled`,
`disabledTools` and the rendered spec's `x-kirocrew-derived`,
`x-kirocrew-withheld` and `x-kirocrew-app-source` records, which `request_server`'s
record would refuse as unknown keys) of a server the gateway lists as switched on
(`member_capability_catalog._switched_on`). A card's params and plan reach the
proposing Bot, so the entry's `env` and `headers` values are masked on the card
(`member_capability_catalog.mask_settings`: each set value reads `[REDACTED]`,
the keys stay), as is a `url` that `agent_capabilities.safe_view` hides whole
(user info, a query string, an address that does not parse, or a credential-shaped
string or setting value inside it), which the apply fills in from the gateway's own
entry like the setting values, so the Bot's file gets the main entry's name and
address byte for byte and a remote server's sign-in carries over; an entry
that would still show a credential once masked
(`agent_capabilities.safe_view`: a credential argument such as
`--api-key <value>`, `--token=<value>` or `-e NAME=<value>`, or a setting value
repeated in an argument) is refused `carries_settings` and the conductor tells
the user to add it in advanced settings; `{server, source: "registry", registry_id}` takes the install
plan of the first switched-on MCP source with that id (`mcp_discover.registry_install_plan`, the spec
`/api/mcp/discover/install` would write, under the name that install would give
it, and the card names that source, `registry_name` in the origin); `{skill}` adds a loaded
skill; each server may name `auto_approve` tools.
`additions_to_draft` resolves them into `mcpServers` / `tools` / `allowedTools`
/ `skills` operations and an `origins` map, refusing `already_has`,
`not_loaded` (the worker has it, but its spec withholds it from every worker
session, filed under `worker kit` (`mate_capability_catalog.spec_unusable`), or a
live worker session of this Bot cannot use it, read through `session_unusable` from
reports of the session each worker's next turn runs in: not an ended session, a
reload owed or an MCP re-inject pending or still loading (the slot keeps the
old session's report, under the id the reload keeps, until the reloaded one is
handed over; `AcpProvider.mcp_reinject_pending`);
the refusal says how, `capabilities.already_has_not_loaded`, and carries `fix`, the
link where the person fixes it, when there is one: the governance guide for a
registry, the dashboard's MCP Servers page for a switch or a url, the Settings
row that opens a closed feature gate (the managed server's `spec_gate_setting`),
`mate_capability_catalog.fix_link`; `find_capabilities` marks the same worker
row with `unusable_in` and `fix`), `not_on_gateway` (absent or switched off), `crew_server` (one of Kiro Crew's own opt-in servers, which a session has only with the agent, mode or work item that comes with it), `carries_settings`, `name_in_use` (a registry name this gateway already runs),
`unknown_skill`, `registry_unavailable` and any other provider than the official
registry (an edition provider installs into the user's config, not the
Bot's): an id only the edition package registry holds is refused
`edition_package`, naming the `mcp.install` card that installs it, after which
the conductor asks for it with `source: "gateway"`. A draft of additions takes
only `additions` and `enroll`
(`invalid_additions` otherwise): the card folds its raw rows under Details, so a
raw operation riding along would be folded there unseen. The `crewmate.capabilities` card shows the full launch line
(a masked value or url as `[REDACTED]`), a
"comes from" row per server (this gateway's only while the draft's entry still
equals, key for key, what a file takes from the gateway's switched-on entry
(`transport_for_file`: command, args, env, headers, cwd and the rest), as it
is or as its card shows it masked (`mask_settings`),
`member_capability_catalog.gateway_matches`, re-read when the card is built; the
registry id otherwise). The `origins` map is the gateway's own record:
`propose_change` (`POST /api/cards/agent/propose`) refuses a
`crewmate.capabilities` card that carries one (`invalid_param`), so only
`request_capabilities` sets it, after resolving the additions and a "runs without
asking" row listing exactly the approvals the preview kept after the governance
ceiling (`mate_capability_catalog.origin_rows`). The card's main view is one
plain line per addition (`addition_summary`: a row carrying `addition`, which
the dashboard words in the reader's language as what the worker gets, where it
comes from and what runs without asking, named by the Bot's display name; an addition with no `auto_approve` says it adds no new grant to run a tool unasked and that the current approval settings still apply, never that every call asks, since the Bot's own approval mode, Trust included, still decides);
every raw row above is kept on the card marked `detail` and drawn under a
collapsed Details. When every server the card adds is one this gateway already
runs as drafted (`only_gateway_servers`), no new outside code comes in, so the
card carries no `code_exec` and shows no third-party warning; an approval it
would widen keeps its acknowledgement: `widen` is measured from the preview's
impact as on any capabilities card, so an auto-approved tool or a whole-server
grant (`@server`, worded "every tool" with `auto_approve_all` on the addition)
needs the "runs without asking" checkbox, and each widening `allowedTools` /
`autoApprove` row stays in the main view rather than under Details. A gateway
addition with no new approval carries neither flag; a registry install keeps
both. For a Bot that owns its file the card's title names the worker
("Change what “<name>”’s worker can use"), because the edit never reaches the
conductor the card is raised in; a member on a shared template keeps
"Change tools for “<name>”", since its own chat runs on what it edits. The
reader passes the preview's `mode` to the plan as `worker_kit`. Pressing it applies through
`/api/agents/{name}/capabilities`, which for a Bot that owns its file is
`mate_capabilities.put`: the gateway writes `~/.kiro/mates/agents/<id>.json` in
place under its optimistic lock, never the user's MCP config; neither the
conductor nor the worker writes the file. A server the card showed masked is
written as the gateway's own entry, read at preview and again at the write
(`member_capability_catalog.gateway_transport_behind`), never a value from the
request; both refuse `409 entry_changed` unless that entry, masked, is still
exactly the card's (server present and switched on, same launch line and setting
keys, no new credential). Only `request_capabilities` puts such an entry on a
card: a `crewmate.capabilities` card with a masked server entry that its
`origins` do not name as `source: "gateway"` (a raw draft, a registry addition)
is refused when the card is built, `redacted_value_not_writable`
(`member_capability_catalog.masks_unresolved`). The worker picks the change up at its
next spawn, when the projection merges the file again. A card press starts no
turn, so once a `crewmate.capabilities` card reaches applied or partly applied
(`handlers/change_cards._complete`), the Bot's own thread gets one hidden
`[Capabilities added]` turn once it is idle, when the card's `params.member` is
that thread's Bot (a card for another Bot raised there wakes nobody)
(`goal_setup.schedule_capabilities_nudge`, the goal nudges' wait, piece
`goal_setup.capabilities_added`; after a person's Stop it waits for the hold to
end like the goal-setup nudge): it names the card's title and says a worker
already running started without the addition, so the work that waited on it
goes to a new worker session.

**A revoked approval stays revoked.** The worker base wins for every approval
it grants itself, so removing one in a Bot's Approvals (an `allowedTools`
or `autoApprove` row its file copied from the base) is recorded in
`~/.kiro/mates/revoked-approvals.json` (`mate_approval_revocations`, written by
`mate_capabilities.put`), and `resolve_worker_spec` takes every recorded
approval back out of the merged worker. The editor lists a revoked approval
switched off (`present: false`, `mate_capabilities._approval_rows`), so it can be
turned back on, which drops the record. Revocations are written before the file
and re-grants only after it, so a save that stops halfway can only ask more,
never less. A save the reader could not open again (`413 spec_too_large`) is
refused before either is written, and so is a save that revokes or grants while
the record cannot be read. When the file write itself fails, the
revocations this save added are taken back out, since the old file still holds
those approvals; if that also fails, the record keeps them and the worker asks
more.

**Other guards.** A create names its starting template, and the only one it
accepts is the built-in worker, `kirocrew` (`DEFAULT_CREWMATE_TEMPLATE`).
`adopt_own_file` writes the source-free worker file and reads no template, so
another template's tools, `excludedTools`, `disabledTools`, deny rules, servers,
skills and prompt would never reach the crewmate. Any other value is refused
before anything is written, by one rule both doors call
(`mate_config.start_template_refusal`, judged against the config key
`key_new_crew` derives, not the typed name): `400 mate_template_unsupported` on
the route, exit 1 with the same sentence on `agent create`. Abilities from
another agent are added afterwards in the Bot's editor. A template named
after the crew's own key passes that rule and is refused
`409 template_name_in_use` (the route and `agent create`): the Bot's file is
resolved under its name, so the copy would be skipped. A stored `member_acp_backend: "kiro"` runs as `kas`, the Kiro
backend that carries a member DM's dispatch tools, logged once per process at
load (`backend_from_stored`); `config.json` keeps `kiro`.

**The ceiling holds on the merged spec.** `merge_worker_spec` runs
`sanitize_agent_config_governance` over the result, and the projection's own
read-time pass (`kas_agents._ceiling_permitted`) withholds again, so an addition
cannot lift the worker above POLICY ∩ PROFILE; a withheld grant leaves the
server mounted and its calls prompting. Crew's PreToolUse gate evaluates every
call regardless.

### A Bot's own harness

`agents.<name>.acp_backend` pins the agent harness one Bot's sessions run on,
spelled as `agent.acp_backend` is (`kiro`, `kas`, `claude`, ...). Empty, the
default, inherits the loaded `agent.member_acp_backend`: a stored (legacy) value,
else `agent.acp_backend` (Kiro CLI as KAS), else KAS when Crew bots cannot run on
that harness, logged and rung in the bell (`crewmate_harness_notice`); where a policy
denies KAS, the harness a pin to it lands on (`bot_fallback_backend`, below), or the
gate's own landing when no selectable harness carries a Bot. One Crew bot
also runs on KAS on its own when it follows the Settings harness and its own file
sets something for its workers that harness cannot carry: worker tool limits
(outside `ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS`; on claude a native-tool exclude
counts only when the installed adapter is below the session-options floor,
`claude_adapter_honours_session_options`, where the start would stop the worker) or `hooks` / `permissions` /
`toolsSettings` (`mate_spec_policy.applies_spec_policy`), read by
`mate_worker.kas_only_worker_fields` (`crewmate_harness.worker_spec_forces_kas`). Its
workers would each be refused. The answer is held in memory, read off the loop at
gateway start and on each harness or Crew bot config change
(`refresh_worker_spec_verdicts`); a reader on the event loop only reads it and
refreshes an outdated entry in a background thread. `crewmate_backend_pin` hands the
gate a KAS `StartableCrewPin` (`worker_spec_fallback`) and `pinned_backend` answers KAS, so
its chat and workers agree; it is logged once and rung in the bell, and a pin or the
legacy setting is never moved. The same read keeps each exact entry behind those kinds
(`mate_worker.kas_only_worker_detail`: switched-off tools, `excludedTools` entries,
hook events, `permissions` keys, `toolsSettings` tools, and the Capabilities spec's
switched-off tools), and the bell names the first five (`+N more`) as inline code with
backticks and control characters dropped, so the person knows what to turn back on or
remove; the Inherited option's hint points to the bell. The Agent Harness panel (`GET /api/acp-backends`
`crewmate_harness`) and the Crew bot's Inherited option (`inherited_source`, which
reads `worker_spec` for that case) say which of those decided it. The panel's Bot list
shows each Bot's own pick (`pins`, `crewmate_harness.crewmate_pins`: owner only, and an
unknown spelling leaves as `unknown`) and offers `harnesses`
(`crewmate_harness.crewmate_harnesses`), less the ones known not to start here;
`inherits_kas` says which Bots "Default" keeps on KAS, pinned ones too; a pick there is the same
`PUT /api/agents/{name}` the Bot's own Settings page sends, with the harness alone: the
gateway judges the stored `model` and `worker_model` on the new harness, on evidence it
reads first, and the panel clears one only on `invalid_model` or `invalid_worker_model`.
While that evidence is being re-read the save answers 503 `model_list_revalidating` and
nothing is cleared. The panel's line
names the Crew bots with no pin that their own file moves onto KAS (`kept_on_kas`,
`crewmate_harness.bots_kept_on_kas`; a pinned Bot is never named), and while some Bot,
pinned or not, runs on KAS (`crewmate_harness.kas_bot_route_pins`) and cannot start for
want of a Kiro sign-in, it says so and links Settings → Kiro account. The gateway decides
that (`bots_need_sign_in`, false when unknown), never the browser: the stored Kiro Crew
sign-in a KAS start takes lapsed (`kas_route.crew_sign_in_lapsed`; a refused renewal
whose token still works is not yet that), or a KAS start of one of those Bots has no Kiro
Crew sign-in to use (`kas_route.bundle_route_lacks_sign_in`, the answer behind
`chat_needs_sign_in`, asked once per pin, since rule 2 routes each start by its Bot's
pin). Both are false in KAS machine mode and on a workload-identity host, whose starts
never take the stored sign-in. A model pin's
kiro-cli spelling check is judged on the harness the pin runs on
(`kiro_spelling_applies(backend)`), pinned or inherited. A pin to a harness Bots cannot run on (outside the saved-spec,
dispatch and worker-kit sets: goose, opencode, ...) runs the Bot on KAS
(`CrewBackendPin.checked`, `harness_fallback`), logged once as an error and rung in
the bell as an error; a pin that cannot start at all still refuses (H17). Where a
policy denies KAS the gate lands elsewhere, so the Bot runs on the first selectable
harness in sorted order that carries a Bot (`crewmate_harness.bot_fallback_backend`,
also what `kas_pin_landing` shows), and the pin refuses when none does. The Bot's
model follows the harness it lands on: `resolve_effective_model` is scoped to the
gate's backend, so a model that harness cannot serve gives that harness's default.
A person whose unpinned Bots left KAS only because they follow the Settings harness
(source `settings`, harness not KAS) gets one bell note, once per install, at the
first Bot cold start (`crewmate_harness_notice.deliver_moved`, awaited from
`refresh_session_verdict`): it names the harness and how to set a Bot back to KAS,
in the dashboard's language (`bots_follow_settings_harness`).
It is claimed with an `O_EXCL` marker (`announced-bots-follow-settings-harness`)
under the data home before it goes out. The cold
start also rings the per-Bot KAS note above when the fresh read says the Bot's own
file now keeps it on KAS (an edit made outside Crew is not a config change, so no
applier rang it), once per fact. Both cold-start notes go to the bell
`crewmate_harness_notice.schedule` was handed at gateway start
(`crewmate_harness_notice.bound_state`), never to the Slack handler's copy, which
only the Slack init publishes, so a gateway without Slack rings them too. A Bot's
scheduled turn runs on its worker under the job's `cron:<id>` key and is such a
cold start: a Bot that only ever runs through its cron jobs gets the note at its
first run.

- **One gate, one more tier.** `members.select_provider_backend` takes the pin as
  `crew_backend`: an explicit `spawn_run(backend=...)` still wins, then the pin,
  then the member route, then the configured default. Every caller passes the
  argument (`None` included); `test_crewmate_harness.py` fails on a call that
  omits it.
- **Which sessions.** `crewmate_harness.crewmate_for_session` names the Bot
  from the session key alone: its `member-<slug>` DM thread, or its own worker,
  whose `member_id` `mate_worker.note_worker_session` records beside the worker
  key. No other session (a template chat, a sub-agent, a cron turn not on the
  worker) takes the pin.
- **A chat running the Bot elsewhere says so once.** The pin is that Bot's own
  chat and its workers. A dashboard chat running the Bot through the agent picker,
  a folder default or a new chat on it keeps its own harness; when the Bot's own
  chat runs another one (`pinned_backend`, its landing rules included), turn
  admission gives one `notice` row (`member_harness_notice`, token
  `member_harness_elsewhere`) naming both harnesses, claimed once per chat and
  per pair on the session's metadata line, and nothing about the selection
  changes. A pin this gateway cannot start gives none. Agent channels, Slack
  channels bound to a Bot and cron turns are not told
  (`docs/decisions/2026-11-22-a-chat-running-a-bot-on-another-harness-says-so-once.md`).
- **Fails closed, before the gate.** A pin this gateway cannot start (not
  registered, denied by policy, unservable on this host, including one that was
  selectable when it was saved) raises `CrewmateHarnessUnavailable`
  (`crewmate_harness_unavailable`) before any process exists, and the chat shows
  the reason. It never degrades to kiro-cli, unlike the other tiers. The check is
  `crewmate_harness.crewmate_backend_pin`, run as the gate's `crew_backend`
  argument, so the gate only ever sees a confirmed pin and never raises
  (harness-parity H17, the one exception to H3). Displays that name the pin as
  stored read `crewmate_stored_pin`, which never raises.
- **A `kiro` pin.** A stored `kiro` pin runs on KAS (`backends.backend_from_stored`),
  for the DM chat and the workers alike, while the stored value still reads `kiro`;
  no kiro-cli is asked.
- **Save time.** `PUT /api/agents/{name}` accepts `acp_backend` only as `""` or a
  harness in `crewmate_harness.crewmate_harnesses(config)`: selectable now
  (`selectable_backends()`, which the `agent_backend` governance scope narrows)
  AND in `ACP_BACKENDS_MEMBER_CAPABILITIES` ∩ `ACP_BACKENDS_MEMBER_DISPATCH` ∩
  `ACP_BACKENDS_MATE_WORKER_KIT` (RFC O6 and 5.4: KAS, Claude Code, Codex, Pi; never
  deepseek), judged on the runtime the pin resolves to (so `kiro` counts as KAS), and that this host's session start
  does not refuse (`tool_gate.sandbox_floor_refusal`: an enforced harness whose
  credential mask cannot apply here is refused with the launch's own sentence).
  A stored pin outside that list is
  unchanged: one this gateway can start runs the Bot on KAS with an error
  (`CrewBackendPin.checked`), and one it cannot start refuses as above. It judges `model` and `worker_model` against the harness
  the record will hold, re-judging the stored pins when the harness changes.
  Without a harness change, an inherit value and a value equal to the stored
  one judge nothing (`crewmate_harness.judges_a_model_edit`), both in the
  pre-lock probe and in the locked check: the editor re-sends both models with
  every save, so an unrelated edit to a Bot whose stored pin has since
  become unstartable still saves, while a changed real model is still refused
  with the `crewmate_harness_unavailable` reason. Saving it rebuilds the provider
  factory (`refresh_defaults`), and so does an edit outside the dashboard
  (`session_parts.config_apply`).
- **From the CLI.** `kirocrew agent create|update --backend <id>` stores the pin
  through the same `harness_pin_rejected` rule (`cli_commands_agent._agent_backend_or_exit`;
  `--backend=` clears it), exiting 1 with nothing written for any other value.
  The CLI reads none of the gateway's host verdicts, so a pin to a harness the
  gateway marked unservable is stored and then refused at the Bot's next
  session (H17). A stored `kiro` pin reads as KAS.
  A harness change re-judges the stored `model` and `worker_model` against the
  new harness with the offline checks `--model` runs (`_agent_model_or_exit`
  with the pending pin), and `update` writes only `acp_backend` beside the other
  changed fields. Pinned by `test/test_cli_agent_backend.py`.
- **A refusal names what chose the harness.** A `capability_harness_unsupported`
  refusal (a worker's at `session_create`, at `spawn_run` and on its chat's
  error row through `mate_worker.worker_kit_backend_refusal`; a Bot chat's on
  its error row) names the pin when the pin chose the harness, because the pin
  outranks `agent.member_acp_backend` and that setting cannot move the session.
  It offers the harnesses that would carry the session
  (`crewmate_harness.worker_harnesses` for a worker, `crewmate_harnesses` for
  a chat) and clearing the pin only when the member route would carry it
  (`crewmate_harness.pin_remedy`). A worker on a `kiro` pin that kept the v2
  launch also gets the `kiro-cli update`. A Bot's worker or DM with no pin
  names the fixes a person can reach (`mate_worker.inherited_harness_remedy`):
  pick a harness that can in the Bot's settings (the same `worker_harnesses` or
  `crewmate_harnesses` list), and either change Settings → Agent Harness or,
  when a stored `agent.member_acp_backend` wins over Settings, remove that key.
  A chat started on a picked harness is told to start a new chat on one that
  can, since the pick outranks the pin; a chat that is not a Bot's DM runs on
  Settings → Agent Harness, so it names that and the selectable harnesses in
  `ACP_BACKENDS_MEMBER_CAPABILITIES`. No refusal tells a person to set
  `agent.member_acp_backend`. A worker's
  refusal, when this host cannot serve KAS (`host_unservable_reason`), also
  says why and names the fixes: update kiro-cli or turn on `agent.kas_bundle`,
  then restart. A `spawn_run(backend=...)` or `session_create(backend=...)`
  that named the backend is told to name one that carries the kit. The
  `capability_tool_limits_unsupported` row names the harness the session runs
  on, as the selection gate answers it (`turn_failures._chat_harness_name`).
  Its `notice_args.harnesses` lists the stored ids of the harnesses that can
  apply the limits (`crewmate_harness.tool_limits_harnesses`); the card keeps the
  ids Settings → Agent Harness gives a row (`harnessList`'s `rows`, through
  `useListedHarnessNames`) and names them in the reader's language. A row without
  ids, or with none left, names no harness; its button stays.
- **Read path.** Only the owner-only `GET /api/agents/resolved-model` reads the
  pin (`acp_backend`, the effective `harness`, `harnesses` from
  `crewmate_harnesses`, `worker_harnesses` (`ACP_BACKENDS_MATE_WORKER_KIT`), and
  `harness_error` when it cannot start). The profile Settings **Agent harness**
  row (no longer a feature preview) offers Inherited plus exactly `harnesses`,
  says under a harness when its workers cannot start there, and shows a stored
  pin outside `harnesses` as unavailable rather than hiding it. `GET /api/agents` and
  `GET /api/members` leave it out. `GET /api/models?backend=<harness>` lists one
  harness's models for the picker.
- **When it applies.** A save that changes the pin reloads the Bot's live
  DM chat (`crew_update.api_kirocrew_agent_update`) through `reload_slot_session`,
  and writes the record in that reload's `after_reset_in_lock` hook: after the
  busy and sub-agent guards pass and the old process is gone, with the slot and
  session locks still held. A turn that cold-starts in the meantime waits on the
  session lock, so the next message starts on the new harness. The same hook
  refreshes the provider factory and clears the slot's own `model`,
  `reasoning_effort` and pending-pick state, so that session inherits the
  record. A dormant bound DM's persisted model and effort are cleared through
  the guarded metadata writer without reopening its tab, including when another
  DM slot is live. The transcript and resume pointer stay; the provider-switch check
  drops the old harness's resume and replays the conversation. While a reply,
  a queued message or sub-agents run on that chat, the save is refused with 409
  `crewmate_harness_busy`, naming the Bot, and nothing is written. A Bot
  with more than one live DM chat is refused the same way, before any teardown,
  until the others are closed, and the permission compare-and-set
  (`memory_stores.check_member_approval_mode`) runs before the reload. A save
  that leaves the pin unchanged reloads nothing, and with no live chat it is a
  plain write. Workers already running keep their harness; new workers start on
  the new one. Any other harness write (the Settings harness a Bot with no pin
  follows, or a pin written by `kirocrew config set` or a hand edit) only
  rebuilds the factory. The Bot's live DM chat follows at its next turn: the
  settle finds its session on another harness than the selection gate gives
  the chat over the config the provider factory was built from
  (`_live_session_off_slot_backend`; the session manager's `_factory_cfg`, not
  its `_cfg`, which a change outside the factory's paths moves alone) and arms
  the slot reset, so an idle session is replaced before the claim and a busy
  one at its next idle point, with the conversation kept. A pin this gateway
  cannot start resets nothing: the live session keeps running, and only a new
  session is refused with the pin's reason.

### Dynamic capabilities

**Every Bot, no switch.** Each Bot can find a skill or an MCP server for its own
worker and ask for it on a card; the user's press on that card is what adds it.
The per-Bot preview switch that held this path (`agents.<name>.dynamic_capabilities`,
its Profile row and its Preview opt-in card) was removed by owner decision
2026-12-11. A `config.json` that still carries the key loads unchanged: the
key is an unmodelled record key (`config/resolution.capture_extra_section_keys`),
kept on round-trip and never read, the same as the older
`dashboard.crewmate_dynamic_capabilities`. `PUT /api/agents/{name}` reads only
the keys it knows, so a body that still carries the field is answered 200 and
the field is ignored. A `crewmate.update` card an older build raised as the
opt-in (`fields: {dynamic_capabilities: true}`) is dropped when the card store
loads (`change_cards_records.rebuild_record` re-validates its params), so no
button is left and nothing is written.

| Entry point | What a Bot gets |
| --- | --- |
| `member_capability_catalog.api_member_self_capabilities` (`find_capabilities`) | the worker's kit, what this gateway has loaded that the worker lacks, and for a `query` the MCP registry's matches |
| `member_self.api_member_self_propose` (`request_capabilities`) | the `crewmate.capabilities` card, on the first call; the user-turn rule (`REQ_OWN_GOAL_TURN`: a turn the user did not send raises only a gateway-servers draft) is unchanged |
| `handlers/change_cards.api_cards_agent_propose` | a `crewmate.capabilities` card from the Bot's thread or its worker is proposed like any other caller's (`origins` stays the gateway's, `origins_not_accepted`) |
| `crewmate_dispatch_capabilities._note` | the capability summary on `session_create` / `session_send` |
| `mate_thread_wakes.report_prompt` (`_missing_capability_line`) | a worker's gap (the `MISSING CAPABILITY:` line or the prose "blocked, no X tool") gets `worker_report.missing_capability`: look with `find_capabilities`, ask with `request_capabilities` |
| `handlers/change_cards._complete` | the `[Capabilities added]` nudge for an applied `crewmate.capabilities` card, to the card's own Bot thread only (`goal_setup.schedule_capabilities_nudge`) |
| `context_assembly/member.build_member_section` | `conductor.mate_tools_identity` and `conductor.crew_log_section`, which name both tools |

What still holds every capability: the card is applied only from the owner's
browser (`/api/cards/{id}/preview` and the step routes are owner-only), with no
approval-mode branch, so YOLO or Trust approves the tool call that raises the
card and never the card. A registry server passes the install policy
(`mcp_discover.registry_install_plan`, `blocked_by_policy` on LTS) before the
card exists, and either kind passes `mcp_servers` (`mcp_server_policy`); a gateway server must be one this gateway runs and has on, with no
credential in its arguments (`resolve_server`); the written file passes the
governance ceiling (`mate_capabilities`, `sanitize_agent_config_governance`;
`approval_withheld_by_policy` when the ceiling strips every approval). A plain
conductor chat (not a Bot) never had these tools; it asks with `request_server`.

Every capability approved for a Bot (its file's additions) is mounted on every one of its workers: the conductor picks nothing per
hand-off, so a worker started after a grant has it. One already running is
reloaded in place (`dashboard/crewmate_worker_reload.py`): after a
`PUT /api/agents/{name}/capabilities` on a Bot that owns its file (a
`request_capabilities` card applied, or the user adding one in advanced settings),
each of the Bot's live workers (a `template` record on `kirocrew-mate-worker`
with its `member_id`) is torn down with the tab menu's Reload teardown
(`reload_slot_session`) and resumes the SAME conversation on the rebuilt spec; no
new worker is opened. Only an idle one is reloaded; a busy one (a turn in flight,
a queued message, attached sub-agents, or a turn that starts inside the teardown)
is recorded as owed on the state and reloaded after its next top-level turn end
(`note_turn_end`, from `chat_turn.queue_cycle._end_turn_tail`, a few short tries
each re-checking idle and that the reload is still owed, so one owed reload runs
once however many turn ends start a try). The busy check runs before the
no-provider check, so a worker still cold-starting (its turn dispatched, its
provider not yet registered, spawning on the kit it already projected) stays owed
too. One not running reads the new spec at its next spawn. A worker that no chat shows
(a hidden scheduled job that keeps its session between runs) is ended the same way, idle
at once and busy at its turn end (`crewmate_worker_running.end_chatless`), and starts on
the new file at its next run.
The `[Capabilities added]` nudge tells the conductor to send the waiting work back
to that same worker (`test/test_crewmate_worker_reload.py`).
A background job that has ended keeps a worker busy until the turn that reads its result
has run, and for at most `WAKE_GRACE_SECS` when none comes. One that still runs does not:
the reload runs at once and stops the job, and the chat gets one turn that names it
(`interrupted_job_turns.wake_after_reload`),
also when only a notice for its next turn is queued, which starts none. The limits of the turn
after a crash hold for it too ([acp-client](acp-client.md)): none while the chat is paused, and
at most `CRASH_TURNS_MAX` in an hour. The same holds for a Bot's own chat reloaded this way.

The user adds or removes worker capabilities by hand in the Bot's advanced
settings (`/api/agents/{member}/capabilities` through `mate_capabilities.put`,
and the custom agent template through `/api/agents/{member}/worker-kit`).
`test/test_crewmate_capabilities_always_on.py` pins the path above.

## Selection: the `select_crew` contract

Discovery importing a provider template as a configured member does not rebind
an existing dashboard conversation that selected the template. Resolved bindings
carry a positive `selection_kind`; the canonical session execution record preserves
that namespace across callbacks and restore. New member conversations still
capture the member ID and store without opening the learned database. An explicit owner agent choice
may replace selection provenance, but cannot migrate an existing V1 native
conversation into member memory. The persistence and legacy-session rules are
owned by [session](session.md#agent-selection-provenance).

`select_crew` has two modes, both answered as JSON by `_do_select_crew`.

`route_crew` takes a non-empty `task` (an empty or blank one answers
`{"error": "task must be a non-empty string"}`) and ranks the crews whose
triggers match it, best first. It answers `task` (cut to 200 characters),
`default_agent`, `matches` (`{crew, score, description, memory_store}` plus
`display_name` when it differs from the key), `unavailable` (`{crew, reason}`,
same label rule) and `guidance`.

`route_crew` resolves each trigger-matched member independently. Healthy matches
retain their rank and owned store. Matching members whose memory cannot be
resolved appear in `unavailable` with a bounded, path- and credential-redacted
reason. No healthy match and no trigger match are distinct outcomes; unavailable
memory never authorizes substitution with Global memory. A named `select_crew`
refusal returns `crew` and `error` without a bound store or routing activity.

**Roster** (`crew` omitted or empty):

```json
{"default_agent": "default",
 "crews": [{"name": "oncall", "triggers": "incident, prod outage"}],
 "guidance": "Select a crew ONLY when its triggers clearly and specifically match…"}
```

Three rules define that list, and each is load-bearing:

- A crew whose `triggers` is empty or whitespace is **omitted entirely**. There
  is no fallback to `description`: no triggers means not a routing candidate.
- `default_agent` (the roster's default Bot) is omitted, triggers or not,
  and `route_crew` skips it the same way: RFC rule 5 keeps it as the one
  `select_crew` holds for itself, the standing fallback the guidance names. This
  is a routing rule, not an identity -- the calling session is a template
  session (the default custom agent on Global memory), never that mate.
- The response carries `default_agent` and `guidance` so the model has an
  explicit fallback and a high-confidence bar rather than inferring one.

`agents.<crew>.display_name` is a presentation label only. The crew's name
stays its immutable identity: it keys the record, addresses
`/api/agents/{name}`, and is what dispatch, crons and spawn resolve, so
renaming the label never breaks a binding. Empty means the name is shown, and a
non-string value in `config.json` reads as empty. Create and update refuse a
non-string label with `400 invalid_display_name`. Rosters mask it like every
other externally controlled string (`_roster_mask`), and the member and config
projections carry it.

An entry carries `display_name` when the crew has a label that differs from
its key, and so does each `route_crew` match and `unavailable` entry. The user names a crew by that
label while `spawn_run(crew=...)` takes the key, so without it a renamed crew
cannot be matched to the user's words.

**Bind** (`crew` names a roster entry):

```json
{"crew": "oncall",
 "bound": {"kiro_agent": "oncall-agent", "workspace": "/…/oncall",
           "memory_store": "oncall-mem", "model": ""}}
```

An unknown name answers `{"error": "unknown crew '…'", "available": "…"}`, where
`available` lists every key, each followed by `(display_name)` when that label
differs from it, so a label passed as `crew=` can be mapped to its key. The
membership test against `cfg.agents` is the deny-by-default gate;
`SELECT_CREW_SCHEMA` deliberately does not impose a name grammar, because crew
creation only strips the name, so a stricter schema would list a crew in the
roster and then refuse to bind it.

A bind also records a routing-decision pointer through
`members.record_activity` with `via="select_crew"`. Two properties of that write
matter:

- The entry keys the session under `decided_in`, not `session`, because the
  decision is made in the parent session while the crew runs somewhere else. A
  consumer counting sessions a crew took part in therefore cannot miscount a
  session the crew never ran in.
- The caller's memory mode is resolved at the call, and only `persistent`
  sessions are recorded. An unreadable session degrades to the private spelling,
  so the failure mode is a missing entry, never a durably logged private session
  key.

These entries are **intent, not execution**: binding a crew does not oblige the
model to delegate to it. The run itself is recorded as `via="spawn"` when a
`spawn_run(crew=...)` run's session opens.

## Delegating to a bound crew

Explicit member delegation uses `spawn_run(crew=<member>)`. The member alias
resolves its provider template and member memory together. The separate
`agent=` argument identifies a provider template, not a durable member identity;
it must not be used to infer access to a member's memory.
The model-facing `spawn_run` schema advertises `crew` separately from `agent`,
so a caller can select a member through tool discovery. A batch's `crew` applies
to every task; delegating to different members requires separate calls.

An ordinary member sub-task inherits its captured member/store. An explicit
existing target member selects that member's store under ordinary spawn,
owner/app and governance permissions. Memory ownership itself adds no separate
cross-member ACL. Continuations retain the original run's member/store even if
a different member now requests the continuation. The gateway still requires
ordinary authenticated session identity before accepting a parent session.

A Bot whose binding owns its file chats on `kirocrew-mate-conductor`, whose
spec lives in the Bot folder and is no agent a sub-agent loads by name. A
`spawn_run(crew=<member>)` (or `target_member`) that names no `agent` runs on
that Bot's WORKER instead: `mate_worker.spawn_worker_execution` turns the
resolved `member` selection on the conductor into the worker's record shape (a
`template` selection on `kirocrew-mate-worker`; member, store, memory mode and
app kept), the shape a hand-off and a scheduled turn give it. Answered from the
record alone, so it reads no file on the loop. The run is never looked up by
name (`_validate_agent` is unchanged, so the conductor cannot be spawned as
`agent=`). A spawn that names `kirocrew-mate-worker` where the omitted agent
resolves to that Bot's worker is the omitted spawn: `resolve_spawn_agent`
(`gate_execution`) drops the name and takes the omitted spawn's execution, and
anywhere else the name is refused `agent_not_found` as before. A spawn that
targets a crewmate (`crew` or `target_member`), an app spawn and a
continuation keep the name, so the app-ownership check and governance's agent
scope still judge it. A spawn with no name that runs the caller's own worker,
the named worker included, is judged by the agent scope as `kirocrew-mate-worker`
(`mate_worker.spawn_policy_agent`), the name its turn is judged by, so a policy
that leaves the worker out refuses it at admission. A spawn that selects a
`crew` is not judged that way, since its turn is judged by the crew's name. That
decision is
made once, from the parent's execution: a gate re-entry carries the child record
the first pass wrote, which a kept name already rewrote into the worker's shape,
so it keeps the name (`/api/spawn` marks the execution it hands over as the
parent's, `_execution_is_parent`). `/api/spawn` also counts that name as
omitted for the light tier, so a `light` spawn naming the worker gets the same
pins as one that omits it, from the worker or from its Bot's conductor chat:
both ask the one predicate, `mate_worker.names_own_worker`. The run turn
publishes the session as the
Bot's worker (`note_worker_session`), so its backend selection and kit
follow the Bot, and refuses a worker whose backend cannot carry its kit
(`worker_kit_backend_refusal` over `crewmate_worker_backend`, or the spawn's own
`backend`) with `capability_harness_unsupported`. A Bot on a shared
template, and a crew spawn that names its `agent`, are unchanged.

A named-but-unknown agent is **refused**, never silently answered by the default
agent, with the machine-readable code `agent_not_found`. That refusal is a
privilege boundary: the default agent frequently runs at broader approval, so a
typo'd or injected name falling back to it would be an escalation at the manager
primitive. An empty `agent` still means "use the default".

Conductor mode resolves the Bot server-side instead of relying on the
coincidence: `spawn_run(crew=<member>)` forwards `crew` in the request body
(`mcp_tools/spawn.py`) to `dashboard/messaging_api/spawn.py`. That handler
refuses a name that is not a key of `config.agents` with `404 unknown_member`,
and otherwise derives the member's execution (its store and template) through
`derive_execution` → `resolve_member_execution` before the spawn reaches
`subagent._validate_agent`. A crew name therefore never quietly runs the
default agent under a stale name. A caller with an app claim that names a Bot
with a memory store or a chat of its own gets the same `404 unknown_member`,
and one whose parent session is such a Bot's gets
`409 member_identity_unavailable`; neither reaches the manager ("An app's
session never runs as a Bot", above).

## Crew capability drafts

The Crew editor has an independent Capabilities rail pane with MCP, Tools,
Auto-approved and Skills categories. It stays mounted while hidden so both its
local draft and its signed server preview survive rail changes. Its footer owns
Discard draft and Review/save; the generic crew save cannot discard a capability
draft. Closing or opening chat asks before losing that draft. A capability
request in progress holds dismissal. Dirty and busy state reach the parent in
layout effects, before paint, so an immediate Escape after pasting cannot close
against an older clean state. Browser unload also warns about the draft.
Opening the embedded editor writes an explicit `tab=crews` route, so a resize
cannot replace its ancestry with the mobile root list. On narrow screens the
member identity owns a full header row. The capability form scrolls independently
above a non-overlapping footer. The horizontally scrollable category strip does
not flex-shrink when an expanded transport form exceeds the pane height; all
category labels retain their full height. Review shows values from the server's sanitized
projected rows, never from secret-bearing local drafts. Source validation errors
are distinct from provider loading failures.

The editor reads and writes through `api/crewCapabilities.ts`, using the shared
transport. Preview and save send the same explicit inheritance operations; save
adds only the server-issued preview token. A stale version preserves the draft
and requires reloading and reviewing against the new version. Save success never
stands in for runtime application: runtime status comes from the server and
active sessions are not promised a hot reload.

The legacy template pane, which saved instantly and locked reset and publish
while a capability draft existed, is retired with the classic Bot sheet;
see the Dashboard surface note under Owner-reviewed capability inheritance. A mask is never a literal replacement value.
The form can keep unchanged secrets, select a configured connection, or replace the
whole transport using a blank form. MCP set operations carry a complete transport
plus RFC6901 `retain_paths` for unchanged `[REDACTED]` leaves. Each pointer keeps
its original member/revision binding. Editing a hidden value removes that pointer;
a typed mask without a retained pointer blocks preview. Hidden argument positions
and hidden map keys cannot move until their values are replaced explicitly.
Environment and HTTP header values remain password inputs. Managed transport
fields use the row's authoritative `managed` flag, independently of the connection
catalog; their supported enable switch sends only `disabled`. Absent prompt/model
rows can be set, and model choices use the shared advertised-model query. Version
hashes live in a collapsed details section rather than in the main status banner.
Parent-change and impact previews use the server's redacted projection.

## Ask cases and reroute (all four kinds)

One text says when a crew agent stops for a person. It lives in
`src/kiro_crew/context_assembly/output_contract.py`:

- `ASK_CORE` (`_ASK_CASES` + `_ASK_DONE_REPORT` + `_ASK_SAFETY`): reroute first,
  the five ask cases (a)-(e) stated once, what is
  not an ask (own time or round caps, reruns inside an approved count,
  rerunning runs the agent's own bug voided, a blocked step with an allowed
  path such as a refused protected-branch push that a feature branch and pull
  request can take, a clearly best option, a ruling already made, a done
  report even when the next step is the person's), and the safety
  holds (another spelling of a blocked effect is the same block; the reroute
  path must not hit (a)-(e) itself). The rules name no approval mode and no
  bypass of an approval: the gateway enforces approvals from outside.
- `CONDUCTOR_ASK_TAIL`: a worker's ask is a claim the conductor checks against
  (a)-(e).
- `WORKER_ASK_TAIL`: try an allowed path before `blocked` or `question`;
  `needs_human` only for (a)-(e).

The dashboard and channel critical-rules variants carry `ASK_CORE`. The
sub-agent variant carries `_ASK_CASES` and `_ASK_SAFETY` around its own
done-report sentence ("A report of done work is a statement; an offer of more
work is one plain sentence, made once."), because a child's reply goes to its
parent, and a workflow step's to its run's script, and never carries `[OPTIONS:]`.
The four crew kinds carry the core again
at agent rank, through five seams:

| kind | seam | text |
|---|---|---|
| Bot conductor (`kirocrew-mate-conductor`) | `context_assembly/agent_spec.py`, appended to `[AGENT SYSTEM PROMPT]` after the sub-agent span swap | core + conductor tail |
| Bot worker (`kirocrew-mate-worker`) | `mate_worker.py` `mate_worker_prompt()` | core + worker tail |
| Team lead (`kirocrew-team-lead`, conductor mode when `agent.crew_mode_agent` names it) | `agent_materialization/conductor_agents.py` `with_conductor_ask()`, appended at install by `service_agents._install_team_lead_agent` | core + conductor tail |
| Conductor-mode conductor (`kirocrew-conductor`, `kirocrew-ledger-conductor`) | `with_conductor_ask()`, appended at install by `conductor_agents._conductor_spec` | core + conductor tail |
| Conductor-mode worker (`kirocrew-worker`) | `agent_materialization/worker_agent.py` `worker_prompt()` | core + worker tail |

Where that agent-rank copy reaches the model beside the rules, the dashboard
or channel variant is its `*_ASK_HELD` twin (`_CRITICAL_RULES_ASK_HELD`,
`_CRITICAL_RULES_CHANNEL_ASK_HELD`): `_ASK_AT_AGENT_RANK`, a one-line pointer to
the agent prompt, stands where `ASK_CORE` was. `_critical_rules_for` picks a twin
on one of two positive readings, and the full variant on everything else:

- the agent prompt the same message carries in `[AGENT SYSTEM PROMPT]` (a session
  start, the re-injection after a compaction, or a resume that re-sends it) holds
  `ASK_CORE`. That covers the Bot conductor, whose core joins the block at render time,
  on every harness. On Claude Code it includes the part of that prompt the session's
  system prompt holds instead of the block; or
- the harness is KAS, the agent is one of the five crew kinds whose own spec
  carries the core (`ASK_AT_AGENT_RANK_AGENTS`: the conductor, its ledger alias,
  the team lead and both workers), and the session's `template://<agent>#prompt`
  record, written only when KAS applied that prompt from its wire definition,
  holds `ASK_CORE`.

A slim resume that sends no agent prompt finds no record (a load writes none), so
it keeps the full variant. Only Claude Code re-sends a named agent's prompt on a resume
([claude-code-provider](claude-code-provider.md)), and the rules beside it are the twin.
A sub-agent never gets a twin. The policy is never weakened: the copy that stays is the
agent-rank one.

Every other ask list (the `work_report` schema, the goal-conductor skill, the
worker-debate guide, the Bot conductor and worker pieces, `config/prompt.md`, and the
`ask_question` nudge) points at "(a)-(e)" instead
of repeating it, and names no place for it. The lesson headers say a lesson
that forbids an action still binds, and a lesson that says to wait or ask adds
no ask case. `deny_notice.POLICY_REROUTE_TEXT` is the one reroute line a
policy block and the dashboard's refusal recovery prompt share.

Known limit: a custom agent with `includeCrewContext: false` gets no CRITICAL
RULES, so the `work_report` schema's "(a)-(e)" points at nothing for it unless
its own prompt carries `ASK_CORE`. None of the four kinds sets the flag.

## Worker grill

On in every build but LTS, with no switch
(`docs/decisions/2026-12-20-worker-grill-and-worker-guidance-graduate-from-feature-previews.md`).
One owner: `src/kiro_crew/worker_grill.py`. A conductor's dashboard turn
(`worker_grill.GRILL_AGENTS`: the conductor, its ledger alias, the team lead and a
Bot's conductor) carries `worker_grill.GUIDANCE` in
`context_assembly/turn.interactive_guidance`: offer "Let workers grill it first"
for a costly two-path choice, and answer a pick with one `[GRILL: {...}]` card
line and a start-or-skip `[OPTIONS:]` line. What follows a pick is not in the
turn: before the conductor acts on a start, a skip or a decline, a pick of the
run-another-grill choice or the moderator's done, the turn sends it to the
conductor's part of the goal-conductor skill's `references/worker-grill.md`. That
part holds the start's shape, the card key and duplicate rules, the one moderator
worker, its brief and the rerun card. The turn keeps "A formal debate runs only
when the owner names one." inline, because it holds on every turn, not only after
a pick. It replaces the skill's unasked debate offer. A stored `worker_grill`
preview switch is ignored. In the LTS edition the
turn carries none of it (the same edition lock as conductor mode) and the skill's
own debate rule stands. Tests: `test/test_worker_grill.py`.

## Worker guidance and conductor rules

On in every build but LTS, with no switch
(`docs/request-for-change/rfc-conductor-worker-profiles.md`, v0;
`docs/decisions/2026-12-20-worker-grill-and-worker-guidance-graduate-from-feature-previews.md`).
One owner: `src/kiro_crew/worker_guidance.py`, whose `enabled()` reads the same
edition lock as conductor mode (`slack.features.conductor_mode_offered`). A stored
`conductor_worker_guidance` preview switch is ignored. In the LTS edition no
guidance or rules file is read, `work_dispatch` does not list `guidance` and
refuses one with `guidance_off_in_lts` before anything is created, the chip
route answers 404 `guidance_off_in_lts`, the chat and Board chips are not drawn
(`useCrewMode`), and no prompt carries any of it.

| Piece | Where | Rule |
|---|---|---|
| Guidance file | `~/.kiro/crew/workers/<name>.md`, `<workspace root>/.kiro/crew/workers/<name>.md` | Frontmatter `name` (the file's stem, lower-case words joined by hyphens) and `description`, then a body. Every other key is ignored and listed as ignored. A project file replaces a global one of the same name. Read through `safe_read_file_bytes_nolink` inside its folder, at most 32 KiB: a link or a file outside the folder is `unreadable`. Decoded as UTF-8 with one leading byte-order mark dropped, as the steering listing does; a conductor rules file is read the same way. |
| Offered files | `worker_guidance.offered` | Every usable file of both layers, by name, for every conductor chat: there is no per-chat list and no default. A child conductor is offered its own workspace's files. A `ConductorRecord.worker_guidance` (`{allowed, default}`) an older build stored is kept as stored (a header write and a rebuild keep it) and read by nothing. |
| Dispatch | `work_dispatch(guidance=)` -> the record route's create (`work_ledger_conductor._dispatch_guidance`) | Refused before the create: `guidance_wrong_agent` (not `kirocrew-worker` or a Bot's `kirocrew-mate-worker` with `agent_kind` omitted or `template`, `worker_guidance.WORKER_AGENTS`), `guidance_unresolved` (no usable file has the name). Omitted: the item runs with none. The body is kept under `work-ledger/guidance/<sha256>.md`; the item records `guidance: {name, path, hash}` (server-owned, no crew-log entry, kept by a rebuild). |
| Worker prompt | `context_assembly/agent_spec._render_contract` | For `kirocrew-worker` and `kirocrew-mate-worker`, the bound item's kept body under `## Worker guidance (from <path>)`, after every placeholder is filled and with structural markers neutralized. Read through the session's binding, so a re-bound worker follows its new item. A body whose hash no longer matches is not read. |
| Conductor rules | `~/.kiro/crew/conductor.md`, then `<workspace root>/.kiro/crew/conductor.md` | Appended after a shipped conductor's (`CONDUCTOR_TEMPLATES`) whole contract in `_resolve_agent_prompt`, each under `## Conductor rules (from <path>)`. |
| Conductor note | `context_assembly/turn.interactive_guidance` | One `- <name>: <description>` row per offered file (at most 50 per layer, as listed), after how to pick: one file per stock worker item whose description fits its work, none when nothing fits. No note when no file is usable. A Bot's chat (`kirocrew-mate-conductor`) gets the same note, worded for `kirocrew-mate-worker` items, only while it is taught one-call `work_dispatch` (`member.dispatches_in_one_call`): its four pre-approved calls carry no guidance. It gets no conductor rules. |
| Chips | `components/crew/WorkerGuidanceChip.tsx` | The chip at the top of the Board's Status view Overview, only when viewing the root chat: a read-only list of every file with its layer, name and description as the note shows them, a line on how the conductor picks, which workspace file hides a global one, and each broken file with its error; and each Board item's guidance name with its path on hover. Its Conductor rules section always lists both `conductor.md` places from `rules_layers` (the route's `rule_layers`), each with who it reaches (global: every chat on a built-in conductor, `CONDUCTOR_TEMPLATES`; workspace: those of that workspace) and its state: `found` (read), `unusable` (there but not read), `missing`, or `no_workspace`. |

A guidance or rules file is text only. It never grants a tool, an MCP server, a
skill, a model, an approval, a sandbox tier or a memory change; the heading
above each one says so. Tests: `test/test_worker_guidance.py`.

## Boundaries

- A crew's `triggers` is free text read by a model. It is not a matcher, and no
  regex interprets it.
- `POST /api/agents` requires an explicit `kiro_agent`; the silent `"kirocrew"`
  default is refused, because it made every template-less crew an alias for the
  default agent. A template absent from the installed listing is accepted with a
  warning rather than refused, since an edition may resolve a row the listing
  cannot see.
- A credential-shaped crew name is refused at creation, and roster values are
  masked for every caller but the owner. An already-stored name is not renamed
  retroactively, which is why the owner keeps reading it verbatim: a name must
  be legible to be renamed.
- `kirocrew`, `kirocrew-conductor`, `kirocrew-pipeline-conductor` and
  `kirocrew-security-conductor` are in `UNADVERTISED_AGENTS`, so they never
  appear in a rendered roster.

## Tests that pin this

| Test | What it holds |
|---|---|
| `test/test_pruned_crewmate_records.py` | Records bound to a pruned synced Bot decode as their template for every reader (chat resume, subagent continuation and inheritance, prompt builder); owned members still refuse; the first send of a resumed pruned chat is admitted by the session CAS while a real concurrent change is still refused |
| `test/test_dashboard_agents_composition_contract.py` | The agents handlers keep their surface across the `agent_admin` split: every base name still resolves on `handlers/agents.py`, routes and the handlers package reach the same objects, each owner runs on the facade's globals so a test's patch reaches it, and what repository guards read in `agents.py` stays there or is re-keyed to its owner |
| `test/test_agent_execution_catalog.py` | Read-only catalog, same-name member/template choices, requesting-project isolation, private-template exclusion and explicit discovery failure |
| `test/test_agent_templates_endpoint.py` | Templates roster marks editability (a row with no spec file beneath the agents directory — empty, foreign or absent `filename` — is read-only for the runtime's reason) and references (crews, default, the conductor-mode agent, schedules by what they dispatch — sequence over dormant `agent_id`, the captured execution's template over a stale or empty `agent_id`, script jobs over neither — chat-folder pins, webhook pins, private copies) and masks package-controlled strings like the sibling rosters (the delete refusal's references too); a row whose filename is absolute, traversing or nested names nothing to delete (404, file intact); create writes a minimal runnable spec or a lineage-free copy (re-read inside the spec lock, where the source name is re-resolved and must reach exactly the probed file — a second claimant or a replacement refuses, nothing written) and refuses taken, bound (in the base or only in the overlay), reserved, ambiguous and malformed names; delete refuses read-only and referenced templates (listing the references), a name two files reach — a crossover or a same-name twin the roster would collapse (neither unlinked), a row whose file does not answer to the requested name, a second claimant that lands after the probe (ambiguity re-checked under the lock) and a row that calls a package file plain (the file re-read and classified under the lock), checks and unlinks inside one folder-store hold rather than from a snapshot, counts a binding that lives only in `config.local.json`, does not count a template that merely shares the default crew's alias, holds the schedule store's own lock from the reference walk through the rename (probed on both sides) and answers 503 `schedule_store_busy` with the file intact when another holder keeps it past the bounded wait, names a schedule written past the lock (warning + SEL row), fails closed on an unreadable cron store before the unlink (503, file intact) and only warns after it, retires the file as a one-deep tombstone (renamed before the older grave goes, so a refused rename keeps both; same-second graves stay distinct; the sweep spares a live template whose name looks like a grave), runs both mutations through the drained seam, and removes an unreferenced one; create re-scans by declared name under the lock; a successful create and delete emit operation-labelled SEL events; a create publishes its name to the dispatch snapshot before scheduling the rescan and a delete awaits the rescan before answering (a refusal touches neither); the detail PATCH writes the definition keys on an owned template, refuses them on a package one, refuses every key on an ambiguous name (neither file touched) and a claimant landing after the scan (re-checked under the write lock), classifies the targeted file rather than its name, and validates their shape; a PATCH carrying `mcpServers` or `resources` is refused by name (`400 definition_key_read_only`) with the file untouched |
| `website/src/test/AgentTemplatesTab.test.tsx` | Grouping by origin, the two-control action row with its overflow menu (enroll hint, Delete vs Duplicate-to-edit by editability), the definition save through the detail PATCH (changed keys only — a prompt-only save never resends the model), the dirty-draft guard on row switch, on a background refetch, on Discard (asks; declined keeps the draft) and on New custom agent (a create never inherits the previous draft), a saved skill list written into the detail cache before the refetch lands, the saved confirmation in the bar's slot and the visible Add tool label, a delete naming the deleted template over the next row and, on a narrow viewport, returning to the list, every in-app link routed through the shell's leave gate with its target, `beforeunload` armed only while dirty, a rejected detail read rendering its error rather than Loading, a refused save reported inside the save bar beside Save and cleared by Discard, resources as plain rows, string-only MCP fields from a hand-edited spec, one Skills heading, the referenced-delete dialog (opened directly from the row's own holders with no confirm or request, and from the server's refusal when a holder landed later; including a chat-folder row, a private-copy row that links to its crew, and a conductor-mode row that names `agent.crew_mode_agent` with no link), a private copy's Open Bot, the usage line naming folder and webhook holders with each holder linked to where it is held, blank vs `from` create with the created row selected after the roster refetch, an enroll refetching the Bot roster, and chat-with in the template namespace (enabled while dirty, behind the discard confirm) |
| `website/src/components/RestartButton.cov80.test.tsx` | Apply & Restart (mounted in the Connections header) asks first, naming what stays (chats and history), what finishes first (a running reply or scheduled run) and what does not wait (agents in a channel restart at once; in-flight shared MCP calls fail); declined does nothing, and the confirmed paths (success, failure, in-flight, MCP reconcile) run with the ask answered yes |
| `test/test_chat_agent_kind.py` | `agent_kind` on local slot create and switch, and a relay-archive switch refused with `409 relay_archive_read_only`: template picks skip the member store pin, name and kind persist atomically, an unresolvable stated kind is `409 agent_choice_unavailable` refused before any slot is minted, an unknown kind is `400 invalid_agent_kind`, a member thread refuses the same-name template kind, the slot projection carries the committed kind |
| `test/test_open_slots_persistence.py` (`test_restore_carries_the_agent_selection_namespace`) | A template-picked slot restores as a template pick; an unknown persisted kind reads as name-only |
| `test/test_select_crew.py` | Roster excludes the default crew (triggers or not) and every triggerless crew, carries `default_agent` plus guidance; an entry and a `route_crew` match or `unavailable` entry carry `display_name` only when it differs from the key; a named crew returns its bindings; an unknown name returns `error` plus `available`, each key followed by its differing label; the schema accepts spaces and dots in a crew name |
| `test/test_crew_reasoning_effort.py` | Per-crew effort reaches a crew dispatch |
| `test/test_members.py`, `test/test_members_dm_thread.py`, `test/test_members_dm_thread_activity_and_briefing.py` | Slug validation and containment, activity recording and dedupe, DM-binding canonicality, rules and briefing reads, briefing endpoint |
| `test/test_chat_send_agent_model_default.py` | The crew model default a new session starts on |
| `test/test_cron_conductor_scripted.py` | A scripted `cron_add` from a Bot's conductor is dispatched like any caller's |
| `test/test_mate_conductor_parity.py` | Every section of the root conductor's charter is a shared rule the Bot's conductor is told, a heading, or allowlisted with a reason; no Bot piece copies charter text; every MCP server, tool, auto-approve grant and mapped skill of `kirocrew-conductor` is on `kirocrew-mate-conductor`, both read through the per-session projection, or allowlisted; no allowlist entry is stale; a planted root-only section, server, tool, grant or skill is caught; the team lead's installed prompt carries every shared rule and `goal-conductor/SKILL.md` keeps a pointer to each one it no longer restates |
| `test/test_mate_worker_parity.py` | Every section of `kirocrew-worker`'s prompt is a shared work-protocol rule the Bot's worker is told or allowlisted with a reason; `worker.principles` names only shared rules and copies no worker text; the Bot's worker is told its reply reaches its Bot and never that a silent turn wakes nobody; both workers carry the same coding rules; no allowlist entry is stale; a planted worker-only section and a reworded copy are caught |
| `test/test_mate_config_migration.py` | The upgrade migration carries a shared template's or a `crew-<hex>` copy's kit and nothing the worker base has, gives a default-template Bot a file that adds nothing, gives the conductor-bound first Bot what a default-template Bot gets, leaves a binding without a `member_id` alone without a log line above DEBUG, records the kit's source, skips and logs a Bot whose worker would differ (binding and disk untouched), changes nothing on a second run, leaves a hand-made rollback alone, and the carried capabilities read as already there |
| `test/test_mate_user_actions.py` | A card's Apply, Decline, Undo and failed Apply each queue one line on the Bot thread that raised it, a replay none; a card answer that `[CHANGE CARD RESULTS]` reports is one line pointing at that block and never restates the card, and only a refused Undo or a repeated failed Apply names it; an apply that woke on its own (`REQ_CARD_OWN_WAKE`) sends no second note; a goal card's Apply and Undo send none; a milestones card's Decline sends none; a card in the main assistant's chat tells nobody; Run in terminal ran, copied and failed reach only the owning Bot thread; queued lines go out as one idle turn and wait out a busy one |
| `test/test_terminal_bash_end_mark.py` | The table in "When a run has ended", fed through the real transport: which run our mark ends, with which exit code and output, and what falls back to the prompt; a mark split over two reads, another id or another tool's mark, output past the scrollback, typing after and into a run, Ctrl-Z. Then this host's real Bash through the real route: each kind of command, `$?`, `$_`, `PIPESTATUS`, history and environment under `set -u`, `set -a`, `set -x`, an odd `IFS`, traps and profile additions, a wrapping tool, and a lost hook |
| `test/test_terminal_run_output.py` | A run's output is cleaned (escapes, carriage returns, the echo, a two-line prompt with a clock, an erase-to-end-of-line redraw, the next prompt; output that ends like the command or looks like one prompt line is kept), scrubbed before the cut, and a key body without its header is dropped while commit ids stay; an exit mark inside the output is not the run's status; a line above the first prompt costs no output; output equal to the prompt is kept (bash's too) and a `cd` leaves only its changed line; the tab notes the paste-off mark as it records output; the first key typed after the command ends the read (the terminal's own replies do not), an unmarked builtin is not reported finished, a builtin waiting for input is not done, the terminal source keeps the per-source context limit, every line of a multi-line block keeps its output, and a zsh run waits for its line editor to take the command, cut to 200 lines and 16 KB, and its exit code read from OSC 133; the line says exit 0, non-zero, still running or no code, scrubs a secret and keeps injection text inside its fence; a Bot thread and a Bot's conductor chat hear it as their line, and a plain chat, a conductor mode root, a folder's conductor and a worker get it as context and a turn is scheduled, and a full queue says so in a notice; a run past the wait is queued with no turn and its end delivered once; a run that was typed into is delivered when it ends; a copied, failed or unreadable run says so in the chat; a tab closed mid-run starts no turn; another chat's tab is not read, a tab is read once; a chat opened again under the same key gets nothing; a tab closed mid-run is not reported finished; a child too quick for a poll ends on the prompt drawn again; typing at the returned prompt keeps the run done; a long first line whose mark the scrollback lost keeps its tail; a teammate and an app token are refused |
| `test/test_gateway_wake.py` | The idle wait both gateway turns share, on a real slot: an idle chat starts at once, a running turn, a queued message, an open approval and a Pause are waited for, one wake per kind and chat, none once no longer needed, a held wake says so and starts nothing, a closed or replaced chat and a stopping gateway start nothing, and a failing look ends the wake so the next call starts again |
| `test/test_card_continuation.py` | A card's Apply, failed Apply and Undo start one gateway turn in the chat that asked once it is idle, with the results in its model message and no person's request; a Decline, a turn that heard the results first, a Stop after the outcome (the chat's or its linked thread's), a spent limit, a closed or replaced chat and a stopping gateway start none; cards answered together share one turn; a Bot's own thread keeps its note; a linked chat answers in its thread |
| `test/test_terminal_run_wake.py` | On a real slot, an ended run starts one turn holding its output, as the gateway's own words; runs that end together or mid-turn share it; a message sent or queued first takes the output and no turn follows; an open approval is waited for; a Stop, a spent limit, a closed or replaced chat and a stopping gateway start none |
| `test/test_mate_thread_wakes.py` | A worker's turn end wakes its Bot once; no wake for a session the Bot did not create or that this process did not witness; a busy thread gets one report (the latest, with the turn count) after its turn ends; a held report waits for the thread's next turn end; the excerpt's end marker cannot be forged; only the creator's send witnesses the link; a quiet worker end (`nothing_to_do`, no text) reports nothing and leaves a pending report as it was, while an empty reply without it or a reply with text still reports; every top-level turn end reaches the wake path with its quiet-end fact; after a person's dashboard Stop nothing held or newly arrived (a report, a user action, an app wake, a rebind or kept notice) starts a turn until the next turn that starts in the thread ends, an app token's Stop holds nothing, the turn that ends the hold delivers what was held at its end with no turn-end note of its own (a depth-1 turn's), and through real `_run_chat` turns (`turn_harness`) a synthetic recovery turn and a replay leave the hold while a person's message and a saved prompt's depth-1 turn (`/prompts get`) each end it |
| `test/test_worker_report_before_the_send.py` | Through real `_run_chat` turns (`wake_scenario.py`), the kept record holds a wake's reports while its turn is prepared and is empty when the model gets the prompt, and a wake stopped before its send leaves them owed and gives them once; a record left by a gateway that died before the send is delivered once at the next start, past the cut turn its thread shows; a prompt whose reports cannot leave the record is not sent; a stopping gateway, a cancelled write, another turn that runs first and a deleted Bot |
| `test/test_worker_report_usage_limit.py` | Through real `_run_chat` turns (`wake_scenario.py`), a report wake a spent usage limit refused leaves every report owed, repeats no wake at once, and delivers them all after the reset on a person's message or the card's Resume, while a clean, a server-error and a dead-process wake lose nothing; a report waits only while the limit row's reset is ahead, and for 20 minutes when the row names none or one already past; a wake refused with no reset ahead starts no turn by itself and sets no timer, also with an app's wake behind it, and the next report after those 20 minutes delivers it; a turn past the limit delivers at once, and a reset ahead starts no timer, also when a close is refused; the scenario refuses to run when a link in its folders leads out of them; a limit that lands while the flush reads the Dashboard line still holds the report; a limit hold the Bot's own chat does not show keeps no report; a newer report from the same worker is the one owed again, and an older one refused late never follows it; a queued message that meets the limit first keeps the report held; app refs behind a held report wait with it, through the reset and a flush nobody asked for, until the next ask after the hold, and none goes into the limit; a report sent again names the sign-in the refused wake was the first to name, and not one an earlier wake delivered; a wake that ends quietly after an older limit reset is not sent again, nor are reports the Bot began to answer before the limit, while a gateway notice, a workflow or sub-agent completion row or an empty reply is no answer; a refused wake is owed again when a full window drops its oldest row or the row it started after is gone; a message sent right after the limit row does not lose the reports, even when the row the wake started after is gone by then; a closed chat whose turn ends late leaves the reports of the chat opened again under its key alone, and a report a limit refused it reaches that chat; a turn that only ran a tool ends the hold; a chat opened again tells the Bot every turn end of a worker report it takes over; a completion row after the limit row neither hides it nor lets a wake start, while one a person pastes moves the chat on; reports stay owed when the retry of a wake that met a server error meets the limit, and are sent once when a retry gets through, when the process died, or when both happen; a thread with a new report reads nothing on the loop: its ask reads the tail the thread was rebuilt with, and its flush reads the rest off the loop before the limit check |
| `test/test_worker_report_usage_limit_restart.py` | A report a usage limit refused is back in the kept record and reaches the Bot once after a restart, at the next turn end while the chat still ends on the refused turn's card; one an earlier process held goes out at the turn end after the hold, though the refused turn's card reads as a cut turn, and nothing sends it by itself; after the hold neither a record write that recovers nor a chat rebuilt after a close sends a refused batch by itself, also when a turn end or a report came during the hold, and the next turn end delivers it; neither does a report the limit held with no wake of its own refused, or one it declined while the removal was written; a report asked for during the hold sends nothing when its flush runs past the reset; a turn end a paused flush met still sends the refused batch at Resume; a closed chat's late turn end sends none of the chat opened again; a batch whose removal write fails at the turn end after the hold goes out once a write lands; a report that comes during the hold sends nothing when its own flush runs past the reset; an app's wake behind a refused batch lets no record write send it; the owner's program's recheck sends no refused batch again; a report asked for in the hold sends nothing once a session switch row lands, and a closed chat's turn end after the hold does not send the reopened chat's batch; the ask a turn end makes keeps no closed chat alive; a limit that lands while a removal is written holds the batch, and a closed chat's late refusal then joins the wake going out; a refused report the full record has no room for stays in memory and leaves the others saved; a Bot deleted while its report wake runs is owed nothing when the limit refuses that wake, kept or sent again, and one deleted while that batch's removal is written starts no wake |
| `test/test_worker_report_usage_limit_wakes.py` | After a usage limit's reset, an app's wake request, the owner's program's wake and a person's Resume of the Bot each send the report batch the limit held, and the wakes go in the turn after it; so does a wake refused because refs held through the hold filled its caller's queue |
| `test/test_mate_upgrade_notice.py` | A moved Bot's notice is posted once and never on a later start, never by a Bot created after the upgrade or on a thread whose binding names another member, reaches a thread not open at startup at its next turn end, and is owed only by Bots the migration moved |
| `test/test_member_rebind_notice.py` | A chat whose `member` record keeps an agent its Bot is no longer set to gets one notice naming both agents (the one the record runs, a Bot's own file read as the conductor), never again for that agent, again for a later rebind, end to end through turn admission; a Bot's own thread also gets one hidden turn after the current turn, or at its next turn end when the flush had no turn to wait on; a chat that follows the binding, a `template` record and a member the config no longer names get none; a binding the agents snapshot does not know is rescanned once |
| `website/src/components/chat/crewmateBubbles.test.ts` | What a Bot's chat draws (machinery dropped, speech and user-facing rows kept, same array back when nothing is dropped) and the run rule (first/middle/last, single, breaks on a user row and a pending approval but not on a long silence, reads through a resolved approval and an untimestamped streaming row, corners on the left side only); a queued message drawn where it was sent, the requeued twin, undrawn queued rows and injected (cron / app) queued rows dropped; when a send is still awaiting a reply |
| `website/src/test/ChatPane.crewSteerLandsNow.test.tsx` | A Bot's responsive Send end to end, including one stable bubble through a queued receipt in either order with its push, a later reply drawn below a queued message and the drain keeping order and node, and the typing bubble from Send until a reply, a refusal or the answering turn's silent end |
| `website/src/store/chat/queue.responsive.test.ts` | Exact queued-send identity, and a Bot send keeping its index, `ts` and key through push, drain, a missed push and a refresh, while a Sessions send still lands at the end |

## Retired: Crew Mode

Crew Mode was the `"crew"` chat-slot mode: one session whose messages became
durable queue entries, a single-flight decision agent that routed each to a
topic, and one continuable sub-session per topic, with results forwarded back
under `↩ re:` attribution. Its control plane lived in `crew_chat.py`; its
design of record is
[`../../request-for-change/rfc-orchestrator-chat-sessions.md`](../../request-for-change/rfc-orchestrator-chat-sessions.md).

It retired in favour of the Crew Members page, which inverts the model: instead
of one nameless session fanning out to topics, each crew is a named member with
its own standing thread. What remains, and why:

- **No ingress.** `"crew"` is in neither `_CREATABLE_MODES` (`chat_handlers`)
  nor `_VALID_MODES` (`chat_folders`) nor the fork override allowlist, so a
  session can no longer be born or switched into it. A caller still sending
  `mode: "crew"` on auto-create gets a plain slot (the value is dropped like any
  unknown mode); on the create and switch endpoints it is `invalid_mode`.
- **Existing sessions come back as plain chat.** `chat_persistence._restored_mode`
  maps a persisted `mode: "crew"` to `""` on both restore paths. The transcript
  is untouched and still renders; nothing is migrated and nothing is deleted.
  The store the mode kept under `<data home>/crew/<folded key>-<digest>/`
  (`queue.json`, `topics.json`, `forwards.json`, `slot_key`) held only routing
  state — it is neither read nor removed, and a reader who wants the disk back
  may delete that directory by hand.
- **Old transcripts keep their shape.** The frontend's `TurnBlock.isCrewReply`
  still honours the persisted `meta.crew_reply` marker so a forwarded topic
  answer in an old session renders outside the collapse pane, as it did when it
  was written. Nothing writes the marker any more.
- **The autonudge crew/member boundary keeps its vocabulary.** `autonudge_authz`
  still lists `"crew"` beside `"member"` in the modes that refuse an outside
  arm. With no slot able to carry the mode the entry is unreachable, and it is
  left in place rather than re-litigating a security boundary.

The sidebar's create menu carries no entry that creates a
crew-mode session: `/members` is reached from its rail item.

## Conductor mode in the dashboard: the person's lists

The server rules are in [Conductor mode](#conductor-mode) above: a conductor's **crew
members** are the rows stamped `crew_root: <root key>`, the root carries
`crew_mode_root: true`. The dashboard reads every row (`GET /api/chat/slots?crew=all`,
and the live slot frame carries them all) and leaves crew members out of the
person's lists on the client.

**The dashboard's conductor mode is on in every build but LTS.** It left Feature
Previews (`docs/decisions/2026-11-14-conductor-mode-graduates-from-feature-previews.md`):
there is no switch, and a `crew_mode` key a person's `dashboard.feature_previews` or
browser still holds is ignored. The LTS edition keeps it off by the maintainer's ruling, as it
did while it was a preview there (RFC rfc-crew-lts-edition D12). `crewModeEnabled()` in
`website/src/lib/crewMode.ts` is the one read of that: on only once the edition lock is
known and is not LTS (`featurePreviewLockKnown() && !previewFlagsLocked()`). The lock
is known from the `kc-locked-controls` cache (an oss gateway's answer is kept as `[]`)
or once the config schema read answers, so an LTS dashboard opened with no cache never
shows conductor mode, not even for one read. `useCrewMode()` subscribes to the same
state for a component or memo that must redraw when the gateway's lock arrives. A one-shot
action that is never redone waits for the lock through one helper
(`whenFeaturePreviewLockKnown` / `useFeaturePreviewLockSettled` in
`website/src/utils/editionLocks.ts`, bounded by `FEATURE_PREVIEW_LOCK_WAIT_MS`, 5 s)
and goes ahead as if conductor mode were off when it lapses: the chat page's first
pick (`useChatPageSessionController`) and a new chat's conductor mode default
(`store/chat/lifecycle.ts`). A stored conductor mode filter is rewritten to off only in
LTS, never while the lock is unknown. Every rule in this section and in
[Conductor mode](#conductor-mode)'s client half reads through it:

| Build | What the client does |
|---|---|
| every build but LTS | Everything below |
| LTS | `gatewayRunsCrewMode()`, `isConductorAgent()` and `runsCrewMode()` answer `false`, as for a gateway without conductor mode: no composer switch, no welcome, and the agent picker and chords list every conductor. The one ungated read is the row's raw `crew_mode_root` stamp, the server's own classification of a conductor mode root (`crew_mode.slot_is_crew_mode_root`: a Persistent session nothing dispatched): a root that has a user message offers no agent picker (main pane or Split View pane, and no conductor mode mark), and `agentCycleTarget` answers `null` on it (its `locked` argument), since the gateway refuses every such switch (`409 crew_mode_locked`). A conductor chat that is no root (Incognito, Temporary, dispatched) keeps its picker and chords, as the gateway lets it switch; the chords still never land on a conductor. A Crew tab restored from storage is withheld from the side panel strip, its stored state kept. `crewModeRoot(row)` and `crewRootOf(row)`, the only reads of the two stamps, answer `false` and `''`: no crew card, eyebrow, filter row (a stored conductor mode filter is turned off, its key rewritten to `0`), Crew tab, breadcrumb or approval card; `crewModeView` hands the rows back unchanged, so a crew member is an ordinary row; its approval and finished turn alert like any chat's, in its own name and slot (`crewWorkerRoot` answers `''`, `crewWorkerQuiet`); and its approval is decided where it is shown |

A chat already in conductor mode, read by an LTS dashboard, is an ordinary chat on its
conductor agent: its transcript, composer and agent label as for any chat, and its
crew members are rows of the list. Once it has a message it offers no agent switch,
since the gateway keeps it on its conductor. Nothing is hidden or unreachable. The gateway
does not read the edition lock for this: the conductor mode lock (`409 crew_mode_locked`),
the unfiled crew members and the stamps all stay.

| Rule | Where |
|---|---|
| The one client filter is `crewModeView(rows, rootsOnly?)`: drop every `crew_root` row whose root is a row of the same list; `rootsOnly` keeps the roots alone. A crew member whose root is closed keeps its row -- no Crew panel lists it, the server keeps its stamp, and its own approval or question must still reach the person -- so the sidebar, All Dashboards and the Command Bar's Needs You show it and its approval as any chat's. `selectPersonSlots` is the memoized store read of it. The `crew_root` drop went live with the Crew panel (the side panel's Crew tab), which lists a root's crew members; the part before wired every person-facing list through this one function with the drop inert, so no list ever lost a row it could not reach elsewhere | `website/src/lib/crewMode.ts`, `website/src/store/personSlots.ts` |
| Neither a close nor the page's own pick lands on a crew member: `deleteSlot` leaves `crew_root` rows out of both landing sets (the sidebar's displayed order and recency), and the chat page's auto-open reads `autoOpenRows`, so a first visit or a close with only crew members left creates an ordinary chat. A crew member opened on purpose stays open. On a Shared Crew the page's fallback to the first of those rows also skips one another person started (`pages/chat/sharedCrewLanding.ts`) | `store/chatSlice.ts`, `lib/crewMode.ts`, `pages/chat/useChatPageSessionController.ts`, `pages/chat/sharedCrewLanding.ts` |
| `website/src/lib/crewMode.ts`, `website/src/lib/crewWorkers.ts`, `website/src/pages/chat/command-center/CrewWorkerList.tsx`, `website/src/pages/chat/command-center/ConductorModeCrewPanel.tsx`, `website/src/components/crew/` | The dashboard's conductor mode helpers (`runsConductor`, `withoutConductors`, `crewModeView`, `agentCycleTarget`, the worker groups), the side panel's Crew tab (shown as conductor mode) with its Status \| List switch, and the crew marks: badge, breadcrumb, turn-on effect, the labelled turn-on control, then one coloured bolt with no visible mode name in the active composer (a Split View pane's too, a crew member's naming its role) and before the Sessions title. Before the first message the composer keeps the labelled, pressed chip as the way off, a Split View pane's too: its chip row holds that chip, beside the memory-mode chip when the pane can put a replacement session in its place, and its switch opens no Board, since the side panel shows the main chat's session. Both read-only bolts reveal their name on hover, keyboard focus and touch. Only the Sessions bolt guards presses (`stopRowGestures`). It stops the four the row acts on: mousedown (mouse drag), touchstart (touch drag), click (switch) and auxclick (open as tab). So a long press on it never arms the row's touch drag while the same hold on its title still lifts the row. It also cancels the default of a touch or pen pointerdown and of a touch or pen `contextmenu` without stopping them, because Radix's `ContextMenuTrigger` skips a `defaultPrevented` event: a 700ms hold or an Android long press on the bolt opens no row context menu and does not lift the row, the same hold on the title still lifts the row (its 250ms touch drag disables the trigger, so no menu follows), and a mouse right-click on the bolt still opens the menu. Its pointerdown, pointerup, mouseup and dblclick bubble: the tip's own handlers run, a document pointerdown closer still sees the press, and rename needs no stop because the row opens it only on a double-click inside `[data-session-title]`. The composer bolt stops nothing, so pressing it closes an open attach menu (a document mousedown closer) or filtered dropdown (`useFilteredDropdown`, document pointerdown and click) like any press outside that menu; the composer's says the plain status "This chat runs in conductor mode" and names no action. The Sessions bolt is a 24px box placed out of the 20px title line (`absolute` at its static position over the title's `indent-6`), so a conductor root row is a plain row's height, and its tip opens below, clear of the Sessions search. Its touch target stays inside that real 24x24 box, with no `mc-touch-hit` expansion into the adjacent title; the isolated composer bolt keeps the 44px coarse-pointer expansion. Exact-point hit-testing on visible title text reaches the row rather than bolt help; the capture harness also checks a native touch on the title. The positioned content column clips horizontally only (`overflow-x-clip`), leaving the bolt's vertical overhang and full focus ring visible even on a root with no meta or status height; long titles and tags still clip, and the bolt adds no row height. Touch pointerup opens each bolt's tip directly (`useInstantTip({ openOnTouchRelease: true })`, the bolt's own option, not `openOnTap`, whose consumers keep opening from the replayed hover/focus before their click), so a first no-focus tap and a retap after scrolling both work without mouse replay or another focus event. Replayed mouseleave keeps the hint open, while blur, Escape, an anchor-moving scroll or capture-phase pointerdown outside the current anchor closes it. `website/scripts/capture-25851-crew-mode-row.mjs` pins the four corner hits, full focus ring and horizontal clipping on a no-status root, the touch paths, the tips, the pressed chip idle and hovered, a mouse press on the composer bolt closing the open attach menu, and an 800ms native touch on the Sessions bolt that neither lifts the row nor paints its context menu while a 400ms one on the title lifts it, on the built SPA |
| The Crew tab's list has two sources. The slot store's own rows -- every open slot stamped `crew_root` for the root, a peer's left out -- are shaped as list rows (`liveCrewWorkers`: state to status and group, lineage from `created_by`) and are always in, so a crew member the person's lists leave out is reachable from the tab whether or not the gateway serves `GET /api/chat/slots/{root}/crew-workers`. That route adds what the store has not (closed crew members, the ledger item, the summary, the server's own group) and its rows win where both name a key (`mergeCrewWorkers`). A 404 on a crew route (an older gateway, or the part that serves it has not landed) is NO DATA, not a failure (`crewRouteNotServed`): the list, the sidebar row's crew summary and the Timeline say nothing is wrong and hand nothing to the agent -- the list shows the open crew members or "No crew yet", the Timeline one muted line that this gateway has no timeline yet -- and the route is not polled again. A read that fails for a real reason still says so. The route is re-read when the slot store says the crew moved (`useCrewWorkersPush`: a crew row's state, title or `parent` from the lineage push, or the `crew_work` of the root or of a sub-conductor, which the gateway follows for any crew member that dispatched another), one coalesced re-read per burst, with a 60 s poll for what no push carries; the gateway keeps each root's closed workers, their titles and every ledger store's facts until the session tree, the live keys or that store's change mark moves (`crew_workers._root_cache`). An answer lists every live worker but only the newest `CLOSED_WORKERS_PAGE` (200) closed ones, newest created first by the session tree's creation records, plus the closed ones whose ledger item is still open and the closed leads above any worker it lists (`_closed_page`), and names how many older ones it left out (`closed_omitted`), so it stops growing with a long-lived root; `?closed_limit=N` asks for more, and **Show N more** under the List's Finished fold and a Bot's Done group asks every later read for one more page (`showOlderCrewWorkers`). Those counts, the List's session count and the sidebar row's tooltip include the left-out ones. Each row carries `created_at` (epoch ms from the session tree; 0 when unknown, as for a remote worker), and the **Unfinished first / Newest / Oldest** switch (`CrewWorkerSortSwitch`, stored value `default` for the first, kept per browser under `mc-crew-workers-sort`) orders each set of siblings by it, a member with no creation time after the ones that have one; under Newest or Oldest a card's time reads "Started ..." instead of its last activity (`crewTree`) | `website/src/lib/crewWorkers.ts`, `website/src/pages/chat/command-center/CrewWorkerList.tsx`, `src/kiro_crew/dashboard/handlers/crew_workers.py` |
| A PEER's crew members stay rows in the federated session list (`sessionSources.ts`): a local crew member leaves the list because its root's Crew panel lists it, but a peer's root opens in the crew window, which has no such panel, and the panel reads this gateway's slots and routes, so for a peer's crew member the list is the one way in. The rows keep their `crew_root` / `crew_mode_root` stamps for the marks | `website/src/pages/chat-sidebar/sessionSources.ts`, `website/src/hooks/useInstanceSessions.ts` |
| What a hidden crew member (its root open) owes the person rides on its root. The Command Bar's Needs You lifts a conductor mode root whose workers wait on a tool approval with the Approve pill and the count (`crewWaitingApprovals` over the FULL slot set, the count the fleet page's command center uses); the root's own approval, when it has one, reads as any session's. The sessions view still lists no crew member | `website/src/components/commandBar/CommandBarOverlay.tsx`, `website/src/components/commandBar/CommandBarOverlayRootRows.tsx` |
| Crew panel data: a worker's group (`approval`, `working`, `with_conductor`, `interrupted`, `waiting`, `done`; an idle worker whose own bounded loop will wake it, `ledger_wake.worker_looping` sent as `looping`, is `working`, and so is its milestone, its goal-board card and, when every open item loops, its conductor's row: "N running", no new word; any other idle worker whose slot row reads `interrupted`, its last turn ended with no reply, is `interrupted`, "Turn interrupted", and the conductor's row counts it as waiting), the root summary, the sub-dispatcher order, the Status view's milestone state, Done-when and Recap rules, and the steer receipt notice | `lib/crewWorkers.ts`, `pages/chat/command-center/ConductorModeCrewPanel.tsx`, `lib/crewSteerNotice.ts`, `types/index.chat.ts` |
| **What the conductor's row calls stalled.** Each open item in the root's `crew_work` that does not wait on a person carries `stale_at_ms`, the time it goes stale unless its worker's turn is running (`0`: never), from the ledger's own `is_stale`. Two kinds are always `0`: a remote worker's item, and an item with no worker and no report, which the Board shows as Not started, so the row names no crew member for it. A bound worker that never reported still goes stale, and so does an item that reported and then lost its worker. The conductor's patrol and the Board's `stale` flag keep `is_stale` as it is | `dashboard/crew_work.py` (`summarize`), `website/src/lib/crewWork.ts`, `website/src/components/crew/useCrewRootAttention.ts` |
| **The Status view cuts no text.** Every Status text wraps, a long word (a SHA, a path) included, with no ellipsis, line clamp or tooltip standing in for it. The Overview shows the goal's whole first sentence (`goalSentence`, parentheticals removed), the goal's whole own "Done when" sentence (`goalDoneWhen`, ending at a sentence end, never inside a number such as "0.63 s", or where `Plan:` starts) and, when the goal text has a `Changed:` part, its last entry as **Latest change** (`latestChange`): an entry starts with its time at the start of the part, a line or after a ";", and one that carries a date also says how long ago it was ("Latest change, 2d ago: ...", the entry's own stamp in the `title`), so a goal the main chat never re-planned reads as old. No `Changed:` entry, no line. The line reads only the goal text: nothing is stored for it and the conductor's prompts are unchanged. A milestone whose member sits in the List's Turn interrupted group and would read waiting, quiet or not started says Turn interrupted instead, in the sidebar's interrupted-line words for that member's session (`useInterruptedRowLabel`: then Resume, or the sign-in first; the words alone where its composer offers no Resume, or for a member whose session row this browser does not hold), then the PR it named and the member's last words. A milestone's right column is the time since its last report, a running turn's too (the spinner says it runs). The done fold reads only "N done", folded or open. A sort menu beside the Milestones heading (the session list's Sort by rows: Started, Updated, A → Z, each both ways) orders every group alike; its default, "Open by start, done by finish", lists open milestones in dispatch order, oldest first, and the done and dropped folds by finish time (`closed_at`, else the last report), newest first. The choice is kept per browser (`mc-conductor-milestones-sort`). Every sort compares parsed instants, never stamp text, because the ledger writes each stamp in its host's own offset. From six milestones up a search box (the Workers list's) narrows the rows by title, summary or PR number ("#62"), opens both folds when a search starts (the person can still fold and unfold them during it, and their own fold choice comes back when the box is cleared), and says "No milestone matches." when nothing does; the query is kept per root for the tab. Sort and search change only the rows, and while the box holds a query the header reads "Milestones · 3 of 12 shown" (matching rows, folded ones included, of every milestone) in place of the done count; the Recap and the Overview read every milestone. An accepted milestone whose session works again (a comment on a doc it made wakes it) leaves the fold while it works: it reads **Running**, without its summary (that is its done report), or **Needs you** while it waits on an approval, and returns to the fold when the session goes idle. Dropped milestones (closed as `abandoned`) fold the same way into one "N dropped" row below the open ones, folded by default; a rejected one stays in the open list, and the header still counts every milestone. The Recap's milestone sentence counts running milestones ("87 of 94 done; 7 running.") instead of naming them; waiting, stuck and quiet ones are still named | `pages/chat/command-center/ConductorModeCrewPanel.tsx`, `website/capture/conductor-mode-board-long.tsx` |
| **When a run is done.** The gateway sends the part only it holds as `run` on the root's `crew_work` (once its board has an item) and on `GET /api/crew-board` (`dashboard/conductor_mode_run.py`): with items and no active loop on the conductor's slot, `settled` is `done` when every item is closed and `stopped` when some are open, else `""`, and the board read also keeps a new goal that has created no item yet (the header's `goal_items_used` is 0) unsettled; `at_limit` marks a patrol that ended at its time or budget bound, and `patrol_on` whether the loop is on. Nothing is stored, so a new goal, a re-armed patrol or a new item leaves it on the next read. A stop the conductor made and one a person made both record `USER_STOP`, so no surface says who stopped a run. The Status view's Overview opens with one line (`conductorModeRunState`): **Paused**, **Waiting for you** (anything under Needs your input), **Working** (a turn or a milestone running, or an unsettled board with milestones whose patrol is on; a new goal waiting on its first milestone with no patrol and nothing running draws no line), then the verdict's **Done** or **Stopped**, each with one sentence and no numbers, and no control of its own: the panel's Back row stays the one way back to the main chat. No line says a final report exists: a stop at a limit or by a person sends none, and the board cannot tell them apart. No milestone and nothing running: no line. A rejected or abandoned milestone is `not_done` (a muted ✕, "Not done · failed its check" / "Not done · dropped") and is not counted in "X of Y"; a rejected one stays among the open rows, and an abandoned one sits in the "N dropped" fold. The Sessions row reads **Done** only when `run.settled` is `done` (a root with no ledger keeps the every-crew-member-done rule); a stopped run keeps the row's usual line. Known limit: the row's `run` comes from the work fold, which keeps no goal start, so a new goal with no item yet still shows the previous goal's Done on the row until its first item | `src/kiro_crew/dashboard/conductor_mode_run.py`, `dashboard/crew_work.py`, `dashboard/handlers/work_ledger_board.py`, `lib/conductorModeRun.ts`, `pages/chat/command-center/ConductorModeCrewPanel.tsx`, `pages/chat-sidebar/SessionRow.tsx` |
| While a crew member is on screen, the Crew tab opens with a **Back to main chat** row (`CrewPanelBack`, above both views); it reads **Open main chat** while the root is closed, and then reopens the root from its saved transcript before opening it. Desktop keeps the side panel open on the root; a phone lands on the chat. A failed reopen shows the inline notice under the row (`commandCenter.worker_reopen_failed`, with the agent hand-off). The row takes its label and action from `useCrewBack`, the one place a Back comes from; the worker view's breadcrumb (`CrewWorkerBreadcrumb`) uses the same `useCrewBack` on its root crumb, so clicking the main chat's name does what the row does, and its sub-team lead crumb opens that member the way its Crew tab row does (reopening a closed one first); the current member and its status stay plain text | `components/crew/useCrewBack.ts`, `pages/chat/command-center/CrewWorkerList.tsx`, `pages/chat/command-center/ConductorModeCrewPanel.tsx`, `components/crew/CrewWorkerBreadcrumb.tsx` |
| While one of a root's crew members is the active chat, the sidebar marks the root's row as its parent: class `session-crew-parent`, `data-crew-parent`, and a screen-reader line (`components.crewMode.parent_row_hint`). `ChatSidebar` derives `crewParent` from the active slot's `crew_root`; `rowView` sets `isCrewParent` only when no crew window covers the pane, and the mark never makes the root the active row | `pages/ChatSidebar.tsx`, `pages/chat-sidebar/rows.ts`, `pages/chat-sidebar/SessionRow.tsx`, `styles/crew-mode.css` |
| The List view draws the crew as ONE tree (`crewTree`): a finished member stays under its lead and is only styled (`data-done`, muted title). A top-level tree that is finished all through folds under one **Finished · N** row (N counts its members and the closed ones the list answer left out), folded by default. The open or folded choice is kept per browser in localStorage (`CREW_FINISHED_OPEN_KEY`, `mc-crew-workers-finished-open`). That fold hides its rows, the one on screen included; the Back row stays the way to the root | `pages/chat/command-center/ConductorModeCrewPanel.tsx`, `pages/chat/command-center/CrewWorkerList.tsx` |
| In the List view a member with a crew of its own has a chevron (`aria-expanded`). Top-level members start open, deeper ones folded, and the leads above the member on screen start open; a toggle is kept per browser in localStorage under its own key (`CREW_BOARD_EXPANDED_KEY`, `mc-crew-board-expanded`, a `{key: open}` object), never shared with the sidebar's. Every member with a crew shows its child count; folded, it also shows how many below it wait on an approval and how many run, with the sidebar's glyphs, and how many sit in the Turn interrupted group. While a search is set every match's lead is open and there are no chevrons; clearing it brings the stored choices back. Past six levels the rows stop stepping right and carry the level as `·N` (`CREW_MAX_INDENT_DEPTH`). With no crew under anyone the rows keep their plain layout, no chevron column | `pages/chat/command-center/ConductorModeCrewPanel.tsx` |
| In the Status view a milestone closed without being accepted (`rejected` or `abandoned`, the "Not done" rows) has a **Hide** button (an eye-off icon and the word Hide; its accessible name is `components.crewMode.conductor_mode_ms_hide_hint`, which names the milestone). It only hides the row in this browser: the ids are kept in localStorage under `CONDUCTOR_MILESTONES_REMOVED_KEY` (`mc-conductor-milestones-removed`, a `{root: [item_id]}` object, pruned to the items still on the board), and the work ledger is not written, since a closed item takes no write. Only the row leaves the list: the Milestones count, the Recap and the Overview (the run line and "Done when") still count every item on the board, so hiding a row never makes the run read better than it went, and with every milestone hidden the Recap still says "0 of N done". A line under the list says **Hidden: N** and "Show again" brings them all back. An open or accepted item is never hidden, whatever the stored value says. Each write starts from what is stored then, so a row another tab hid is kept; when the write does not land (no usable browser storage) the change builds on what the panel already holds, so hiding a second row keeps the first hidden. When every milestone is hidden the list shows that line and not "No milestones yet.". Pressing Hide moves focus to "Show again" (never to another row's Hide), pressing "Show again" moves it to the Milestones heading, and the line is a `role="status"`. The Crew page still lists every item | `pages/chat/command-center/ConductorModeCrewPanel.tsx` |
| The List view shows a search box (`CrewWorkerSearch`) from `CREW_WORKER_SEARCH_MIN` (6) crew members up, or while a query is set. It matches a member's title and task line, case-insensitive after NFKC normalization, so accents still count (`searchCrewWorkers`), finished members included. The query is kept per root for the browser tab in sessionStorage (`mc-crew-workers-search:<root>`), so opening a match keeps the search. No match shows one status line (`crew-search-empty`). Esc clears a typed query; on an empty box Esc is left to the panel. While a query is set, finished matches show unfolded, the Finished count counts matches only (a search reads the members the list holds, never the ones its answer left out), and a toggle does not change the stored fold; clearing the query returns the Finished row to the stored choice. The Status view has no search | `pages/chat/command-center/CrewWorkerList.tsx`, `pages/chat/command-center/ConductorModeCrewPanel.tsx`, `lib/crewWorkers.ts` |
| The List view's sort switch (`CrewWorkerSortSwitch`) sits in the search box's row and shows only while the search box does. It offers **Unfinished first** (stored value `default`: the list's own order, unfinished members above the Finished fold), **Newest** and **Oldest**. The choice is kept per browser in localStorage (`CREW_WORKER_SORT_KEY`, `mc-crew-workers-sort`), one for every crew; a missing or unknown value reads as `default`. Newest and Oldest order each set of siblings by the list answer's `created_at` (epoch milliseconds from the session tree, 0 when unknown); a member with no creation time follows the ones that have one, so a worker that has just started can sit below its dated siblings until the next list read. Under Newest or Oldest a row shows **Started** with its creation time in place of its last activity (`commandCenter.worker_started_at`), and its last activity when it has no creation time. On a list too short for the search box the list keeps its own order whatever is stored, so a hidden switch never leaves a sort the person cannot undo | `pages/chat/command-center/CrewWorkerList.tsx` (`useCrewWorkerSort`, `CrewWorkerSortSwitch`), `pages/chat/command-center/ConductorModeCrewPanel.tsx` (`crewTree`, `MemberRow`), `dashboard/handlers/crew_workers.py` (`_created_at`) |
| `withoutConductors(choices)` is the one filter a normal chat's agent picker and the Split View pane picker read their rows through: every conductor template left out, since the composer's conductor mode switch is the way onto one, and with it the roster's copy of one: a member row that runs the conductor template of its own name and is not what the person's create path writes (`source` `kirocrew` with memory of its own), as the agents sync and the default-agent pick leave behind. Bots the person created are kept whatever their name. The part before wired both pickers through it with the rule inert; the part that added the switch turned it on in this one function. The agent chords (`agentCycleTarget`) skip every conductor, and its roster copy, whatever this filter does, so a chord never turns conductor mode on by accident. `useAgents` keys both picker memos on the catalog's conductor mode fields (`crewCatalogKey`), so a catalog read that changes only `agent.crew_mode_agent` re-filters the picker even when the roster is unchanged. The chords do nothing on a chat already on a conductor: a chord never takes a chat out of conductor mode, and where such a chat keeps its picker the picker button is reachable by keyboard. | `website/src/lib/crewMode.ts`, `website/src/hooks/useAgents.ts` |
| While the default agent is itself a conductor (as when `agent.crew_mode_agent` names it; `conductorDefaultPicker`), a new conductor mode root keeps its agent picker after the conductor mode bolt, in the composer and as a Split View pane's agent label, until its first message (a transcript still loading, or one with older rows on the server, counts as one) and while no turn runs: it lists the agent templates only (the server refuses a Bot there with `409 crew_mode_locked`), picks in the `template` namespace, and once the switch lands drops the chat's Crew and Dashboard tabs. Only the main composer's pick also closes a side panel conductor mode opened, as the off chip does; a Split View pane's pick leaves the shared side panel as it is. An Incognito or Temporary chat on that agent keeps its usual picker | `website/src/lib/crewMode.ts`, `website/src/pages/chat/page/crewModeSwitch.ts`, `website/src/pages/ChatPage.tsx`, `website/src/components/ChatPane.tsx`, `website/src/components/useChatPanePickers.ts` |
| A crew member's pending tool approval is decided only on its conductor's approval card (`crewApprovalDecidableHere`); every other surface in `CREW_APPROVAL_SURFACES` (the crew member's own composer in the main pane or a Split View pane, the conductor side panel's Approvals, All Dashboards' Needs you) shows it as information with a way to that card; when the conductor is closed, that way reopens it from its saved transcript first, since its key is no live slot. A crew member's approval always alerts the person (`docs/decisions/2026-10-29-crew-member-approvals-notify.md`): while its conductor is open the chime, unread mark, bell note, banner and OS toast point at the conductor, under the crew member's name, and the note offers no Approve or Reject (`crewWorkerRoot`); the conductor's row shows the wait even while it runs, unless the conductor itself owes the person a decision (`crewWaitingApprovals`). With the conductor closed there is no card to show it, so it alerts like any chat's. A crew member that waits on several requests has a card for each (`pending_approval_info.more`), and a new one never takes the place of the one on screen. The card's task line is the ledger item's title (`task` in the crew-workers answer), left out when the heading already says it, never the item's report, which can be about another step; a command that is also the tool's title is printed once, in the input. **A deny-rule override is answered on that card too**, a crew member's own or its sub-agent's, and on a Bot thread's stack for its sessions: the slot row carries the override card's fields (`deny_override_*`, `slot_projection._card_marks`, the same from a chat's permission row and a coordinator record), and the card draws the chat card's allow control and warning from them (`DenyOverrideDropdown`, `DenyOverrideWarning`) in place of Approve, always in its full form, since the compact one folds the input away. `POST .../crew-workers/{worker}/approve` takes `deny_override_once` and `deny_override_session`, pinned to the request the card showed (`request_mid`, or `request_instance` for a coordinator record), from the machine owner alone (`session_approvals.owners_press`): never a Shared Crew teammate, an app, an internal caller or a relayed pane. A plain Approve never answers an override, and no override decision answers another card. An Approve whose button names what it covers for the session (`session_allow`) sends `scope: "session"`; without it the yes covers the one call. **A cloud command that cannot be undone** (`soft_confirm` on the slot row, in Normal and Trust) carries the chat card's warning (`SoftConfirmWarning`, with `soft_confirm_why`) in the full and the compact form, and its allow is never the filled button. A session that is no crew member keeps its usual controls everywhere | `lib/crewMode.ts`, `components/crew/CrewApprovalCards.tsx`, `dashboard/handlers/crew_workers.py` (`api_crew_worker_approve`), `pages/chat/page/ComposerDockView.tsx`, `components/ChatPane.tsx`, `pages/chat/command-center/model.ts`, `pages/chat/command-center/AttentionCard.tsx`, `hooks/websocket/approvals.ts`, `hooks/websocket/chatStream.ts`, `components/notifications/NotificationFeed.tsx`, `pages/chat-sidebar/SessionRow.tsx` |
| The chat page keeps TWO lists (`pages/chat/page/pageEnvironment.ts`): `chatPageSlots`, every chat-surface row with crew members included, which the page's active-slot rules read so a crew member opened from its root's Crew panel stays the active chat in the main pane; and `personChatPageSlots`, the same list through `crewModeView`, which the collapsed-sidebar flyout lists and the unread count counts (`surfaceUnreadKeys`). The global counts skip crew members the same way: the Sessions badge and the tab title (`selectUnreadByMode`) and the count relayed to the Instances hub (`relayedUnreadKeys`) leave out every crew member whose root is open (`crewMemberKeys`, the same rule as `crewModeView`), while its unread entry stays for its root's Crew panel. The sidebar component applies `crewModeView` at its own `slots` door, so no lane, the Broadcast dialog, the bulk model switch or any other reader of that collection sees a crew member; the Sessions page, Recents, the Command Bar and Send-to-session read `selectPersonSlots`, and Split View's picker reads `dashboard.slots` (the list the socket keeps, never a poll of its own) through `crewModeView`. A crew member opened from its root's Crew panel is the active chat without a sidebar row; on a screen narrower than `CREW_WORKER_ROOMY_PX` the sessions list steps aside while it is open | `website/src/pages/ChatSidebar.tsx`, `website/src/pages/SessionsPage.tsx`, `commandPalette/providers/recentsProvider.ts`, `components/commandBar/CommandBarOverlay.tsx`, `components/SessionGridView.tsx`, `pages/chat/page/sessionsDrawer.ts`, `store/dashboardSlice.ts`, `store/dashboard/unread.ts` |
| Recents' **Older** rows read the full History inventory as before (closed channel conversations and subagent transcripts belong there, and `/api/sessions` carries no crew signal yet, so a closed crew member is still an Older row until the history rows carry one); a LIVE crew member never comes back as an Older row, because the dedupe set is every live row | `recentsProvider.ts` |
| The sidebar filter menu offers a **Conductor mode** row (roots only) once a root is in the list; a stored filter keeps its row while on | `pages/chat-sidebar/filters.tsx`, `SearchDock.tsx` |
| The catalog (`crew_mode_agent`, `conductor_agents`) is kept in `setCrewModeCatalog`: `crewModeAgent()` is the agent the composer switch turns a chat onto, `gatewayRunsCrewMode()` whether this gateway sent the fields at all. A catalog that carries neither field names no conductor, so a gateway without conductor mode keeps every list, picker row and chord it had, and offers no switch | `lib/crewMode.ts` |

A `<mcwidget>` whose body is markdown rather than HTML (a conductor's task board,
say) renders as markdown under its title (`website/src/components/MarkdownWidget.tsx`)
and keeps the artifact identity every widget has: the title links to the artifact
page and the star pins it, through the same `useWidgetArtifact` hook the HTML frame
uses (`website/src/components/WidgetArtifact.tsx`; see [artifacts](artifacts.md)).
