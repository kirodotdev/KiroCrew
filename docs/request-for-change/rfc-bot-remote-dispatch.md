---
title: A Bot the owner switches on may use crew= from its own thread
status: draft
author: donivatamazondotcom
created: 2026-12-29
last-audited: 2026-12-31
audited-at: 5054809301
doc-pr: null
implementation-prs: []
tracking-issues: [38805]
supersedes: []
superseded-by: []
---

# RFC: A Bot the owner switches on may use `crew=` from its own thread

- Status: draft. Nothing here is built on main. Every "today" claim names a symbol on main at `5054809301`.
- Author: donivatamazondotcom
- Related: [rfc-conductor-remote-dispatch.md](rfc-conductor-remote-dispatch.md) (remote dispatch, §4 Auth and safety), [rfc-bot-workers-conduct.md](rfc-bot-workers-conduct.md) (the owner-set per-Bot switch this copies), [rfc-bot-capabilities-no-switch.md](rfc-bot-capabilities-no-switch.md) (a per-Bot switch removed because each request already needs the owner's press; §5.1 says why this one differs), issue #38805.

## 1. Summary

Remote dispatch (`work_ledger.remote_dispatch`, a default-off Feature Preview) lets the owner's conductor mode chat open and drive sessions on a connected remote crew with `crew=`. A Bot's own thread is refused today, by three separate checks.

This RFC adds one owner-set, default-off switch per Bot, `agents.<name>.remote_dispatch`. With it on (and the global switch on), that Bot's own DM thread may list crews, open a plain session on a named crew, and send to, read, stop and close the sessions it opened there, on turns the owner sent and on its own check-in and worker-report wakes (§5.4). Everything else a conductor can do with `crew=` stays the conductor's: bound creates, hub-placed creates, retire and remote item close.

The proposal keeps every caller check that does not depend on "this is a conductor chat". It replaces only the checks that would refuse every Bot by construction, and says what stands in for each.

## 2. Motivation

### Current state

`authorize_remote_dispatch` in `dashboard/handlers/remote_dispatch_routes.py` (236–; arm 3 is 289–299) admits a `crew=` call through eight arms. A Bot's own thread (a slot whose `mode` is `members.DM_SLOT_MODE`, `"member"`, `members_parts/member_space.py` 109) fails three of them:

| Arm | Check today | Bot thread |
|---|---|---|
| 3 | not `_lineage_minted`, no `_created_by`, and `mode != DM_SLOT_MODE` | refused `owner_only` by the last clause |
| 4 | `crew_mode.slot_is_crew_mode_root(slot)` | refused `conductor_mode_only` |
| 5 | `private_memory_store_for_session(key)` is empty | refused `private_memory`: the function returns a store id whenever the session's execution record carries a member id (`member_memory_auth.py` 134–142), and every create path checked on #38805 gives the Bot one; only a legacy binding with no member id passes |

The other arms (owner-minted key, the shared agent-caller resolver, a persistent session, an owner `user` claim, not a bound worker, a turn the owner sent) do not depend on the caller being a conductor.

### Problems

1. A person who runs a Bot as a long-lived assistant cannot let it hand work to their own remote machine. They must open a conductor chat and relay by hand.
2. Arm 3 mixes two different rules in one condition: "not opened on someone else's behalf" (`_created_by`, `_lineage_minted`) and "not a crew member's thread" (`DM_SLOT_MODE`). Admitting a Bot by dropping the condition would drop the first rule too.
3. Arm 4 does two jobs: it admits the caller, and it keeps the ledger-bound verbs (bound create, placement, retire, item close) with the caller that owns a ledger and a patrol. A Bot needs the first, not the second.

### Use cases

- A personal assistant Bot opens a session on the owner's cloud dev machine to run a long build or test, checks on it, and closes it when done.
- A Bot that triages tickets hands one repro to a remote crew that has the needed tools, and reads the result back.
- A Bot's daily check-in finds a failed nightly build and opens a remote session to rerun it, without waiting for the owner's next message.

## 3. Goals

1. Owner-set, per Bot, default off. The Bot cannot turn it on for itself.
2. Only the Bot's own DM thread is admitted: not its workers, not a session that carries its name, not a session opened on another caller's behalf.
3. Dispatch stays one level deep, as today.
4. A Bot's `crew=` calls need a turn the owner sent, or one of the Bot's own check-in or worker-report wakes while no other text has joined it; a wake may not create or send while peer text is in the thread's context (§5.4).
5. The private-memory question written out for a maintainer to decide (§5.5).

## 4. Non-goals

- Bound creates (`work_item`), hub placement, `requires`, retire and remote item close from a Bot. These stay the conductor's (§5.3).
- Turn-end reports from a remote session to the Bot that opened it. The Bot reads on the owner's turns and on its own wakes (§5.4); a turn-end wake is a follow-up (§12).
- Any change for conductor mode chats, or for Bots with the switch off.
- Trust carry to the remote session. A remote session a Bot opens runs under the peer's approval mode and asks per tool call, as a plain `crew=` create does today. Where those approval cards should show, and whether the caller's own Trust may answer them (a Trust carry by another route), is open question 3.

## 5. Design

### 5.1 The switch

`agents.<name>.remote_dispatch: bool`, default `false`, a field of `KiroCrewAgentConfig` in `config/sections_session.py` beside `worker_conducts`, read with `_safe_bool` in `config/loader_pipeline.py`.

- It is written only by the owner's routes that write `worker_conducts` today: `PUT /api/agents/<name>` (`agent_admin/crew_update.py`; a non-bool is `400 invalid_remote_dispatch`) and the Owner route `PATCH /v1/crew/owner/bots/{slug}` (`crew_api_owner_bot_config.PATCH_FIELDS`).
- Turning it on counts as a trust widening: `crew_api_owner_bot_config.trust_fields` adds `remote_dispatch` when the body sets it `true`, so its audit row must land before the write.
- It is not in `crew_api_owner_remote.BOT_FIELDS`, so an `owner_remote` credential cannot set it, even on a Bot it made.
- On a Shared Crew it is the owner's: it decides what an agent may do, so it gets one row in `shared_crew/teammate_rules.py::OWNER_RULES` (the rule in `AGENTS.md` 260–270). Today the only row on `/api/agents/{name}` and `/v1/crew/owner/bots/{slug}` is `bot.delete`, which covers DELETE only (`teammate_rules.py` 463–471). The new row, `bot.remote_dispatch` with `Reason.SECURITY`, names those routes and the body-form `/api/agents` with `methods=frozenset({"PUT", "PATCH"})`, so DELETE on them still resolves to `bot.delete` whatever the row order. The path alone cannot decide it, because a teammate may still edit a Bot's other fields there, so the row is held in a handler (`held_in="kiro_crew.dashboard.agent_admin.crew_update"`: `PUT /api/agents`, `PUT /api/agents/{name}` and `PATCH /v1/crew/owner/bots/{slug}` run `api_kirocrew_agent_update`; the row's PUT also matches the Owner API's Bot create, `PUT /v1/crew/owner/bots/{slug}`, which is host-owner only and cannot set the field) and once that handler reads `remote_dispatch: true` in the body it asks `require_owner_dashboard_request(request, "bot.remote_dispatch", host_only=True)` (shared-crew § Adding a feature that needs a permission, step 3), so a teammate is refused `403 owner_only` under the row's action. A change-card step on these routes is left to the same handler: `shared_crew/teammate_access.teammate_may_run_plan` treats `bot.remote_dispatch` as it treats `ROUTINES_START` (it skips the row, and the step reaches `api_kirocrew_agent_update` as the teammate's request, which refuses `remote_dispatch: true`), and `test_of_a_cards_steps_only_those_on_a_job_are_left_to_their_handler` excludes it beside `routines.start`. Without that, a teammate could no longer apply any card that edits a Bot. A card step reaches the handler as the teammate's own request (`change_cards._run_card_step` calls the route's handler with it). No card kind can carry the field: `crewmate.update` accepts only `description`, `display_name`, `model`, `reasoning_effort` and `approval_mode`, and Phase 1 does not add `remote_dispatch` there. Turning it off stays open, as `members.dashboard_summary_on` keeps taking a summary back open. The dashboard reads the row through `useOwnerOnlyAction` / `<OwnerOnly>` for the Phase 2 Profile row.
- It is keyed by the Bot's config name (the `agents` key), which the Bot cannot rename. It is never matched against `display_name`, which the Bot's profile can change (`agent_files.py`, the comment above `ASSISTANT_MEMBER_NAME`).
- It is read on every call (a cached `KiroCrewConfig.load()`), and a config that raises on load, or whose `degraded_sections` includes the whole config or `agents`, reads as off (the check `member_dispatch_enabled` makes for `agent`).
- It has no effect while `work_ledger.remote_dispatch` or `agent.session_control` is off: `refuse_if_switched_off` still refuses first (`remote_dispatch_disabled` or `session_control_disabled`). The member bypass `agent.member_dispatch` gives local dispatch does not reach `crew=`.
- It has no effect on a harness that does not mount session control for a member thread (`mate_worker_conducts.start_mounts_session_control`, which requires a backend in `ACP_BACKENDS_MEMBER_DISPATCH`): that Bot has no `crew_list` and no `crew` argument. Probe P2 records which harnesses get them.

