# Persistent Agent Channels Module

## Overview

`src/kiro_crew/channel.py`, `src/kiro_crew/dashboard/handlers_channel.py`, and `website/src/pages/ChannelPage.tsx` implement persistent multi-agent workspaces where an orchestrator coordinates specialist agents through channel messages, threads, and @mentions.

The UI is a core page at `/channels` on macOS, Linux, and Windows, behind the opt-in setting `dashboard.channels_enabled` (default off). It was the hidden, manifest-only built-in app `channels` (`defaultEnabled: false`), whose enabled state was the only thing it kept; that app folded into core ([app-kit-platform](app-kit-platform.md#folding-a-built-in-into-core)), and the boot cleanup carries an on record into the setting before it retires the record. Turn it on with `kirocrew app enable channels` (which writes the setting) or `kirocrew config set dashboard.channels_enabled true`. The setting decides only whether the page has a sidebar row and a Search Everywhere result: the dashboard server always initializes the core `ChannelManager` and registers `/api/channels`, and the `/channels` route always opens the page. Its Settings row (Display > Sidebar, `ChannelsSetting.tsx`) is drawn, and offered by a settings search, only while the setting is on.

## Problem

A shared workspace needs durable coordination, explicit delivery rules, and a human-controlled tool boundary so concurrent agents do not act on ambiguous messages or silently gain authority.

## Solution

Persistent agent channels provide:

- An orchestrator that receives unmentioned top-level human messages.
- Specialist agents that receive explicit @mentions, except where thread routing selects the parent sender.
- Per-agent listen modes, channel-scoped message history, and persisted channel configuration.
- A channel approval surface for provider permission requests that are not already subject to global YOLO or a channel trust grant.

## Architecture

### Data Model

```text
ChannelManager
  └── Channel
        ├── topic and orchestrator_id
        ├── members: dict[str, ChannelAgent]
        ├── messages and message-id index
        ├── exchange_counts for directed agent-to-agent delivery
        └── trusted: channel-wide auto-approval grant

ChannelAgent
  ├── session_key
  ├── state: pending, working, listening, done, or failed
  ├── approval_policy: all, writes, or trusted
  ├── listen_mode: all, mention, or silent
  └── inbox: asyncio.Queue[ChannelMessage]
```

`Channel.add_agent` makes the first member an orchestrator when the request supplies none and forces an orchestrator to listen to all messages; this guarantees that an unmentioned human request has a coordinator. `test/test_channel.py::TestChannelRouting::test_human_no_mention_reaches_orchestrator_only` pins the routing invariant.

`ChannelManager.create` and `Channel.add_agent` enforce configured channel and member capacities, and `test/test_channel.py::TestChannelManager::test_create_capacity` plus `TestChannel::test_add_agent_capacity` pin those boundaries. `agent.max_channels` defaults to 1 and is clamped to 1–5; `agent.max_channel_agents` defaults to 3 and is clamped to 1–10. Both update live and gate only new channels or members, so lowering a cap does not evict existing work. `api_channel_create` and `api_channel_add_agent` return HTTP 409 Conflict with a remediation message and the codes `channel_limit_reached` and `channel_agent_limit_reached`, because each cap clears only when the user closes a channel or dismisses an agent; `test/test_channel_capacity_status.py` pins both.

`Channel.post` retains the newest 200 messages and removes matching index entries when it evicts one, so a stale thread identifier cannot resolve to discarded state. `GET /api/channels/{id}` returns the newest 50 messages while the full bounded buffer remains persisted.

### Agent Lifecycle

`run_channel_agent` publishes `pending` before it acquires a session, transitions to `listening` after `SessionManager.get_or_create`, uses `working` only while handling an inbox message, and reports `failed` on an execution error. `Channel.subscribe` uses bounded queue waits so a terminal agent cannot leave a task blocked forever; `test/test_channel_subscribe_timeout.py::test_subscribe_exits_when_agent_becomes_done` pins that shutdown behavior.

Every session acquisition (`run_channel_agent`, `_reacquire_cleared_session`, `_reset_busy_session`) passes the member's agent name through `_session_agent_kwargs`, which reuses the CLI's `cli_chat._resolve_cli_agent` off the event loop. A `config.agents` key (a crewmate, such as the roster's `default`) starts its bound kiro agent, or the built-in one when it has none, under its own crew identity (`crew_agent`); any other name passes through as a kiro agent with no crew identity. The member's model pin is not applied here. `test/test_channel_crewmate_agent.py` pins this.

A seat that runs a Bot with its own named memory store is bound to that Bot's execution before its first acquisition (`channel_seat_memory.start_seat_memory`, which calls `resolve_member_execution` and `bind_session_execution` on the seat key), so its memory and lesson tools read and write the Bot's own store, and the session manager reads that member execution and launches the seat in member context. A Bot whose identity or store cannot be resolved fails before it starts or binds, because resolving its agent (`_session_agent_kwargs`) refuses that store, and the seat is marked `failed`. A Bot whose agent resolves but whose binding cannot be written joins unbound, with no memory of its own, and the room is told so; its key is then refused by every memory route like a template seat's, so it reads and writes no store. Before each turn the loop binds the seat again to the store config names for its Bot now (`refresh_seat_memory`, which writes only when the record names another store), so a Bot moved to another store of its own takes it into the room from its next turn. The memory, lesson and recall routes, and only they, treat a `channel:` key as an established session, and only while its seat is still in its room, its session is live, and its record names the binding its Bot resolves to now: they pass `memory_route=True` to `_recognize_session`, which then asks `seat_is_established`. Every other route that uses that gate (the session ledger, the work ledger, resource subscriptions, agent panel publish, the apps session check) answers a seat's key `unknown_session`, as for any unknown key. A template seat, a crewmate on the Global store, a seat removed from its room or whose room closed, and a seat whose Bot was renamed, deleted, moved to Global or whose store is no longer declared all get `unknown_session` from every lesson and recall route, `learn_list` included, so a room never reads or writes the Global store or a store that is not its Bot's now. `test/test_room_seat_bot_memory.py` pins each of those events, and `test/integration/test_room_seat_memory.py` drives a Bot seat's member-context launch through a real boot.

A member holds its session's lease from spawn until it dies and does not acquire again before each message, so an identity sweep only flags its session. Before each inbox message the loop therefore runs the Kiro account check (`SessionManager.run_identity_check`), and when the check flagged the session (`is_retiring`) it replaces it through `_reset_busy_session`, so the message runs on the current account and the member starts a new conversation. After that check, `SessionManager.recycle_if_sandbox_tightened` ends the session when `agent.sandbox` is now stricter than the tier the session started under, and the loop takes a fresh lease through `_reacquire_cleared_session`. If a replacement lease is unobtainable, the loop posts one system message, sets `failed`, and stops consuming its inbox, as for an unrecoverable wedge.

A new orchestrator posts a ready system message, while a new specialist posts its task and @mentions the orchestrator. A terminal agent can be restarted only through `api_channel_wake_agent`; it returns an error for an active or missing agent.

### Prompt-Busy Recovery

`_stream_task` returns whether the provider reported a prompt-busy wedge (`llm_helpers.is_prompt_busy`: an `AcpPromptBusy`, or an `AcpError` carrying `already in progress` for producers that format the marker away) and posts no error card for it, because only `run_channel_agent` owns the `SessionManager`. The predicate is shared with `llm_helpers.stream_and_collect`, which reaches the same recovery contract from the unattended surfaces, so the two cannot disagree about what a wedge is — and `channel.py` does not have to cross the agent-SDK import boundary to ask. On that signal the loop calls `_recover_busy_agent`, which replaces the session through `_reset_busy_session` — a `SessionManager.reset` bound to the observed entry via `expect_session`, so a concurrent `api_channel_clear_context` reset is never mistaken for a session this loop may discard — replays the same message once on the cold session, and rebinds the now-dead client. Every other stream error keeps its existing card, since a reset cannot fix it.

If the wedge survives the replacement, or the replacement lease is unobtainable, the agent is not usable again: the loop posts one unrecoverable-session system message, sets `failed`, and stops consuming its inbox rather than resetting once per later message. `_recover_busy_agent` also tears the abandoned replacement back down, because `channel:`-keyed sessions are exempt from both session reapers (`session_cleanup._rss_threshold_check` and `_expire_idle` skip that prefix) and `api_channel_wake_agent` would otherwise re-acquire the same wedged session out of the registry. `test/test_channel_prompt_busy.py` pins the detection arms, the single replay, the one-shot report, and the teardown.

### Unfinished Turns

`_stream_task` asks `llm_helpers.unfinished_turn_error` at the turn's terminal event. A turn the backend never finished (stop reason `timeout` or `stale_recover`) is not the agent's reply: it takes the error branch and posts the error card as a system message, not the partial text and not silence. A finished turn and a user-requested stop (`cancelled`) post their text. `test/test_channel_prompt_busy.py` pins both. A prompt that ends because a call's own silence timer ran out is not the turn's end either: `_stream_task` streams the client through `continue_timed_out_calls`, which tells the same session the call timed out and goes on with the model's answer, at most `STOP_RECOVERY_MAX_RETRIES` times a turn, so the reply posted is that answer (see [acp-client](acp-client.md), "Per-call silence timer"; `test/test_timed_out_continuation.py` pins it).

### Message Routing

1. `Channel.post` delivers an unmentioned top-level human message to the orchestrator.
2. A human or agent message with a valid @mention is delivered only to the named active member; a specialist does not act without an @mention merely because it exists in the channel.
3. A thread reply without an @mention goes to the parent sender; a human reply to a system or otherwise unowned parent falls back to the orchestrator.
4. `ListenMode.SILENT` prevents inbox delivery, including @mentions, and terminal agents do not receive work; a mention of a terminal target produces a system bounce.
5. Agent-to-agent delivery has a directed exchange budget that a human message resets, preventing an autonomous pair from consuming the channel indefinitely. `test/test_channel.py::TestChannelRouting::test_human_message_resets_exchange_counts` and `test_configurable_max_exchanges` pin that rule.
6. `Channel.post(..., notify_members=False)` records, broadcasts and saves a message without queueing it for any member. It carries display-only notices for the human reader, which must not wake the agent whose thread they land in.

`run_channel_agent` keeps coordination in a thread. The orchestrator posts at the top level only for a top-level human request or when reporting back after threaded agent work, which preserves a readable human-facing summary without suppressing specialist work.

## Approval Boundary

`ApprovalPolicy` accepts `all`, `writes`, and `trusted`, and `run_channel_agent` stores the selected value through `SessionManager.get_or_create`. In this module, all three values have the same initial approval handling: `_stream_task` does not classify read versus write calls or translate `trusted` into an auto-approval grant. An `EVENT_PERMISSION_REQUEST` stays interactive unless global YOLO, persisted channel trust, or a separately granted agent-scoped command literal authorizes it. The policy field names themselves do not provide a stronger per-agent guarantee.

For each permission request that reaches `_stream_task`, the channel waits for a human decision unless global YOLO is active, `Channel.trusted` is already set, or an agent-scoped command grant matches. None of those three answers a call that a moved Bot's held limit (`mate_held_rules.held_for`) or a call only a person may approve (`person_ask.held_phrases`: an organisation's `ask` on a KAS call, or a call of the AWS access tool) covers: that call reaches the card, and a trust or YOLO sweep of pending approvals leaves such a call for a person. The approval endpoint accepts `approved`, `rejected`, `trust`, `trust_command`, and `trust_base`; a missing, invalid, denied, or timed-out decision rejects the provider request. `asyncio.wait_for` supplies the timeout. Every approval path (YOLO, channel trust, a command grant, a human approval) writes an `OUTCOME_PENDING_APPROVAL` row through `sel().log_tool_invocation()` before calling `approve_tool`, because `approve_tool` can raise. The definitive row follows: the tier's own outcome, or `rejected_transport_floor` when the transport floor refuses the approval (carrying the human decision as metadata on the human path). A human rejection is audited once, before `reject_tool`.

A `trust` decision sets and persists `Channel.trusted`, so subsequent permission requests in that channel auto-approve. `trust_command` and `trust_base` are runtime-only, agent-scoped shell grants. The server derives their authority from the pending provider-classified shell event's canonical `tool_input`; the request pattern is only a consent proof and a stale or divergent card fails closed. Exact grants use case-sensitive literal equality, and base grants are available only for one simple, unambiguous invocation. A first token containing a backslash (a Windows path such as `.\deploy.bat`) gets no base offer, no base grant and no base match (`_offerable_base_binary`, used by the card, the `trust_base` endpoint and `_match_trusted_channel_command`): POSIX tokenizing would derive `.deploy.bat`, a name the user never typed, and `n\pm` would derive `npm`, so an existing `npm` grant would cover a different Windows file. Only the exact-command tier covers such a command. Non-shell, redacted, compound, quoted-executable, environment-prefixed, and unparseable commands remain allow-once/reject only where a safe base cannot be derived. A matching grant auto-approves only when `name_grant.refusal_for_command_off_loop` vouches for the command's program names; a refusal is audited as `auto_approve_declined` and the request takes the interactive card, whose prose ends with the refusal's constant `log_text` (never its `detail`, which is built from the unredacted command) so the reader learns why a trusted command asks again.

Global YOLO, channel-wide trust, agent-scoped command trust and the human card all run after two gates. First the containment denylist: `_blocked_tool_named` rejects the tools in `CHANNEL_AGENT_BLOCKED_TOOLS` before every auto-approval branch. Then the identity-bearing permission gate: `permission_floor.refusal_for(event, session_key=..., agent=..., security_only=False)` runs with this agent's session and name, so its governance profile applies; any deny is audited as `rejected_hook_deny` and the request is rejected. When that gate allows the call, the agent spec's own PreToolUse hooks get the next word on a backend whose harness never receives them (KAS, goose, opencode, strands): `channel_spec_hooks.turn_spec` reads the hooks of the agent the session runs (the one it was started with, which for a Crew Bot member is its template, not the Bot's name; a session started under a Crew Bot's own name, when the turn's spec read finds no spec of that name, reads the Bot's template) once per turn, before the stream, and `channel_spec_hooks.pre_tool_refusal` runs them through `hooks.permission_pre_tool_block` with an empty store, so the Hooks page's hooks do not run on an agent channel. On KAS the user's `~/.kiro/hooks/*.json` files, which KAS folds into the spec's hooks, gate there too. A spec hook's exit 2, or a policy refusal to run it, refuses the request, and so does a spec that could not be read; the refusal is audited as `rejected_spec_hook`, steered to the model as a policy deny and rejected. The spec's other events (`agentSpawn`, `userPromptSubmit`, `postToolUse`, `stop`) do not fire on an agent channel. `test/test_channel_blocked_tools.py::test_blocked_tool_rejected_even_on_trusted_channel` pins the denylist ordering, and `test/test_channel_agent_spec_hooks.py` the spec-hook step.

The approval card exposes sanitized, truncated tool input and only renders action buttons while the dashboard is in normal approval mode. The approval message carries the server's tier verdict as flat string facts in `ChannelMessage.meta` beside its prose (`tool_title`, `tool_input`, `command_grantable`, `base_derivable`, `base_command`, `name_grants_refused`; values are the already-redacted display strings, each bounded by `_APPROVAL_FIELD_MAX_CHARS` -- the same bound as the prose input and title, so the count-capped message ring holds bounded entries -- with `"1"` true and `""` false; a request whose title would not fit that bound is refused rather than cut or retained whole: no card is posted, the agent's request is rejected, and a bounded system notice says why with the bounded excerpt the card would have shown, because a cut title beside a live Approve button is an approval of a suffix nobody read); `to_dict` serializes it, `Channel.deserialize` reads it and defaults `None` for messages persisted without it. The card reads those facts (`approvalCardProps`): it offers the exact-command tier when `command_grantable` is set, the base tier only when `base_derivable` is set (labelled with the server's own `base_command`), and only channel-wide trust otherwise, so it never offers a tier the endpoint answers with `pattern_underivable`. `name_grants_refused` is set on a grantable card while `name_grant.environment_refusal` refuses every name grant on this host, or when that check itself fails: the per-command tiers are still offered and recorded, but none can auto-approve a later run, so their confirmation says the run was approved and the agent will still ask each time instead of promising auto-approval. A message without `meta` falls back to parsing the prose. Channel tier labels and post-decision confirmations name the grant's scope (agent-scoped until restart; channel-wide and persisted for blanket trust). Failed decision requests restore the controls and focus rather than displaying an optimistic success.

A channel agent is prompted to coordinate through channel posts and not to call `spawn_run` or `send_message`. Enforcement backs the prompt: `CHANNEL_AGENT_BLOCKED_TOOLS` holds direct messaging/notifications, `read_slack_history` (also refused at MCP dispatch), all session-control tools, the sidebar pin, board-column and folder writes (`chat_session_pin`, `chat_session_pin_move`, `chat_tag_column_create`, `chat_tag_column_move`, `chat_folder_update`), the remote-crew roster `crew_list`, the work-ledger tools, and `CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS` (`spawn_run`, `spawn_sub_agents`, `spawn_continue`, `spawn_steer`, `workflow_run`, `workflow_author`, `workflow_rerun_subtree`, `task_run`, `register_hook`, `pod_up`, `pod_restart`). Every name on the list is refused at the permission-request matcher; the dispatch tools are also refused at MCP dispatch (`mcp_core._deny_channel_agent_dispatch`), so an approved prompt still ends in a refusal. One operation is denied by operation rather than by name, and not by the core: `ops_mission_control_api` is an app-declared tool, and the route that serves it refuses `POST /rotation/arm` to a caller whose forwarded session key is a channel agent's (`app-kit-platform.md`, section 30.1), so the tool's read surface stays reachable.

## Presets and Configuration

`api_channel_presets` reads `channel_presets` from `config.json` and falls back to built-in presets when the file is absent or malformed. `_load_presets` caches against the configuration file's stat signature, so an edited preset is observed without a gateway restart.

`api_channel_create` validates supplied agent fields and injects an orchestrator when none is marked. `ChannelPage.tsx` sends the agents for the selected preset ID rather than resolving roles from display text; its local preset list is only a fallback when the endpoint fails.

## Persistence and Recovery

`Channel.serialize` writes member metadata, message history, exchange counts, the channel-wide trust grant, and routing metadata. `ChannelManager._save_channel` uses `atomic_write`, which protects a channel file from concurrent partial replacement; `ChannelManager._load_all` restores valid channel records at startup.

`Channel.deserialize` restores role, agent name, task, session key, orchestrator flag, and listen mode, but resets every member to terminal `done` and resets its `approval_policy` to the default `writes`. Dashboard startup then marks each restored member `pending` and launches `run_channel_agent` with a fresh session. Runtime-only exact/base command grants are not serialized; channel-wide `Channel.trusted` deliberately is. `test/test_channel.py::TestChannelPersistence::test_serialize_deserialize` pins only the terminal-state and orchestrator parts of this contract.

Closing a channel cancels live agent tasks, broadcasts the close, and removes its persisted record through `ChannelManager.close`.

## Context Management

`api_channel_clear_context` discards either one agent conversation or every channel-agent conversation, through `SessionManager.discard_conversation` rather than `reset`, so the persisted resume SID goes with the context instead of reloading it on the next turn. An agent-scope clear preserves shared messages and exchange counts. An all-scope clear also wipes both, persists the channel, and broadcasts `channel_context_cleared` so other browser clients discard stale messages, but only when every member was idle: a partial clear keeps the shared log, because a member refused mid-turn holds the LLM context that references it, and skips the broadcast, whose listener replaces its retained transcript with an empty list.

A member with a declared lifecycle turn in flight is refused rather than destroyed, and so is a member whose session startup is still in flight (state `pending`): its cold-start allocation has already read the persisted resume SID and re-registers it after the provider starts, so a clear in that window finds nothing registered, drops the SID, answers 200, and then has it written back by the allocation it raced. Both refusals answer 409 carrying `code` `turn_in_flight`, and name the refused members in `error`, which the dashboard renders verbatim; only a fully clean clear answers 200. Before it confirms any member as cleared or wipes the shared log, the handler awaits `SessionManager.aflush()`, so the dropped resume SIDs are on disk and a restart cannot resume them; if that save fails it answers 503 `clear_not_durable` and keeps the shared log. The total refusal is answered before the wipe and the partial path skips the wipe, so no response reports shared state as kept after destroying it.

The handler holds the channel's `_log_lock` across the whole clear, the same lock `Channel.post` holds across its append, delivery and `_save()`, so a post concurrent with an all-scope clear is safe from it: the post either precedes the clear or refuses the member it targets. Close, add, dismiss and wake take the same lock, so none of them lands mid-clear; a wake in particular would start an allocation that reads the resume SID the clear is about to drop. The whole clear shares one `_CLEAR_DISCARD_TIMEOUT_SECS` deadline, and the teardown that outruns it gets `_CANCEL_GRACE_SECS` on top. A member reached after the deadline is refused without starting a teardown, so the discard waits under the lock total at most the deadline plus one grace. The grace wait returns at its deadline even if the teardown it watched is still running. That bound covers the teardowns only: the store I/O under the lock (the resume-SID probes, the SID flush and the wipe's synchronous `_save()`) is outside it. Member replies post through the same lock, so they too can wait up to that bound behind a clear. That stall is a deliberate choice: releasing the lock between members would let a post reach a member mid-clear, which is the wipe-under-a-live-turn the refusal exists to stop. An in-flight approval future keeps its member `working`, so a clear REFUSES that member; the future is not cancelled by the handler either way and resolves through the agent task.

A message carries `thread_id` and `reply_to` as a PAIR: both set, or neither. `reply_to` is knowable only from the parent, so a reply whose parent is absent from the index — evicted by the `_MAX_MESSAGES` rolloff, or wiped by an all-scope clear that ran first — posts TOP-LEVEL with both fields cleared. Retaining the id there would store a pointer no reader can resolve beside an empty `reply_to`, and dropping the message would lose content its sender was told had been accepted. A parent can also roll off *after* its reply was accepted, so every eviction clears the pair on all retained replies to the evicted message, not just on the one being appended. An append whose own rolloff evicts its parent therefore re-reads the pair before delivery, because routing a message on the pointer it no longer carries would deliver it somewhere its persisted form does not place it; a reply orphaned that way is still delivered to the sender it was answering, since the persisted message going top-level does not mean nobody was waiting for it.

No lock guards any of this. What makes the pair decidable against the index the append writes to is that resolution, append and rolloff contain no `await`, so they are one synchronous window on the event loop: member inboxes are unbounded `asyncio.Queue`s (`maxsize=0`) so `put` never suspends, and `_broadcast`/`_save` are synchronous. **Introducing an `await` anywhere between resolution and the rolloff — an async save or broadcast, or a bounded inbox — reopens the half-set-pair race this section exists to close, and would need a lock or an equivalent guard to replace the window.** Because eviction clears the pair on retained messages IN PLACE, and the object stored in the log is the object a consumer would otherwise hold, delivery hands each inbox a snapshot: a turn already queued must route on the pair it was delivered with, not on fields a later append rewrote underneath it. Pinned by `test_channel_orphan_thread.py`, whose fourth case asserts the pair is never half-set.

## Security

- `_stream_task` redacts credentials, inside URLs too, from streamed agent output, tool status, and approval content before channel publication.
- A reply that carries a redaction placeholder is followed by the shared `messaging.renderer.redaction_notice`, counted with `count_redaction_tags` over the posted reply, so a reader learns a pasted command or link will not work as-is. The notice is a `system` message in the reply's thread, posted with `notify_members=False`, and is best-effort: a failed post is logged and the reply stands. `test/test_channel_redaction_notice.py` pins it.
- `CHANNEL_AGENT_BLOCKED_TOOLS` and `_blocked_tool_named` contain direct-to-user messaging, the Slack history read, session-control, and work-ledger operations so a channel agent cannot move channel content into a private dashboard session or another channel's messages into its own thread, take control of one, or write into another dispatch's decision record.
- The same list carries `CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS`, the verbs that start work outside the channel agent's own turn (a descendant agent, a workflow, the task runner, a webhook-driven session, a preview pod). A descendant does not carry the `channel:` identity, so it would hold the full default toolset; the verbs are therefore refused at the channel agent's own hop, at the permission-request matcher and again at MCP dispatch (`mcp_core._deny_channel_agent_dispatch`), so an approval cannot buy them. The one passthrough tool with a dispatch operation, `ops_mission_control_api`, holds `POST /rotation/arm` at the app route that serves it, so its read surface stays reachable. The observe-and-tear-down verbs (`spawn_list`, `spawn_status`, `spawn_release`, `workflow_status`, `workflow_result`, `workflow_list`, `workflow_cancel`, `workflow_library_list`, `pod_ls`, `pod_status`, `pod_down`) are left off on purpose: they read or end a context that already exists and start no turn.
- `api_channel_approve_agent` validates the decision allowlist. Per-command trust requires a pattern matching the server-bound pending command, records grants as opaque literals, audits both grants and refusals, and resolves the current request as a one-time approval. `_stream_task` repeats the result allowlist check before acting on the approval future.
- `_json_object` reads through `handlers/_shared.read_bounded_json`: a body not declared JSON is refused 415 `unsupported_media_type` before it is read, and invalid JSON or a non-object body is refused 400 before channel handlers read fields. It is uncapped below `client_max_size`, because a channel message carries user prose.
- Channel approval and trust decisions are logged through `sel().log_tool_invocation`; context-clear requests are logged through `sel().log_api_access`.

## Frontend

`ChannelPage.tsx` loads channel summaries and full active-channel detail, then applies `kirocrew-channel` WebSocket events. It deduplicates a create response and its matching `channel_created` event by ID, so one newly created channel is not listed twice.

The page renders pending, working, listening, done, failed, and tool-running states; supports thread replies and @mention completion; exposes per-agent listen-mode updates, dismiss, context reset, and channel close; and displays approval cards for channel approval messages. URL path parameters pass through `encodeURIComponent` in the channel endpoints, `website/src/api/client/agentChannels.ts`, which `website/src/api/client.ts` exposes on the `api` object.

## API Endpoints

Every route asks the owner gate first (`require_owner_for_dashboard_caller`): the owner and an admitted Shared Crew teammate pass, any other dashboard session gets 403 `owner_only`, and an app token keeps its own controls. While the dashboard is still booting (its listener binds before the channel manager exists) a route answers 503 with `Retry-After: 2`, and the Channels page retries its list read.

| Method | Path | Description |
|---|---|---|
| GET | `/api/channels/presets` | Return configured or built-in channel presets. |
| GET | `/api/channels` | List channel summaries. |
| POST | `/api/channels` | Create a channel and its requested agents. |
| GET | `/api/channels/{id}` | Return channel detail and its recent message window. |
| DELETE | `/api/channels/{id}` | Close a channel and cancel its live agents. |
| POST | `/api/channels/{id}/clear-context` | Reset one agent context or all agent contexts and shared channel state. |
| POST | `/api/channels/{id}/messages` | Post a human message, optional mentions, and an optional thread parent. |
| POST | `/api/channels/{id}/agents` | Add and start an agent. |
| PATCH | `/api/channels/{id}/agents/{aid}` | Update an agent approval policy or listen mode. |
| DELETE | `/api/channels/{id}/agents/{aid}` | Dismiss an agent. |
| POST | `/api/channels/{id}/agents/{aid}/wake` | Restart a terminal agent. |
| POST | `/api/channels/{id}/agents/{aid}/approve` | Resolve a pending provider permission request; command/base trust decisions include a consent-proof `pattern`. |

`src/kiro_crew/dashboard/routes/connections.py::register` registers these routes.

## Files

| File | Purpose |
|---|---|
| `src/kiro_crew/apps/builtins/__init__.py` | `channels` in `_MIGRATED_BUILTINS`, `_FOLDED_BUILTIN_SWITCHES` (to `dashboard.channels_enabled`) and `_FOLDED_OFF_BY_DEFAULT`; the carry is `apps/builtin_fold.py`. |
| `website/src/surfaces/surfaceData.ts` | The `channels` surface: nav id, Apps group, `configSwitch` with `configSwitchDefault: false`, `formerApp`. |
| `src/kiro_crew/channel.py` | Channel model, routing, persistence, containment, and agent execution loop. |
| `src/kiro_crew/channel_spec_hooks.py` | The member turn's gate on its agent spec's own PreToolUse hooks, which a native Slack turn, `kirocrew chat`, the unattended turns on a live session, a workflow agent step, a task run's planning, review and lesson turns, a webhook agent turn, an eval scenario turn, an app's agent turn, a read-only Side Chat or reply-thread turn and, where its governance lets script hooks run, a heartbeat task (`SessionSpecGate`) ask too. |
| `src/kiro_crew/dashboard/handlers_channel.py` | Validated channel REST handlers, agent lifecycle calls, approvals, presets, and context resets. |
| `src/kiro_crew/dashboard/routes/connections.py` | Dashboard route registration. |
| `website/src/pages/ChannelPage.tsx` | Channel workspace UI, WebSocket reconciliation, threads, presets, and agent controls. |
| `website/src/api/client/agentChannels.ts` | Encoded channel API client methods, exposed on `api` by `website/src/api/client.ts`. |
| `test/test_channel.py` | Model, routing, capacity, and persistence coverage. |
| `test/test_channels_fold.py` | The retired app record's state carried into `dashboard.channels_enabled`, and `kirocrew app enable/disable channels` writing it. |
| `test/test_channel_blocked_tools.py` | Containment ordering and blocked-tool-name coverage. |
| `test/test_channel_agent_spec_hooks.py` | The agent spec's own PreToolUse hooks on a member's permission requests. |
| `test/test_channel_trusted_patterns.py` | Exact/base shell-command trust derivation, binding, and auto-approval coverage. |
| `test/test_channel_prompt_busy.py` | Prompt-busy detection, one replay, terminal report, and replacement teardown coverage. |
| `test/test_channel_agent_api_validation.py` | Agent add/update field validation and enum coverage. |
| `test/test_channel_api_input_validation.py` / `test/test_channel_message_api_validation.py` | Create, message, approval, and context-reset request-shape coverage. |
| `test/test_channel_subscribe_timeout.py` | Terminal-agent subscription shutdown coverage. |
| `test/test_channel_crewmate_agent.py` | A crewmate member starting on its bound template and crew identity, not as a kiro-cli agent. |
| `test/test_room_seat_bot_memory.py` | A Bot seat learning and recalling in its own store; a template seat, and a Bot seat whose store cannot be bound, getting no memory and never the Global lessons; a bound seat refused by every route that is not a memory route; one test per event that changes the store a seat's Bot has. |
| `test/integration/test_room_seat_memory.py` | A Bot seat added over HTTP on a real boot launching in member context and learning in its Bot's own store. |