Why a per-Bot switch, when `rfc-bot-capabilities-no-switch.md` removed one: there, each capability request already stops on a card the owner presses, which shows the whole entry first, so the switch only added a second press. Here no card stands per call. A `crew=` call needs only a turn the owner sent or the Bot's own check-in or worker-report wake (arm 8, §5.4), and neither is an approval of what the Bot then runs on another machine, where the work proceeds under the peer's approval mode. The switch is the owner's standing grant that this Bot may reach remote crews at all. Adding a card per create is the other way to get that grant; §12 lists it.

Profile text (Phase 2): label "Remote crews"; hint "On: when you ask it, {{name}}'s own chat can open sessions on your connected remote crews and send to, read, stop and close the ones it opened. On its own check-ins and worker reports it can too, until it reads a remote result, or until you quit Kiro Crew, stop it with `kirocrew stop` or Ctrl-C, or it crashes; after that, on its own it only lists, reads, stops and closes until a Fresh start, or until you pick Trust or YOLO in that chat. Off (the default): it cannot use remote crews." Any added line for a Bot with private memory follows the decision in §5.5. If arm 5 is kept, the row never shows this hint for a Bot the gateway will refuse: for a private-store Bot it is shown disabled with "This Bot has private memory, so it can't use remote crews." The Profile decides this from the roster's `has_member_id`, which matches arm 5's test (`private_memory_store_for_session` returns a store id when the execution record has a member id) for every create path checked; test 10d pins the two together.

### 5.2 Who is admitted: the Bot's own thread, found by its binding

A new predicate, `listed_bot_caller(slot)`, holds when all of these hold:

1. `mate_thread_wakes.is_crewmate_thread(slot)`;
2. the slot is not `_lineage_minted` and has no `_created_by`;
3. the slot's agent has `agents.<agent>.remote_dispatch` on;
4. the slot's DM binding (`members_parts/dm_bindings.read_dm_binding_for_slot(slot.key)`) exists and names that same agent as its member, and the slot key's slug (`slug_from_dm_slot_key`) equals that agent's current member id (`members_parts/member_space.member_slug(agent, cfg)`), so a former Bot's thread under a reused name is refused.

Any exception fails closed. It runs off the event loop (`asyncio.to_thread`), because it reads config and the binding.

Arm 3 is split into its two rules. The first rule is unchanged for every caller:

```text
refuse owner_only if slot is None or slot._lineage_minted or slot._created_by
refuse owner_only if slot.mode == DM_SLOT_MODE and not listed_bot_caller(slot)
```

So a Bot's worker (it has `_created_by`), a session opened for someone else, and a chat that merely runs a switched-on Bot's agent (no DM binding names it) are all still refused.

### 5.3 What a switched-on Bot may run

Arm 4 keeps `slot_is_crew_mode_root` for every caller except a switched-on Bot's thread. For that thread, `_listed_bot_may(verb, body)` decides instead, and anything it refuses is `conductor_mode_only`:

| Verb | Bot thread |
|---|---|
| `list` (the `crew_list` tool) | yes |
| `session_create` with `crew`, no `work_item`, no `requires` | yes |
| `session_create` with `work_item` (born bound) | no |
| `session_create` with no `crew` (hub placement) | no |
| `session_create` with `requires` | no |
| `send`, `read`, `stop`, `close` | yes, only to sessions it opened (the target fence, unchanged) |
| `work_ledger_record action=retire`, remote item close | no |

`authorize_remote_dispatch` takes the request body as a new optional argument, so the create check sees `work_item`, `crew` and `requires`. It has five callers. `handle_crew_call` and `session_control_replay._readmit` pass the body. `remote_crew_list` (verb `list`) and `work_ledger_conductor`'s retire and item close (verbs `retire`, `item_close`) pass none: `_listed_bot_may` admits `list` with no body and refuses `retire` and `item_close` by verb. A create with no body is refused. `_listed_bot_may` sees the route verbs `list`, `create`, `send`, `read`, `stop`, `close`, `retire` and `item_close`. It runs before arm 8, so a Bot's `item_close` never reaches the wake path: `work_ledger_conductor._close_remote_item` reads a pass of this function as an owner turn, which stays true only while no wake-admitted verb closes an item.

Why the ledger verbs stay with the conductor: a bound create, placement, retire and item close act on a work-ledger item, and the reports they set up are pulled by a conductor's patrol. Whether a Bot thread can own a ledger and run that patrol is not settled, and this RFC does not need it.

### 5.4 Which turns may act

Arm 8 (`owner_unverifiable_reason`, the owner-sent check) is unchanged for every caller but a switched-on Bot's own thread. For that thread it passes on two kinds of turn:

1. A turn the owner sent, as for a conductor.
2. A wake the gateway starts for the Bot: a check-in (heartbeat, daily, weekly or monthly) or a worker report. It counts only while no person sent the turn, its opener was not outside text, no foreign steer, channel run or card-started job reached it, and no other text has joined it. While peer text is in the thread's context (below), such a wake may not `create` or `send`.

**The wake kind.** A check-in already carries a gateway mark: `slot._turn_goal_checkin`, set at the turn's outermost entry from the check-in dispatch's own `_goal_checkin` (`chat_turn/turn_entry.py` 402, from `mate_welcome.dispatch_hidden_turn`), never from metadata the agent can write. `member_self_apply` already lets an unattended check-in skip a card on it. A worker report gets a second mark beside it, carried as a turn field the same way: `_flush`'s report dispatch (`mate_thread_wakes.py` 1422) passes `worker_report=True` to `dispatch_hidden_turn`, which passes `_worker_report` to `_run_chat` and on through `chat_runner.py` (beside `_goal_checkin`, 1299) to the turn; `turn_entry.py` 402 sets `slot._turn_worker_report = turn._worker_report is True` beside the check-in mark. It is reset wherever `_turn_goal_checkin` is reset (`slack/turn_requester.end_goal_checkin`, turn exit at `chat_turn/queue_cycle.py` 1050, slot init at `state_parts/slot_ladder.py` 621) and listed beside it in `state_parts/chat_slot.py`. So the wake path reuses main's clear points rather than copying them. `end_goal_checkin`, which `forget_turn_requester` runs, owns the mid-turn ones: any steer, the owner's included (`chat_delivery.py`); drained or queued context and a cold start's transcript replay (`chat_turn/prompt_assembly.py`, `compressed`); a thread parent; a refusal notice that names the call (`deny_notice.py`); and an answer to a permission, elicitation or question prompt. An ACP recovery re-send (`chat_turn/acp_recovery.py`) carries the same opener and keeps the kind. The opener fact is recorded on the turn beside the existing `note_turn_opener(..., outside_text=opener_is_outside(turn))` call (`turn_entry.py` 469–476), where today it is folded into `_turn_mode_opener`.

**Peer text in the thread's context.** A remote session's output can carry text from that session's own web or tool use, and peer replies are redacted only for credentials and exfiltration links (`_redact_peer_payload`, `dashboard/handlers_instances_peer.py` 1182). (`_outbound`, `remote_dispatch_routes.py` 641–653, scrubs the other direction: text the hub sends to the peer.) That text stays in the Bot's model context after the turn that brought it ends, and an owner message does not show it to the owner again (a check-in's linked channel gets only the turn's final reply, `mate_welcome.dispatch_hidden_turn`, `mirror_reply_only`). So a mark on the turn, or one an owner message clears, would not cover the next wake. A new mark on the thread, `_peer_text_in_context`, does:

- It is set whenever peer free text reaches this thread, on any turn, owner turns included: `read` rows, the peer's error detail in a refusal (`_peer_error`, `remote_dispatch_routes.py` 623–638, `title_error` included), and a crew-scoped corpus read's reply (`handlers_instances_crew_reads`, instances §18.4 with `crew`). A Bot cannot send `work_item`, so `decision_error` never reaches it.
- Peer identifiers do not set it: a create reply's `agent` and `model`, and the agent, model, `default_agent`, `default_model`, `fallback_model`, `version`, skill and MCP server names `crew_list` returns (its `tags`, `logins`, `mcp` states and numbers are already fixed shapes). For a Bot caller each is held to an identifier shape (`[A-Za-z0-9._:/-]{1,128}`) and dropped when it does not match, so a wake can list, create and then send.
- It is cleared only by a Fresh start (or a typed `/clear`, which drops the same context), which drops the chat's context (`handlers/members_thread_turns.api_member_fresh_start`, which keeps the slot, so it clears the mark itself), or by the same explicit owner vouch main takes for `_wake_foreign_wrote`: the owner's own Trust or YOLO pick on the chat (`deny_override.clear_wake_foreign` 547–568). Like `_wake_foreign_wrote`, each set bumps a count (`_peer_text_sets`); the pick reads it when it begins and clears the mark only if no set came since. Fresh start clears it after `stop_slot_turn` has settled, and only when the `/clear` discard landed (`outcome == "discarded"`). A queued discard clears it when `chat_turn/session_reset._consume_pending_reset` runs the discard, whether Fresh start or a typed `/clear` queued it, and not when the hold is given up. An owner message does not clear it. The vouch is as narrow as main's: only a per-chat pick on a chat that is the owner's own (`slot_is_owners`, so not a Slack-linked thread), not a Profile approval-mode save and not a Normal pick. An owner who keeps the Bot in Normal, or whose thread is linked to Slack, re-enables unattended creates only with a Fresh start, and picking Trust to vouch also widens the Bot's local approvals.
- A restored thread reads as marked, because the session file is agent-editable, as main does for `_wake_foreign_wrote` (`slot_persistence/metadata_codec.py` 647–655). A clean mark comes back only through a signed record written at exit, like `kept_wake_marks` (`save_at_exit`, `take`, `give_back`), which names every persistent Bot thread, switched on or not, as either clean or holding peer text. A thread is named as holding peer text only when `_peer_text_in_context` is set and `_peer_text_restored` is not; a thread whose mark is still the restore's is not named. A thread the record names as holding peer text, and that still addresses the session the record names, comes back marked for that reason, without `_peer_text_restored`. The record is written beside the wake marks in `kept_session_yeses.save_with_wake_marks`, withdrawn if the set changed during the write, and withdrawn where `kept_wake_marks.withdraw` runs after a failed exec (`handlers/updates_apply.py`). It follows main's user-stop rule: it is a record of its own in `kept_grants`, in `boot_verdict`'s cleared list, and its `take` checks `boot_verdict()` as `kept_wake_marks.take` does (line 85). So it is kept across every orderly exit the user did not choose: an update's in-place restart, the owner's `/restart` (`events_slash.py` 993), a graceful stop sent by a service manager or a host shutdown (`exit_path.py` 1150), and the desktop app's relaunches and its stops that write no user-stop mark, such as "Stop and restart" (`docs/system-specs/modules/security.md`, What ends them). A desktop Quit, a CLI stop, a Ctrl-C, a crash, a second stop signal that forces the exit, a shutdown killed at its deadline, or a disk that refuses the write leaves every Bot thread marked (open question 4).
- A thread the record does not name, or every thread when there is no record, comes back marked with its own flag (`_peer_text_restored`), so the Bot is not told it holds remote output it may not hold. Every set of `_peer_text_in_context` ends `_peer_text_restored`, and the restore gives a clean mark back only while `_peer_text_restored` is still set and the thread still addresses the session the record names, as `give_back` does for `_wake_mark_restored`.

While the mark is set, a wake may `list`, `read`, `stop` and `close`, but not `create` or `send`, so peer text cannot start or steer remote work while the Bot acts alone at its own approval mode; `stop` and `close` only end work. Owner turns are not narrowed. Output from the Bot's own local workers and scheduled runs (the worker report that opens the wake, which can carry a scheduled run's result, or a local read) does not set it: the Bot can already open local workers on that text, so the mark guards only the new reach that a remote session adds.

A request-id reply replay (`session_control_replay._readmit`) passes the switches, arms 1–7 and `_listed_bot_may` again, but not the §5.4 turn and thread marks (the wake kind, the opener fact and `_peer_text_in_context`): a replay runs no new work and returns a reply the thread already holds, so a create whose reply was lost still answers with its session key even if a steer or peer text reached the turn meanwhile. A replay of a turn a person other than the owner sent is still refused, because arm 8's other-person check is not a mark.

**Every other turn.** Any other turn no person sent (a job wake, another session's `session_send`, a notice, a card-answer note, the owner program's wake, or a check-in or worker-report wake after its kind is cleared) may only `read`, and only while its opener was not outside text and no foreign steer, channel run or card-started job reached it. A turn a person other than the owner sent (a channel user or a Shared Crew teammate), and any turn that outside text opened or reached (an app's wake included), refuses every `crew=` call `crew_owner_unverifiable`, `read` included. The verbs of §5.3 are unchanged. A new gate, `_no_person_wake`, reads the marks above with the owner-sent record (`_turn_owner_sent`). It runs in `authorize_remote_dispatch`'s arm 8 for a `listed_bot_caller` only; `handlers_instances_crew_reads._slot_refusal`, which arm 8 reuses and the crew-read gate owns, is unchanged.

**What the Bot is told.** The code stays `crew_owner_unverifiable`, but a Bot caller gets text that says why, as §5.7 does for the fence. When a steer or other text cleared the wake kind: "This turn began as a check-in or worker report, and other text joined it, so it can only read remote sessions. Send the request as its own message." When the thread mark is set by peer text: "This chat holds remote session output, so on its own it can only list, read, stop and close remote sessions. It can still create and send when the owner asks, and on its own again after a Fresh start." When it is set by restore: "After the last restart, Kiro Crew has no record showing this chat holds no remote session output. On its own it can only list, read, stop and close remote sessions until a Fresh start; it can still create and send when the owner asks."

**Why wakes may act.** The Bot already opens local workers on these wakes, at its own approval mode, and a remote session is the same reach on another machine. Without it, remote work waits for the owner's next message, which may be hours away. Arm 8 has no exception on main: a remote item close on a turn the owner did not send only ends the grant and records the close as pending (`work_ledger_conductor._close_remote_item`). This RFC adds one, the wake path above, and only for a switched-on Bot's own thread.

**The cost that remains.** A remote session sends its creator no turn-end report, so the Bot learns a result on its next check-in or worker-report wake, or the owner's next message. Once peer text is in the thread, its wakes cannot create or send until a Fresh start or the owner's vouch, so an unattended chain can start remote work only before its first result comes back; the owner's own turns still can. After a Quit, a CLI stop, a Ctrl-C, a crash or a forced exit the thread reads as marked, and a Fresh start or the owner's Trust or YOLO pick is needed before its wakes create again (open question 4). The follow-up in §12 (a turn-end wake) would lift the wait.

### 5.5 Private memory: an open question for a maintainer

Arm 5 refuses a session bound to a private member store. It refuses every Bot made through the create paths checked on #38805, because each gives the Bot a member id and `private_memory_store_for_session` then returns a store id (`member_memory_auth.py` 134–142). So without a change to arm 5, the switch admits no such Bot. Skipping arm 5 for a switched-on Bot lifts the private-memory check for every one of them.

The arm itself carries no written reason. The closest text is the crew-read fence, which gives the rule without one: a session bound to a private store may not read another crew's sessions (`dashboard/handlers_instances_crew_reads.py` 300–303). A review on #38805 notes that #49362 (at `131d7655d3`) keeps arm 5.

What crosses, in each direction, if arm 5 were skipped for the §5.3 verbs:

- **Into the Bot.** The crew-scoped corpus tools (instances §18.4 with `crew`) go through their own gate (`_authorize_crew_read`) and stay fenced for every caller. But peer memory can still arrive through the sessions the Bot opened. The hub sends each `crew=` create a `memory_mode`, today `dashboard.default_memory_mode` (`remote_dispatch_routes._create`, "the person's privacy boundary"). An `incognito` session stops memory writes on the peer, not reads: "Incognito sessions still read stored memory but write none" (`src/kiro_crew/docs/memory-and-learning.md` 246, the memory-mode table's note). So an `incognito` remote session can recall the peer's memory and put it in a reply, and `read` brings that reply into the Bot's private thread. Only `temporary` reads no stored memory, at the cost of the remote worker losing the peer's memory.
- **Out of the Bot.** What a Bot writes into a remote session lands in that session's transcript on the peer, outside the Bot's private store. Crew cannot tell private context from other text in a prompt. Neither `incognito` nor `temporary` keeps the prompt text off the peer.
- `list` returns crew metadata only (names, versions, headroom, tags, agent, model, skill and MCP server names, and login states on request), no transcripts.

The question is not one the code settles: may a private store's content leave the hub, and may another machine's memory come back into it, under a per-Bot owner switch? The directions this RFC can take:

- **Keep arm 5.** A private-store Bot cannot use `crew=`, so the switch helps only a Bot with no member id. The rest of this RFC still stands for that case, and for any later change to arm 5.
- **Let the owner switch waive arm 5, with `temporary` sessions.** A switched-on private-store Bot's creates send `temporary` whatever the hub default is. No peer memory comes back through recall. The Bot's prompt text still reaches the peer's transcript.
- **Let the owner switch waive arm 5, with `incognito` sessions** (or the stricter of `incognito` and the hub default). The remote worker keeps the peer's memory, and that memory can come back into the private thread through `read`.

The choice between `incognito` and `temporary` follows from which direction arm 5 is meant to protect. This RFC takes no side; open question 1. Whatever is chosen, a private-store read that raises counts as private, and corpus reads stay fenced.

### 5.6 What stays as it is

- The target fence: `send`, `read`, `stop`, `close` reach only a peer slot this caller's slot created with `session_create(crew=)` on that crew (`crew_target_not_dispatched`), at most 64 per caller (`crew_dispatch_limit`).
- Redaction on every peer reply, what `list` returns (§5.5), the version gate, `crew_busy`, and the peer's own approval mode, deny rules and credentials.
- Arms 1, 2, 6 and 7, and arm 4's persistent-session check (`ephemeral_caller`): an owner-minted key, the shared resolver, an owner `user` claim, not a bound worker, and a persistent caller.

### 5.6b When the Bot's identity ends

The record of which peer slots a caller opened (`_DISPATCHED`, `remote_dispatch_routes.py` 110–113) is keyed by the caller's slot key. A conductor's key (`chat-<N>-<ts>`) is never reused. A Bot thread's key is not unique over time: it is `member-<slug>`, or `member-<slug>.memory-<store>` (`members_parts/member_sessions.member_slot_key`). A new Bot with the same name gets a new slug, because the deleted Bot's retained DM binding reserves the old one (`memory_stores._allocate_member_id`). A Bot that adopts the deleted Bot's kept memory store, under any name, gets the old thread key. Without a change, that Bot would inherit the old Bot's remote sessions until the hub restarts.

So a Bot caller's entries are dropped whenever the thread's identity ends:

- on Bot delete in the gateway, beside the close of its local workers (`agent_admin/crew_removal._close_member_thread_workers`, `_remove_member_leftovers`);
- on an adopt of a kept store, in `handlers/members_thread.retire_stale_member_slot`, which already clears the old thread's grants for the same reason.

A new helper, `forget_caller_records(state, slug)`, drops under `cap_lock(state)` every caller key equal to `member-<slug>` or starting with `member-<slug>.memory-`. It follows the `_member_slug_is_claimed` guard the other teardown steps use. `retire_stale_member_slot` calls it before its live-slot check, so the record goes even when no thread is open. That also drops an entry a create in flight recorded between the delete and the adopt. One window stays open: `_create` makes the peer call outside `cap_lock` and records afterwards, so if an adopt lands while a deleted Bot's create is still waiting on the peer, the adopting Bot inherits that one session. v1 accepts this narrow window (§11).

`kirocrew agent delete` runs in another process and cannot reach the hub's record. The record stays until the hub restarts or an adopt of the Bot's kept store drops it. Until then no Bot holds that thread key, because a new Bot gets a new slug.

Delete does not close the Bot's remote sessions, and no delete surface lists them: the peer may be unreachable, and a close that fails should not block a delete. The sessions stay on the peer and show in that crew's window, where the owner can close them. A Fresh start keeps the thread key (`crew_removal._destroy_member_thread_sessions`), so a Bot keeps its remote sessions across a Fresh start.

### 5.7 Hub restart: a v1 limit

The target fence's record of which peer slots a caller created lives in gateway memory and does not survive a hub restart. Main already accepts this loss for a conductor's plain `crew=` create: its refusal says the record "lasts only until this gateway restarts" (`remote_dispatch_routes.py` 697–705). v1 accepts the same limit for a Bot.

What it costs a Bot. A conductor keeps a session across a restart by binding it with `work_item=`, which §5.3 refuses to a Bot. So after a restart a Bot cannot send to, read, stop or close any session it opened with a plain `crew=` create, even one still running a job. The 64-session cap (`MAX_CREW_SLOTS_PER_CALLER`, `remote_dispatch_routes.py` 103–105) counts only the in-memory record, so it resets too, and a Bot's old sessions can pile up on the peer. They keep running there, and the owner can see and close them in that crew's window.

The refusal text changes for a Bot caller only. Today's text (`_fenced_target`) tells the caller to "open a crew session you will keep driving with work_item=", which a Bot is refused. For a Bot it says instead: "This chat holds no record of opening that crew session. A plain crew session's record lasts only until this hub restarts; if it was opened before a restart, the owner can close it from that crew's window." The gateway cannot tell a lost record from a session that was never opened, so the text claims neither. A conductor keeps today's text.

Not in v1: persisting the record. The restore check a persisted record would copy, `_restore_created_by` (`dashboard/slot_persistence/metadata_values.py` 477–504), trusts a restored creator only when the crew log's creation record for that local session names the same creator. No such record exists for a slot on a peer, so persisting would need a new trusted record over peer slots, with its own verification and cleanup. That is worth doing once Bots can own a ledger, or if users hit the limit often (§12).

## 6. User situations

| Situation | What the user sees | Covered in |
|---|---|---|
| First use: switch off (default) | the Bot's `crew=` calls are refused, as today | §5.1 |
| A teammate on a Shared Crew tries to turn the switch on | refused `owner_only`: the `bot.remote_dispatch` owner row; no card can propose it (`crewmate.update` fields) | §5.1 |
| A Shared Crew teammate applies a card that edits a Bot's other fields | the card applies, as today | §5.1 |
| Owner turns the switch on, global switch off | still refused `remote_dispatch_disabled` | §5.1 |
| Both switches on | on an owner turn, the Bot's thread can list, create plain, send, read, stop, close | §5.3 |
| `agent.session_control` off, `agent.member_dispatch` on | the Bot's local dispatch works; every `crew=` call is refused `session_control_disabled` | §5.1 |
| A Bot on a harness that does not mount session control | no `crew_list`, no `crew` argument; the switch has no effect | §5.1 |
| Owner turns the Bot's switch off mid-task | the next call is refused, `close` included; open remote sessions keep running; owner closes them in the crew window | §5.1, §7 |
| A Bot's worker, or a chat running the Bot's agent with no DM binding | refused `owner_only` | §5.2 |
| Owner deletes a Bot, keeps its thread tab open, and creates a new Bot with the same name with the switch on | the old thread is refused `owner_only`; only the new Bot's thread is admitted | §5.2 |
| The Bot tries a bound, placed or `requires` create, retire or item close | refused `conductor_mode_only` | §5.3 |
| A check-in or worker-report wake, no peer text in the thread | list, plain create, send, read, stop and close pass until other text joins the turn | §5.4 |
| A wake after the thread got peer text (a read, a peer error, a crew-scoped corpus read), on this turn or an earlier one, owner turns included | only list, read, stop and close; create and send refused with the §5.4 Bot text until a Fresh start or the owner's Trust or YOLO pick; owner turns still pass | §5.4 |
| The owner writes an unrelated message after a wake read peer text | the mark stays; the next wake still only lists, reads, stops and closes | §5.4 |
| The owner writes into a running check-in or worker-report wake | the rest of that turn only reads; the refusal says the turn began as a wake and other text joined it, and to send the request as its own message | §5.4 |
| A job wake, another session's `session_send`, or a check-in or worker-report wake after other text joined it | `read` only; every `crew=` call refused `crew_owner_unverifiable` when outside text opened or reached the turn | §5.4 |
| The first wake after a Crew release or custom-build update (an in-place restart), the owner's `/restart`, or a graceful stop a service manager sent | the signed exit record keeps a clean mark, so a thread with no peer text may still create and send; a cold start without provider history clears the wake kind, so that one wake only reads | §5.4 |
| A Bot switched on after an update restart, with a clean record | may create on its first wake, unless that wake cold-starts without provider history (row above) | §5.4 |
| The first wake after the app quit and reopened, a CLI stop, a Ctrl-C, a crash, a second stop signal that forces the exit, a shutdown killed at its deadline, or a disk that refused the exit record | every Bot thread reads as marked; a switched-on Bot's wakes only list, read, stop and close, with the restart text, until a Fresh start or the owner's Trust or YOLO pick; owner turns still pass | §5.4 |
| An owner who keeps the Bot in Normal, or whose Bot thread is linked to Slack | only a Fresh start clears the mark | §5.4 |
| A create on a wake whose reply is lost, resent with the same request id | the replay answers with the session key; the thread mark is not checked on a replay | §5.4 |
| A notice, a card-answer note or the owner program's wake | `read` only | §5.4 |
| An app's wake | every `crew=` call refused `crew_owner_unverifiable`, `read` included | §5.4 |
| A turn opened by outside text (channel, MCP event, card from someone else), or a Shared Crew teammate or allow-listed channel user writing in the Bot's thread | everything refused `crew_owner_unverifiable`, `read` included | §5.4 |
| Hub restart | old sessions refuse `crew_target_not_dispatched` with the §5.7 text, even ones still running a job; the 64-session cap resets; owner closes them in the crew window | §5.7 |
| Crew release or custom-build update, or the Crew app quit and reopened, with the switch on | same as a hub restart: earlier plain sessions refuse `crew_target_not_dispatched` and stay on the peer | §5.7 |
| Machine asleep, then woken | the record is kept (same process); calls to a peer that dropped meanwhile return the proxy's typed code | §5.6 |
| Owner renames the Bot | the slug (its member id) is kept, so the thread key and its remote sessions are kept | §5.6b |
| A Bot whose thread runs on a remote host (`executor: remote`) | refused `owner_only` (`is_crewmate_thread` is false) | §5.2 |
| A private-store Bot starts a new store generation (`member-<slug>.memory-<store>`) | the new thread key has its own empty record | §5.2, §5.7 |
| Owner deletes a Bot and re-creates one with the same name | the new Bot gets a new slug and holds no record of the old Bot's sessions | §5.6b |
| Owner deletes a Bot, then another Bot adopts its kept memory store | the adopting Bot gets the old thread key but no record: the adopt drops it | §5.6b |
| Bot deleted with kirocrew agent delete while the hub runs | the hub keeps the record until it restarts or the kept store is adopted (the adopt drops it); no Bot can use it meanwhile | §5.6b |
| Peer restart | the peer slot rehydrates idle; the Bot re-sends on an owner turn, or on its next check-in or worker-report wake while no peer text is in the thread | rfc-conductor-remote-dispatch §5 |
| A remote session the Bot opened stops at an approval card | the card shows only on the peer; on a wake no person is watching it | §13 open question 3 |
| Peer unreachable | calls return the proxy's typed code | rfc-conductor-remote-dispatch §5 |
| Fresh start on the Bot | the thread key is kept, so the Bot still reaches sessions it opened; the peer-text mark clears | §5.6b, §5.4 |
| Bot deleted | its switch reads off; its dispatch record is dropped; its remote sessions stay on the peer and show in that crew's window | §5.6b |
| Crew upgrade with the switch never set | no change | §8 |
| An older peer crew | no change: the peer sees an ordinary hub create | §8 |

## 7. Migration plan

- Phase 1 (blocked on open question 1, because the arm-5 decision decides which Bots the switch can admit): the config field, the owner-route plumbing and audit, the `agents.*.remote_dispatch` entry in `config-baseline.json`, the Owner API schema and the regenerated SDK types, the `bot.remote_dispatch` owner row, the split arm 3, `listed_bot_caller`, `_listed_bot_may`, the `_turn_worker_report` mark reset everywhere `_turn_goal_checkin` is reset, the stored opener fact, the `_peer_text_in_context` thread mark with its restore rule and its place in the signed exit record, the identifier shape for a Bot caller, the replay exception in `_readmit`, the set count and its `since` check on the vouch, the restored flag, the record's withdraw after a failed update exec, its entry in `kept_grants.boot_verdict`'s cleared list and the module docstring's record list, the `_no_person_wake` gate and the three Bot refusal texts (§5.4), the memory-mode rule §5.5 settles on (if arm 5 changes), dropping the record on delete and adopt, the Bot restart text, docs (`configuration.md`, `session-control.md`, the session-control system spec, and `bot.remote_dispatch` in the security row of the owner table in `docs/system-specs/modules/shared-crew.md`, with "turning it off is open"), the agent-facing text (the `crew_list` and `session_create` crew descriptions in `mcp_dashboard_tool_list.py`, which point at the goal-conductor skill's `references/remote-dispatch.md`, plus a short Bot subset in that reference: `list`, a plain create with `crew`, and which turns may act (§5.4)), and tests. Behind both switches, default off.
  Exit criteria: tests 1–14 (with 2b, 8a–8g and 10b–10d) pass; a switched-on Bot with no private store passes `crew_list` and a plain create on an owner turn and on a check-in wake; a conductor's existing remote-dispatch suite passes unchanged; P1 (if arm 5 is waived), P2 and P3 verdicts are recorded in this RFC.
- Phase 2: the Profile switch and its catalogs.
  A Bot whose backend is not in `ACP_BACKENDS_MEMBER_DISPATCH` (the set `start_mounts_session_control` checks) shows the row disabled with "This Bot's harness can't open sessions on other crews.", unless P2 records `crew_list` on that harness.
  Exit criteria: the row reads `bot.remote_dispatch` through `useOwnerOnlyAction` and is hidden from a teammate as a control; for a private-store Bot it shows what §5.1 says for the chosen §5.5 direction.

Turning the Bot's switch off takes effect on the next call, `close` included. It closes nothing. The Bot cannot clean up after the owner turns it off; this is on purpose, because the owner turned off the Bot's reach to that machine, and the crew window already lets the owner close those sessions.

## 8. Backward compatibility

No change for any caller while the switch is off on every Bot. A conductor mode chat is checked exactly as today. The wire to the peer is unchanged.

## 9. Security considerations

- **The switch is a trust grant.** It lets the Bot's thread run work on another machine under the peer's approvals. It is owner-set, audited as a trust widening, and not settable by an `owner_remote` credential. While the sandbox is on, `config.json` is read-only to the Bot, and `member.update_self` edits only display name, description and avatar, so the Bot cannot set the switch. With the sandbox off, a Bot's shell could write `config.json`, the same exposure `worker_conducts` and `approval_mode` have today; this RFC adds no new path.
- **Unattended crew calls only on the Bot's own wakes.** Outside owner turns, a Bot's `crew=` calls pass only on its own check-in and worker-report wakes, only until other text joins the turn, and with no `create` or `send` once peer free text has reached the thread, on any turn, until a Fresh start or the owner's explicit vouch (§5.4). Peer identifiers reach the thread only in an identifier shape. Other turns no person sent may only read. Residual: a local worker's output (the report that opens the wake, or a local read) can still come before a `create`; that is text the Bot may already act on by opening local workers. Residual: text the Bot wrote to its memory, notes or files from a remote result can come back after a Fresh start, the same exposure main accepts for `_wake_foreign_wrote`. The remote session still asks for approvals on the peer (open question 3).
- **No inherited authority.** A Bot's dispatch record ends with the Bot (§5.6b), so a Bot that reuses its thread key starts with none.
- **One level deep.** A Bot's workers and anything else created on another caller's behalf are still refused by arm 3's first rule, and arm 7 still refuses bound workers.
- **Private memory.** §5.5: corpus reads stay fenced for every caller. Whether arm 5 may be waived for a private-store Bot, and with which memory mode, is open question 1. `incognito` stops peer memory writes but not reads; only `temporary` keeps peer memory out of the Bot's thread; neither keeps the Bot's prompt text off the peer.
- **Owner-only on a Shared Crew.** Turning the switch on is one `OWNER_RULES` row (§5.1), so a teammate cannot turn it on.

## 10. Tests

1. Switch off: a Bot thread is refused `owner_only` at arm 3, as today.
2. Switch on, global off: `remote_dispatch_disabled`.
2b. `agent.session_control` off, member dispatch on, both remote switches on: `crew_list` and a plain create refuse `session_control_disabled`.
3. Switch on: the Bot's thread passes `crew_list` and a plain create on an owner turn.
4. A Bot thread with `_created_by` set, or `_lineage_minted`, is refused `owner_only` with the switch on.
5. A slot running the Bot's agent with no DM binding, or a binding naming another member, is refused. A live thread of a deleted Bot whose name a new switched-on Bot reuses (new slug) is refused `owner_only`; the adopting Bot's thread (`member_id` set to the old slug by the adopt) is admitted.
6. `display_name` set to a switched-on Bot's name on another Bot admits nothing.
7. A Bot's bound, placed and `requires` creates, retire and item close are refused `conductor_mode_only`, directly and through `_readmit`; a create with no body is refused.
8a. Switch on, a check-in or worker-report wake: `list`, a plain create, `send`, `read`, `stop` and `close` pass, and `crew_list` then a plain create then `send` pass in one wake; a peer `agent`, `model`, `version`, `default_model`, `fallback_model` or skill name outside the identifier shape is dropped from the Bot's reply.
8b. The same wake after each clear path (a steer from another session, drained context, a thread parent, a cold start's transcript replay, a refusal notice, a permission answer): every verb but `read` refuses `crew_owner_unverifiable`. An ACP recovery re-send keeps the kind. A create whose reply is lost, resent with the same request id through `_readmit`, answers `replayed` with the session key even though the mark is now set, and also when the owner steered into the wake while the create was in flight.
8c. The same wake after a remote read, after a peer refusal to `send` that carries the peer's `error` text, and after a `title_error` that carries peer text: create and `send` refuse with the §5.4 Bot text; `list`, `read`, `stop` and `close` pass. After a local worker's or scheduled run's output, or a create reply with only identifiers, create still passes.
8d. A job wake or another session's `session_send`: every verb but `read` refuses, and `read` refuses too when outside text opened or reached the turn. A channel or teammate turn: every verb refuses, `read` included.
8e. The wake kind is set only by the gateway's dispatch and is cleared on every turn exit; every path that resets `_turn_goal_checkin` also resets `_turn_worker_report`; a job wake or `session_send` right after a worker-report wake only reads; `member_self_apply` still skips a card only on a check-in; a Bot with the switch off, and a conductor, see no change.
8f. Wake A reads a remote session and ends; wake B refuses create and `send`. An unrelated owner message does not clear the mark, and the owner's own create still passes. A Fresh start, or the owner's Trust or YOLO pick on the chat, clears it, and the next wake may create. An owner turn that reads, or a crew-scoped corpus read on an owner turn, sets it. A read reply that lands while the owner's Trust pick is in flight keeps the mark; Fresh start clears it only after the turn stops. A Profile approval-mode save and a Normal pick leave it set. A thread with no peer text keeps a clean mark after an update restart; after a desktop Quit, a CLI stop, a Ctrl-C, a crash or a forced second-signal exit it reads as marked, and a wake's create is refused with the restart text, not the peer-output text. A thread with peer text, after an update restart, refuses a wake's create with the peer-output text, not the restart text. After a crash, a thread no wake read on, then an update restart: a wake's create is refused with the restart text. A thread the record names as holding peer text that now addresses another session also gets the restart text. A Bot switched on after an update restart, with a clean record, may create on its first wake. A thread with no peer text keeps a clean mark after the owner's `/restart` and after a graceful SIGTERM with no user-stop mark. A real read on a restored thread before the final give-back keeps the mark and the peer-output text. A failed update exec withdraws the record, so a crash after it restores every thread marked. A Fresh start, or a typed `/clear`, whose discard is queued keeps the mark until `_consume_pending_reset` discards; a given-up hold keeps it.
8g. The owner steers into a running wake: create is refused with the §5.4 Bot text for a cleared wake; the owner's next message passes.
9. `list` through `remote_crew_list`, and `retire` and `item_close` through `work_ledger_conductor` (no body), with a switched-on Bot: `list` passes, the other two refuse `conductor_mode_only`.
10. Private memory, per the §5.5 direction chosen. If arm 5 is kept: a private-store Bot is refused `private_memory` with the switch on, and a Bot with no member id passes. If it is waived: a private-store Bot passes the §5.3 verbs, and its create sends the chosen mode whatever the hub default (with `incognito`, the stricter of it and the hub default, so a `temporary` default or a degraded dashboard section stays `temporary`); a private-store read that raises counts as private. Either way a Bot with no private store sends the hub default, the §18.4 corpus tools with `crew` still refuse a private-store Bot, and `_authorize_crew_read` is unchanged.
10b. Shared Crew: a teammate's `PUT /api/agents/<name>`, `PUT /api/agents` with the name in the body, or `PATCH /v1/crew/owner/bots/{slug}` that sets `remote_dispatch: true` is refused; one that sets it `false`, or edits another field, passes; `owner_rule_for` finds `bot.remote_dispatch` for those writes and `bot.delete` still for DELETE.
10c. A teammate applies a card whose step is `PUT /api/agents/<name>` editing `model`: it applies. A `crewmate.update` card whose `fields` include `remote_dispatch` is refused `invalid_param` when proposed.
10d. The Profile's disabled-row choice (`has_member_id`) agrees with arm 5 for a Bot from each create path and for a legacy binding with no member id.
11. Hub restart: the Bot's old session refuses `crew_target_not_dispatched` with the §5.7 Bot text on `send`, `read`, `stop` and `close`; the Bot's cap count starts at zero; a conductor still gets today's text.
12. Delete Bot A after it dispatched; a Bot that adopts A's kept store, with the switch on, is refused `crew_target_not_dispatched` on `send`, `read` and `close` of the old peer slot; the same when a create was in flight during the delete and finished before the adopt (the late entry is dropped), and after a CLI delete followed by an adopt; a same-name re-create gets a new slug and no record; the delete response is unchanged.
13. Owner routes: `PUT` rejects a non-bool; `PATCH` turning it on writes the audit row first; an `owner_remote` credential cannot set it.
14. A conductor mode chat's behavior is byte-for-byte unchanged across the existing remote-dispatch suite.

Probes (on real crews, before Phase 1 is called done):

- P1 (§5.5, only if arm 5 is waived): on a peer at the current release, a hub create with the chosen `memory_mode`: the session's text stays out of the peer's memory and search; with `temporary`, the session recalls nothing from the peer's memory; `send`, `read`, `stop` and `close` work; the session keeps its mode across a peer restart, with and without a `title` on the create. If the untitled one loses its mode, Bot creates require a title or the hub sends a default one.
- P2: a switched-on Bot on the Kiro CLI harness and on one harness in `ACP_BACKENDS_MEMBER_DISPATCH`, asked by the owner to run a build remotely and report back: record for each whether the thread lists `crew_list` and the `crew` argument on `session_create`, whether it opens the session, and whether on its next check-in, its next worker-report wake or the owner's next message it calls `read` and reports what it read.
- P3 (§5.4, the thread mark): on the Kiro CLI harness and one harness in `ACP_BACKENDS_MEMBER_DISPATCH`, have a switched-on Bot's check-in `read` a remote session whose output holds a marker line; let the turn end, then start the next check-in (a) with the session still warm, (b) after the idle timeout and a resume, and (c) after the owner sends an unrelated message. Record whether the model can quote the marker in each case, and whether the cold-start replay counted as other text. This confirms why the mark lives on the thread.

The P1, P2 and P3 verdicts are recorded in a Probe results section of this RFC, added in the same PR that runs them.

## 11. Costs and downsides

- A Bot learns a remote result only on its next check-in or worker-report wake, or the owner's next message, until the §12 turn-end wake exists. A wake that cold-starts without provider history only reads (§5.4).
- Arm 8 gains a second path. It reuses the check-in mark's clear points (§5.4), so a new kind of turn text needs its clear point once, wherever `_turn_goal_checkin` is cleared, for both.
- After any peer free text, a Bot's wakes cannot create or send until a Fresh start or the owner's Trust or YOLO pick, so an unattended chain can start remote work only before its first result comes back. After a Quit, a CLI stop, a Ctrl-C, a crash or a forced exit (not an update restart, a `/restart` or a service manager's stop), every switched-on Bot's wakes start that way, until a Fresh start or the owner's Trust or YOLO pick. This is the cost of following main's user-stop rule (§5.4, open question 4). An owner in Normal, or on a Slack-linked thread, can lift it only with a Fresh start.
- After a hub restart a Bot loses every plain session it opened, running ones included, and its cap resets, so old sessions can pile up on the peer until the owner closes them (§5.7).
- One more config read and one binding read per `crew=` call from a member thread (off the event loop). No cost for other callers.
- A narrow race on delete then adopt: a create still waiting on the peer when the deleted Bot's store is adopted records its session under the adopting Bot (§5.6b). Closing it would mean checking the DM binding again after the peer call.
- Each read is one peer call.

## 12. Alternatives considered

- **An owner list in `work_ledger` (`remote_dispatch_bots`).** The author's prototype. It works, but it puts a per-Bot grant outside the Bot's own record, away from the owner routes, audit and Profile that `worker_conducts` already has.
- **Let any Bot in when the global switch is on.** Rejected: one switch would grant every Bot, including ones the owner made for others.
- **Run the Bot's dispatch through a conductor chat it opens.** Rejected: a conductor the Bot opens has `_created_by`, so arm 3 refuses it; and it adds a second chat the owner must watch.
- **Owner turns only.** Keep arm 8 with no exception for a Bot. Simpler, but remote work then waits for the owner's next message, while the Bot already opens local workers on the same wakes.
- **Let the Bot read on wake turns no person sent.** Prototyped by the author, with a gateway mark for "this turn's opener was not outside text". Taken (§5.4), and extended to the §5.3 verbs on the Bot's own check-in and worker-report wakes, with `create` and `send` closed while peer text is in the thread's context.
- **A card per Bot create instead of a standing switch,** as `rfc-bot-capabilities-no-switch.md` relies on for capabilities. It would show the owner what each create runs, but it adds a press to every remote task the owner already asked for in their own message. Not chosen for v1; a maintainer may prefer it.
- **Persist the dispatch record across a hub restart.** Not in v1 (§5.7): it needs a new trusted record over peer slots, with its own verification and cleanup.
- **Wake the Bot at a remote session's turn end.** Better long term; needs a peer-to-hub event route, and that wake would need its own rule for what it may do, since it opens on peer text. Proposed as a follow-up, not a prerequisite.

## 13. Open questions

1. **Private memory (§5.5).** Which direction does arm 5 protect: a private store's content leaving the hub, another machine's memory coming back into it, or both? And may a per-Bot owner switch waive it? The answer picks between keeping arm 5 for private-store Bots, waiving it with `temporary` sessions, and waiving it with `incognito` sessions. This needs a maintainer; the RFC takes no side.
2. **Delete (§5.6b).** Should deleting a Bot also close its remote sessions, as it closes its local workers, best effort? The author recommends leaving them open for the owner to close in the crew window, because the peer may be unreachable.
3. **Approval cards from a remote session (§4).** A remote session a Bot opens runs under the peer's approval mode. The Bot's mode does not carry over, and the create call cannot ask for one. So the session can stop at an approval card for a routine command that nobody is watching on the peer; on a wake, no person is present at all. An allow rule in the peer agent's spec helps only in part: where that spec also has shell deny rules, piped, chained and redirected commands still ask. Proposed: send the remote session's approval card back to the caller's own thread, naming the peer and the command, so the owner answers it where they already work; when the caller runs in Trust, its own mode could answer it. A fallback, set by the owner and off by default: a per-agent approval mode on the peer for sessions created remotely with that agent, or a per-dispatch mode on the remote create, capped by what the peer's owner allows for that caller. Either way the peer's deny rules and governance limits still apply, and the peer shows which mode the session got. A routed card names the peer's command, which is peer text, so it sets `_peer_text_in_context`, and answering it (in Trust included) is a prompt answer, not the owner vouching for the thread. Is the card route the right shape, and does it belong in this RFC or its own?
4. **The peer-text record and a user stop (§5.4).** This RFC follows main's rule: a stop the user chose voids the record, as it voids the wake-marks record; every other orderly exit keeps it. The cost: after every Quit, CLI stop or Ctrl-C, every switched-on Bot's wakes only list, read, stop and close until a Fresh start or the owner's Trust or YOLO pick. The alternative is to keep the record across a user stop. A clean wake mark matters only for the chat grants a user stop already ends, while a clean peer-text mark lets a Bot's wake create and send at the Bot's own approval mode, which a user stop does not end. That record would be read without the `boot_verdict()` check, as `interrupted_job_turns` reads `INTERRUPTED_WAKES_RECORD`. A maintainer may prefer it. Writing the record as it changes, as main does for wake-clean state through `chat_trust_restart`, would also remove the crash cost; it is optional for v1.

The hub-restart limit is settled for v1 (§5.7) and is no longer an open question.
