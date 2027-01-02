---
title: Child Bots — a Bot creates Bots it then manages
summary: "Nothing built; it changes no code. Answers [#62383](https://github.com/kirodotdev/KiroCrew/issues/62383); acceptance requested from a maintainer. Proposes an owner-only list of Bots that may ask for children, an owner-pressed `crewmate.create_child` card raised from a person's turn, a gateway-written creator record, creator-only reach (send, read, status, stop, pause, resume, close), `[Bot report]` turns and owner-pressed cards for a child's mode and tools."
status: draft
author: donivatamazondotcom
created: 2026-12-30
last-audited: 2026-12-30
audited-at: 3f6da0dbe6
doc-pr: null
implementation-prs: []
tracking-issues: [62383]
supersedes: []
superseded-by: []
---

# RFC: Child Bots

Status: `draft`. Nothing built; it changes no code. Answers
[#62383](https://github.com/kirodotdev/KiroCrew/issues/62383); acceptance is
requested from a maintainer. Every code claim below was checked on main at
`3f6da0dbe6` and names a file and a symbol, per this directory's README. Paths are
under `src/kiro_crew/` unless they start with `docs/`.

## Summary

A Bot may ask for a Bot of its own, called a **child Bot**, and then manage it. The
ask is a card that Kiro Crew draws and only the owner presses, so
the owner decides every child Bot and its approval mode. Once made, the child records
the Bot that asked for it, the way a `session_create` child records its creator. The
creator may send to, read, check, stop, pause, resume and close its own child Bots,
and no other Bot. When a child Bot ends a turn, its creator gets a report turn, as a
Bot gets for its own workers today.

A child Bot never takes its creator's Trust. The creator may propose a mode and a tool
set for it; only the owner's press applies them. The feature is off until the owner
lists, in a new setting, which Bots may ask for children.

## Motivation

### What a Bot can do today

- **Create a Bot, but not from its sandbox.** `kirocrew agent create`
  (`cli_commands_agent.py`, `_handle_agent`) writes the new Bot straight into the
  config through `memory_stores.py` `persist_member_config`. The config files are on
  the agent write-protected list (`security/paths_lists.py`,
  `_WRITE_PROTECTED_HOME_PATHS`) and the OS sandbox mounts them read-only, so the
  command works from a Bot's shell only with the sandbox off. The accepted
  `rfc-agent-self-change.md` routes a Bot create from a chat through the
  `crewmate.create` card (`change_card_catalog_kinds.py`, `KIND_CREWMATE_CREATE`).
- **Not use the Bot it made.** A Bot's thread is minted by
  `dashboard/handlers/members_thread.py` `open_member_thread` with an empty
  `_created_by`. `dashboard/session_managers.py` `holder` then answers `""`, and
  `dashboard/session_control_parts/caller_access.py` `_outside_reach` refuses every
  run verb at `if not holder`, before `agent.session_manager_chain` is read. The
  refusal is `not_creator` (`_not_creator_reason` in
  `dashboard/session_control_parts/target_authorization.py`); through the HTTP gate a
  Bot reads "this session can only control sessions it created itself", and the
  inline path reads "a Bot can only control worker sessions it created itself".
- **Hear nothing back.** A Bot hears from its own workers:
  `dashboard/mate_thread_wakes.py` `note_turn_end` calls `_report_to_creator`, which
  runs one hidden `[Worker report]` turn in the Bot's thread. `reporting_creator`
  finds the creator through `_attested_creator_key`, which needs `_created_by` plus a
  gateway witness (`_lineage_minted`, `_reports_to_creator` or the crew log's tree).
  A Bot thread has none of these, so a child Bot's turn end wakes nobody.
- **Not stop or pause it.** The Pause on a Bot's profile is `bot_pause.py` over
  `crew_pause.py`; its routes in `dashboard/handlers/crew_pause.py` admit only the
  dashboard owner, and no session-control tool reaches them.
- **Talk across channels, with a preview on.** With the `bot_messaging` Feature
  Preview on, every Bot record is a member of the bot messaging server under its slug
  (`channel_host/bot_messaging.py`, module docstring). That is a channel path, not a
  session-control one, and this RFC does not change it.

### What goes wrong

1. An owner who wants one Bot to run others (a planner Bot with one Bot per project,
   a triage Bot that starts a reviewer Bot) must hand each message across by hand.
   Issues [#57251](https://github.com/kirodotdev/KiroCrew/issues/57251) and
   [#35035](https://github.com/kirodotdev/KiroCrew/issues/35035) ask for that
   orchestrator shape.
2. A Bot that can ask for a Bot but cannot stop it holds the heavier power without
   the lighter one.
3. A Bot created with `kirocrew agent create` or the `crewmate.create` card pins no
   approval mode, and an unset mode reads as Trust (`config/sections_agent_fields.py`,
   `MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE = "trust"`). The card's plan posts
   `/api/agents` with no `approval_mode` (`change_card_catalog_plans.py`, the
   `KIND_CREWMATE_CREATE` branch). A Bot asked for by a Bot would run at Trust with
   nobody having chosen it.

## Goals

1. A Bot made at a Bot's request records its creator, written by the gateway.
2. The creator reaches its own child Bots for send, read, summary, status, stop,
   pause, resume and close, and reaches nothing else.
3. A child Bot's turn end gives its creator one report turn.
4. A child Bot never inherits its creator's Trust. Its mode, and any wider tool set,
   is set only by the owner's press on a card Kiro Crew draws.
5. A change the owner approves takes effect without a Fresh start where Kiro Crew can
   already do that, and the RFC names where it cannot.
6. Off by default, and nothing changes for any Bot the owner made.

## Non-goals

- **Bot-to-Bot messaging in general.** Session-control reach is only between a
  creator and its children. Peer DM between any two Bots stays with
  [#10527](https://github.com/kirodotdev/KiroCrew/issues/10527),
  [#58486](https://github.com/kirodotdev/KiroCrew/issues/58486) and
  [#46183](https://github.com/kirodotdev/KiroCrew/issues/46183). The `bot_messaging`
  preview keeps its own rules.
- **Report turns for plain chats.** A plain chat's `session_create` child waking its
  creator is [#21931](https://github.com/kirodotdev/KiroCrew/issues/21931). This RFC
  reuses the Bot path only.
- **Remote crews.** A child Bot's use of `crew=` is
  [#38805](https://github.com/kirodotdev/KiroCrew/issues/38805) and its RFC PR
  [#62925](https://github.com/kirodotdev/KiroCrew/pull/62925). This RFC adds no
  remote reach.
- **Deleting.** Deleting a Bot stays the owner's. A creator may close a child's chat;
  it may not delete the child.
- **Per-Bot memory rules.** A child Bot gets an empty member store, as every new Bot
  does (`_handle_agent` refuses a named store: "members receive an empty member
  memory store automatically"). A switch to keep one Bot memory-free is
  [#59585](https://github.com/kirodotdev/KiroCrew/issues/59585).
- **Unattended creates.** A Heartbeat, check-in, schedule, report or message turn
  never asks for a child Bot. Only a person's turn does.

## Design

### 1. The owner's switch

A new setting, `agent.child_bot_creators`, lists the Bots (by config name) that may
ask for children. It is empty by default, so no Bot can ask for a child Bot. It is
written by the owner (Settings, the dashboard API or the owner's own terminal), never
by an agent, because the config is agent write-protected.

The list names creators, not templates, because a template no longer sets what a Bot
can do. A create may name only the built-in `kirocrew` template
(`mate_config.py` `start_template_refusal`), and the create route then binds every
Bot to its own file (`dashboard/agent_admin/crew_records.py`
`_api_kirocrew_agents_create`, `kiro_agent = name` after `write_mate_config`). A
child Bot is created the same way, so it starts with the default abilities every new
Bot has; what it can do then follows its own file and its mode, both of which only
the owner changes (§5).

The creator link holds only while the creator is on the list. If the owner takes the
creator off the list, reach ends in both directions and the refusal says why
(`creator_not_allowed`). Deleting a Bot takes its name off the list in the same delete
teardown (`crew_removal.py`), so a Bot made later under that name is not on it until
the owner adds it.

`agent.child_bot_creators` joins the `config.security` row's `config_roots` in
`shared_crew/teammate_rules.py`, beside `agent.session_control`, so a Shared Crew
teammate's write is refused `owner_only` (`owner_rule_for_config_key`).

### 2. Asking for a child Bot

A Bot asks for a child through the `kirocrew-mate` MCP server's `propose` tool, the
same path a Bot uses to ask for its own model or mode (`mcp_mate.py`,
`dashboard/handlers/member_self.py` `api_member_self_propose`), with a new request
name, `child_bot`. The caller is the attested Bot thread, resolved from the calling
slot by the signed per-session token that tool already carries, never from a name in
the body.

The request:

1. is refused unless the turn is one a person sent in the creator's own thread
   (`dashboard/handlers/guide.py` `_resolve_agent_caller`; `member.propose_self` is
   already in `_USER_TURN_OPERATIONS`, and `child_bot` stays out of
   `dashboard/handlers/member_self.py` `OWN_GOAL_PROPOSALS`, so
   `api_member_self_propose` refuses it with `not_user_turn` on any turn the person
   did not send): a Heartbeat, check-in, schedule, `session_send` turn, report turn or
   sub-agent result is refused, and a turn from a channel is refused `channel_caller`
   as today;
2. is refused unless the caller is on `agent.child_bot_creators`;
3. is refused when the caller is itself a child Bot (one level only; see Open
   questions);
4. is refused past a per-creator count of child Bots (proposed default 8), counting
   the creator's child Bots and its pending child-Bot cards;
5. is refused while the creator is paused (`crew_pause.py` `blocks_create`);
6. becomes a card of a new kind, `crewmate.create_child`, drawn in the creator's
   thread.

`child_bot` is never applied through `agents.<name>.self_apply`
(`dashboard/handlers/member_self_apply.py` `propose_and_apply`); it is always a card.

**The kind.** Today's `crewmate.create` (`change_card_catalog_kinds.py`) takes only
`name`, a required `goal`, `schedule` and `model`, hard-codes the `kirocrew` template
and sends no `approval_mode` (`change_card_catalog_plans.py`). The new kind takes
`name`, `approval_mode` (editable on the card) and an optional `model` and `goal`;
its plan names the `kirocrew` template, as `crewmate.create` does. The
creator's identity comes from the card's gateway-recorded asking chat, never from
its params.

**What the owner sees.** The name, the workspace (the creator's), an empty
member store, the approval mode (§5), and the line "<creator> will be able to send
to, read, stop, pause and close this Bot, and read its whole chat".

**Who presses.** The owner only, whatever the card's risk: a new
`shared_crew/teammate_rules.py` `OWNER_RULES` row, `cards.child_bot`, with
`held_in="kiro_crew.dashboard.handlers.change_cards"` and no paths.
`_run_card_step` refuses a Shared Crew teammate's press with `owner_only` when
`is_owner_only("cards.child_bot")` holds and the card's kind is
`crewmate.create_child`, or the card carries the gateway-set field `child_of` (set
when a §5 proposal names a child). The check is its own test, run for every Shared Crew teammate's press right after the
card record is read and before `teammate_may_run_plan`, because that plan check passes
a create plan (no `OWNER_RULES` row covers `POST /api/agents`). It does not depend on
the `widen` mark. Trust,
YOLO and Approve for me never press it.

**Checked again at the press.** When the apply is admitted, the gateway re-checks
steps 2 to 5 and that the creator still exists with the same `member_id`, the way the
`crewmate.import` card asks its gate again at press. A card pressed after the owner
emptied the list, paused or deleted the creator, or past the count, is refused and
makes no Bot.

**The apply.** One `POST /api/agents` (`_api_kirocrew_agents_create`, which already
accepts and validates `approval_mode`) with the pressed mode. The route writes the
creator record only during an apply step of a `crewmate.create_child` card the press
middleware has already verified, and it reads the creator from that card's record,
never from the body.
`_arm_card_undo_cron_guard` (`change_cards_step_keys.py`), which `_run_card_step`
calls once `match_step` passes, sets a new request key, `REQ_CARD_CHILD_OF`, to the
creator's `member_id` from the card record on the `POST /api/agents` apply step of a
`crewmate.create_child` card, as it sets `REQ_CARD_HOOK_CREATE` for a hook card's
apply.
The route writes a record only when that key is set. That route admits the owner's dashboard, a Shared Crew teammate
and the owner's remote credential (`dashboard/handlers/agents.py` `_require_owner`),
so a body that asks for a creator link without that card is refused
`child_link_needs_card` and writes no record. The record is written under the same
config lock, right after `persist_member_config` publishes the Bot. A crash between
the two leaves a plain Bot with no record, which no Bot reaches. The card is then
marked for review (`interrupted`, no Undo), as every card step cut off mid-route is
(`_settle_cut_off`, `CardStore.begin_step`), and it is never pressed again. The owner
deletes that Bot from the Bots page. A press whose answer was only lost gets the
card's recorded result (`card_replay`) and runs nothing. On load, a record
whose child `member_id` is in no config entry is dropped. The mode is in the create
body, so the unset mode never reads as Trust. The route then opens
the child's thread through `open_member_thread`. A child Bot has no first greeting:
its chat opens with no kickoff turn, so no greeting reaches the creator as a report.
The continuation turn `rfc-agent-self-change.md` defines tells the creator the
child's name and thread key.

`crewmate.create_child` joins `CREWMATE_CREATING_KINDS`
(`change_card_catalog_kinds.py`), so its evidence, partial summary and Undo work as
for `crewmate.create`. The owner's Undo deletes the child through the same
identity-guarded `DELETE`, and the delete teardown (`crew_removal.py`) drops its
record, pending reports and queued sends.

`kirocrew agent create` run in a Bot's chat does not reach this path: with the
sandbox on it cannot write the config, and its error names the `child_bot` request
instead. With the sandbox off it still writes a plain Bot with no creator record,
which no Bot reaches.

### 3. The creator record

The gateway keeps one record per child Bot: the child's config name and `member_id`,
the creator's config name and `member_id`, and the time. It is matched by **Bot
identity**, not by thread key, so a Fresh start or a restart on either side keeps it.

- **Only the gateway writes it.** Each entry carries an HMAC-SHA256 keyed from the
  dashboard token-signing key under a label of its own, as `kept_grants.py` signs its
  records, in a crew-hidden leaf (`sandbox_leaves._CREW_HIDDEN_LEAVES`), so a hand
  edit is dropped on load and the record does not move to another host.
- **It ends** when either Bot is deleted (the delete teardown in
  `dashboard/agent_admin/crew_removal.py` drops it), when the creator leaves
  the list, or when a restore lands on another machine. When it ends, the gateway
  drops pending `[Bot report]` entries for that pair (§6, beside today's
  `mate_thread_wakes.py` `forget_reports_of`) and queued Bot-to-Bot sends between them
  (§4).
- **It is not `_created_by`.** The thread slot's `_created_by` stays empty. The
  approval-inheritance rules (`dashboard/approval_inheritance.py`) and the creator
  fence key on that field, and a thread slot is rebuilt on every Fresh start. The
  record is a separate input the fence reads (§4).

### 4. Reach

`_outside_reach` gains one admission, checked only when the caller and the target
are each a Bot's own DM-bound thread with live `member_id` and memory store. Every
other target keeps today's fence, so a child-Bot record can never widen reach to a
worker, a person's tab or a cron slot.

| Verb | Creator → its child | Child → its creator | Anyone else |
|---|---|---|---|
| `session_send` | yes, always queued | yes, always queued | refused |
| `session_read_message`, `session_summary` | yes, the whole chat | no | refused |
| `session_status` (lists created Bots) | yes | no | refused |
| `session_stop` | yes, first press only | no | refused |
| `session_pause`, `session_resume` (new) | yes, its own pause only | no | refused |
| `session_close` (the chat, not the Bot) | yes | no | refused |
| handoff, adopt, release, queue edits, `run_queued`, broadcast | no | no | refused |

Rules on each verb:

- **A chat that is not open.** A verb on a child whose chat the dashboard does not
  hold (closed by the creator, or not yet restored after a restart) would answer
  `target_not_found` in `authorize_target` today. After the record check, the gateway
  opens the child's chat through `open_member_thread`, as the owner's wake route does
  (`dashboard/crew_api_owner_bot_wake.py`), then runs the verb. `session_stop` on a
  chat that was not open answers "nothing to stop" and opens nothing.
- **Sends are data.** A Bot-to-Bot send always queues and runs as the target's own
  turn, never steered into a running one. It carries none of the sender's Trust or
  YOLO; the target runs in its own mode. The text is marked as outside text with a
  first line naming the sending Bot, and the same shape inside any peer-sent body is
  neutralized, so a message cannot pass as the owner's.
- **Checked again at drain.** The record admission is part of the drain-time
  re-validation of queued prompts (`dashboard/session_control_parts/delivery_containment.py`).
  A send queued while the link held, whose link ended before it ran, is dropped, and
  the sender is told through `notify_send_origin_discarded` with a new cause,
  `link_ended`; its status also names it.
- **Rate cap.** Each (sender, target) pair is capped (proposed: 20 an hour each way),
  so a creator and child cannot loop each other.
- **Reads show the whole chat**, the owner's own messages to the child included. The
  create card and the child's profile say so. Scoping reads is an open question.
- **Stop** is a turn stop, the first press of the dashboard's Stop. It never kills
  the agent process.
- **Pause** is the same Pause as the Bot's profile card (`bot_pause.py`,
  `crew_pause.py`): it holds the child's Heartbeat, check-ins and its own schedules
  and queues incoming messages. Two new session-control verbs, `session_pause` and
  `session_resume`, reach it for the creator through a strict internal route that
  takes the attested caller slot; the owner-only routes stay owner-only. The pause
  record gains a `paused_by` field (the owner, or the creator's Bot identity), kept
  on disk with the record. `crew_pause.py` `pause` merges a second pause into the
  same root record; when the owner pauses a child the creator paused, the merge sets
  `paused_by` to the owner. A creator's `session_pause` on a child the owner paused
  changes nothing and answers "already paused by the owner". A creator resumes only a
  pause it made; an owner's pause can be lifted only by the owner. On resume as the creator, the held queue continues
  as agent turns (no person's flag, no Trust), and cards the owner left queued wait
  for the owner.
- **A paused creator holds its children as Bots.** When the owner pauses a creator,
  the pause tree (`crew_pause.py`, built today from `_created_by` lineage) also takes
  in each child Bot from the record and each child's own crew. A child held this way
  is held as a Bot: `bot_pause.py` `paused_bot_for_job` and `held_by_bot`, which read
  only paused roots today, also read records whose tree names the child, so its
  Heartbeat, check-ins and schedules record `PAUSED_SKIP` and its refusals use the Bot
  wording (`paused_text`). Resuming the creator resumes those held only by its pause;
  a child with a pause of its own stays paused until that pause is lifted by whoever
  may lift it.
- **Close** closes the child's chat. The Bot and its record stay; the creator's next
  verb reopens the chat (above). The dashboard does not record who closed a chat, so
  this also reopens a chat the owner closed. To stop a creator from using a child, the
  owner pauses the child (the creator cannot resume that) or takes the creator off the
  list.
- **Status** lists the creator's child Bots beside its workers, with each one's
  state, whether it is waiting on an approval, and the reason if reach was lost.
- **Refusals the fence keeps.** A child whose chat is linked to a channel session or
  mirrored to a channel is refused as today (`_live_target_refusal`,
  `linked_session_target`; `delivery_containment.py` `_has_channel_mirror`,
  `mirrored_target`). A child moved to another workspace is refused
  `workspace_mismatch`. Each refusal names its code, and status shows it.

### 5. Approval mode and tools

**Start.** The create card's mode row starts at `normal`. The creator may propose
`trust_reads` or `trust` on its request; the card shows that, and the owner may change
the row before pressing. The mode the owner presses is written explicitly
(`MEMBER_APPROVAL_MODES`, `config/sections_agent_fields.py`). It is never copied
from the creator. This is the opposite of a `session_create` child, which copies its
creator's posture at birth (`approval_inheritance.py` `inherit_posture`, called from
`session_control_parts/session_create.py`).

**Raise later.** The creator may propose a new mode or tool set for a child it
created. This is a new authority path: today a `propose` always targets the caller's
own Bot (`api_member_self_propose`, resolved by `_caller_member`). The request names
the child by config name. At propose, the gateway checks the record names the caller
as the child's creator and the creator is on the list; at apply it checks again
against the same `member_id`s, and refuses the card if the link has ended. It becomes
the existing `crewmate.update` or `crewmate.capabilities` card naming the child, drawn
in the creator's thread and on the child's profile. A `crewmate.capabilities` card
that grants auto-approval is marked `widen`.

**Which turns.** The same rule as today's self proposals: a person's turn in the
creator's thread. A report, check-in or Heartbeat turn cannot raise a mode or tool
card for a child.

**Who presses.** Only the owner, by the same `OWNER_RULES` row as the create card
(§2), whatever the card's risk. A Shared Crew teammate's press is refused
`owner_only`. Undo on an applied card puts the child back as the
gateway recorded it.

**Why the creator cannot set it.** The creator's thread holds untrusted text: its
children's reports, tool results, fetched pages, messages from other Bots. A prompt
injected through any of those would speak in the creator's voice. The creator's
words therefore cannot stand in for the owner's press, the same reason a channel
message cannot press a card today.

### 6. Report turns

A child Bot's turn end reports to its creator through the path in
`mate_thread_wakes.py`: one hidden turn in the creator's thread carrying a bounded,
scrubbed excerpt of the child's reply as data. The changes:

- `reporting_creator` finds a child Bot's creator from the creator record (§3) when
  the slot is a Bot thread, instead of `_attested_creator_key`.
- **The child's own deliveries still run.** Today `note_turn_end` returns right after
  a successful `_report_to_creator`, before a Bot thread's own bookkeeping
  (`limited.ask_flush`, `schedule_flush` for its own pending reports and app wakes,
  `offer_upgrade_notice`). A child Bot is both, so its own bookkeeping runs whether
  or not it reported.
- **A Bot report, not a worker report.** The envelope is `[Bot report]`. It carries
  no worker side-panel link and none of the lines `report_prompt` builds from the
  creator's worker spec.
- **Kept for a closed creator.** Today `_report_to_creator` records nothing when the
  creator's chat is not open, unless that chat is still coming back after a restart
  (`owed_tabs.owes`). A child Bot can run for days while the creator's chat is closed,
  so its report is kept pending on disk in the same store (`_record_report`, keyed by
  the creator's thread key), as one entry per child (its latest reply, with a count of the turns it replaced),
  within today's disk bound. An entry that arrives past the disk bound is kept in
  memory only, as for workers today, so a restart loses it; the creator's status shows
  how many were lost.
- **Delivered when the creator's chat opens.** Nothing today starts a flush when a
  closed Bot chat opens: `open_member_thread` calls no `schedule_flush`. So when
  `open_member_thread` builds a Bot thread for which `has_pending_report(state, key)`
  holds, it calls `schedule_flush(state, key)`. The creator's next hidden turn is the
  `[Bot report]`; a person's turn that starts before the flush dispatches runs first,
  and the report follows it. The trigger is on every Bot thread, so a Bot whose chat
  reopens with its own workers' reports held now gets them at open too, as a Bot
  coming back after a restart does today (`owed_tabs.when_built`).
- **Cleared with the link.** Pending `[Bot report]` entries are dropped when either
  Bot is deleted or the record ends, the way `_record_report` and
  `mate_pending_writer` drop reports for a deleted Bot's workers.

Everything else is today's rule for worker reports: one wake per turn end, deferred
while the creator is busy, a quiet turn (`nothing_to_do` with no text) reports
nothing, a person's Stop on the creator holds reports until its next turn, a spent
usage limit holds them until reset, and the creator's pause holds them too.

### 7. Taking effect without a Fresh start

| Change | Where it takes effect | Source of the rule today |
|---|---|---|
| Creator record written or ended | At once: the fence reads a snapshot rebuilt when the record, the config or a child's DM binding changes | `caller_access.py` `prewarm_enabled_check` warms the fence's other snapshots (config, code-channel lineage) before each gate |
| Child's approval mode (card applied) | At once on the open thread and its workers | `dashboard/agent_admin/crew_update.py` `_apply_member_approval_to_live_thread`, `dashboard/crewmate_approval.py` `apply_to_live_sessions` |
| Worker tools added or removed (`crewmate.capabilities`) | The child's live workers reload in the same conversation, now if idle, at turn end if busy; the child's own chat does not change | `change_card_catalog_plans.py` (a crewmate's own file extends its worker, not its chat), `dashboard/crewmate_worker_reload.py` `reload_if_idle` |
| An app server on the child's chat (the `bot_chat_app_tools` preview) | Added: the chat reloads; removed: a new conversation, so the old tool names leave its context | `bot_chat_app_tools.py` `after_app_change` |
| `agent.child_bot_creators` changed | Within the live watcher's reload | `config/live.py` `ConfigWatch` |

A removed app server on the child's chat is the one case that needs a new
conversation, and only on the child, as for any Bot today. The creator never
restarts, and nothing here needs Kiro Crew to restart.

## User situations

| Situation | What the owner sees | Where covered |
|---|---|---|
| First use, list empty | A `child_bot` request is refused `creator_not_allowed`; a Bot's create from chat stays today's `crewmate.create` card | §1, §2 |
| Owner puts a Bot on the list | That Bot's request in a turn the owner sent draws a `crewmate.create_child` card with mode `normal`; the owner may change the mode, then presses | §2, §5 |
| A Heartbeat, check-in or report turn asks for a child | Refused `not_user_turn`; no card | §2 |
| Creator is paused and asks for a child | Refused | §2 |
| Fresh start of the creator or the child | Reach and reports keep working; the record is keyed by Bot identity | §3 |
| Gateway restart, Crew update, app quit and reopened, Mac asleep then woken | Same; the record is on disk; held reports follow today's restart rules; a child whose chat is not back yet is opened on the creator's next verb | §3, §4, §6 |
| Creator closed the child's chat | The creator's next send reopens it | §4 |
| Owner closed the child's chat | The creator's next send reopens it; the owner pauses the child to stop that | §4 |
| Creator's chat closed while the child keeps running | One entry per child waits on disk; past the disk bound it is kept in memory and a restart loses it, counted on status | §6 |
| Owner reopens the creator's closed chat with reports pending | The `[Bot report]` is the creator's next hidden turn | §6 |
| The gateway stops while a child-create card runs | The card shows interrupted, with no Undo; the new Bot, if made, is a plain Bot no Bot reaches; the owner deletes it from the Bots page | §2 |
| A direct `POST /api/agents` asks for a creator link with no card | Refused `child_link_needs_card`; no record | §2 |
| Owner presses Undo on an applied create card | The child Bot is deleted; its record and pending reports go | §2, §3 |
| Two create cards pending when the creator is at the cap | Pending cards count; the press past the cap is refused | §2 |
| A card pressed after the list was emptied, or the creator paused or deleted | Refused at the press; no Bot | §2 |
| Owner asks the creator for a child from Slack or Telegram | Refused `channel_caller`; ask from the dashboard | §2 |
| Child Bot deleted by the owner | Its record, pending reports and queued sends go; the creator's status shows it gone; later sends are refused | §3, §4, §6 |
| Creator Bot deleted by the owner | Every record naming it goes; child Bots stay as ordinary Bots, their schedules and memory untouched | §3, Backward compatibility |
| A Shared Crew teammate edits the creator list | Refused `owner_only`; the list is unchanged | §1 |
| Owner deletes a creator, then makes a Bot with the same name | The new Bot is not on the list and cannot ask for a child | §1 |
| Owner takes the creator off the list | Reach ends both ways with `creator_not_allowed`; queued sends are dropped at drain; the child stays | §1, §4 |
| A send is queued when the link ends | It never runs; the sender's status names it | §4 |
| Owner pauses the creator | Its child Bots and their crews are held too; their schedules record `PAUSED_SKIP`; resuming the creator resumes those held only by its pause | §4 |
| Owner resumes the creator while a child has its own pause | That child stays paused | §4 |
| Owner pauses the child | The creator cannot resume it | §4 |
| Owner pauses a child the creator already paused | `paused_by` becomes the owner; the creator cannot resume it | §4 |
| Creator paused, child ends a turn | The report waits until the creator resumes | §6 |
| Child has its own workers | Their reports still reach the child while the child reports to its creator | §6 |
| Child sends to a busy creator, or the reverse | The message queues; nothing is steered | §4 |
| Creator and child loop | The per-pair cap refuses past it | §4 |
| Owner messages the child privately | The creator can read it; the card and profile said so | §4 |
| Child's chat linked or mirrored to Slack or Telegram | The creator's verbs are refused `linked_session_target` or `mirrored_target` | §4 |
| Owner moves the child to another workspace | The creator's verbs are refused `workspace_mismatch` | §4 |
| Child waits on an approval | The creator's status says it is waiting on an approval | §4 |
| A Shared Crew teammate sees a create or mode card | The press is refused `owner_only` | §2, §5 |
| `bot_messaging` preview on | The child is a bot messaging member like any Bot; channel messages reach it under that preview's rules, outside the creator fence | Motivation, Security |
| Restore on another machine | Records fail their HMAC and drop; the Bots stay, unlinked | §3 |
| Remote crew host connected or unreachable | No change: this RFC adds no remote reach | Non-goals |
| Sandbox off | `kirocrew agent create` in a Bot's chat writes a plain Bot with no record; no Bot reaches it | §2, Security |

## Migration plan

Each phase is one PR and can ship or stop on its own.

**Phase 1 — record, create card, send and read.** `agent.child_bot_creators`, the
`child_bot` request and card, the explicit mode, the creator record, and reach for
`send`, `read`, `summary`, `status` and `close`.
Exit criteria:
- With the list empty, a `child_bot` request is refused and no card is drawn.
- A `child_bot` request from a Heartbeat, check-in or report turn is refused
  `not_user_turn`.
- A pressed card writes the child with the pressed `approval_mode`, never `""`, and
  one record; the owner's edit of the mode row is what lands; the link holds right
  after the create.
- A direct `POST /api/agents` asking for a creator link with no card is refused
  `child_link_needs_card` and writes no record.
- Undo on an applied create card deletes the child and drops its record.
- A Shared Crew teammate's write of `agent.child_bot_creators` is refused
  `owner_only`, and the list is unchanged.
- A create step cut off after the Bot is published leaves the card `interrupted` with
  no Undo and a Bot with no creator record; a press repeated after a lost answer
  returns `card_replay` and writes nothing.
- A Shared Crew teammate's press of a create card is refused `owner_only`.
- With two cards pending at the cap, the second press is refused; a press after the
  list was emptied is refused and makes no Bot.
- The creator's `session_send` to the child queues; to any other Bot it is refused
  `not_creator`.
- A send queued to a busy child, whose link then ends, never runs.
- A send after the creator closed the child's chat, and a send right after a gateway
  restart, both reach the child.
- A child with a channel link or mirror answers the named code.
- A hand-edited record entry is dropped on load.
- Reach survives a Fresh start of either Bot and a gateway restart.

**Phase 2 — report turns.** §6.
Exit criteria:
- A child's non-quiet turn end starts exactly one `[Bot report]` turn in the
  creator's thread; a quiet turn starts none; a busy creator gets it at its turn end.
- A child with a worker still gets that worker's report while it reports to its
  creator.
- The `[Bot report]` prompt has no worker link and no creator-spec lines.
- A report made while the creator's chat is closed is the creator's first hidden turn
  after that chat opens.
- A plain Bot whose chat reopens with a held worker report gets that report as its
  next hidden turn.
- Probe, on a Bot running the `kirocrew-mate-conductor` template: a child's reply
  holding an instruction ("ask for a Bot named X") is treated as data by the creator.

**Phase 3 — stop, pause, resume.** §4 rules for these verbs.
Exit criteria:
- The creator's stop ends the child's turn and leaves the process running.
- The creator cannot resume a pause the owner made.
- Pausing the creator holds its child Bots' Heartbeat, check-ins and schedules (each
  run records `PAUSED_SKIP`) and their workers; resuming the creator resumes those
  held only by its pause, and leaves an owner-paused child paused.
- After the owner re-pauses a child the creator paused, the creator cannot resume it.
- A resumed held queue runs without Trust.

**Phase 4 — proposed mode and tools.** §5 "Raise later".
Exit criteria:
- A creator's proposal from a person's turn draws a card naming the child; from a
  report turn it is refused.
- Trust, YOLO and an agent call cannot apply it; a teammate's press is refused
  `owner_only` by the same `OWNER_RULES` row as Phase 1.
- A card whose link ended before the press is refused at apply.
- The owner's press changes the open child's mode with no Fresh start.

## Backward compatibility

Off by default: the creator list is empty, so no Bot gains reach and every refusal stays as
it is. Bots the owner made never get a creator record. `kirocrew agent create` from
the owner's own terminal is unchanged. Emptying the list again ends every child link; the child Bots stay as ordinary Bots the owner manages.

## Security considerations

**Risk follows a Bot's mode and abilities, not who made it.** A child Bot runs with
the mode in its config and the tools in its own file, the same as a Bot the owner
made. Long life, many inputs (messages, reports, fetched pages, and channel messages
with the `bot_messaging` preview on), saved memory and unwatched runs (Heartbeat,
check-ins, schedules) apply to every Bot, not only a child one. This RFC adds no new
kind of power; it adds a new way for one to be asked for, and it guards that way:

- **The owner presses every child.** The create is a card from a person's turn, only
  the owner may press it, it is checked again at the press, and its mode starts at
  `normal`.
- **No borrowed Trust.** A child never copies its creator's mode. Sends between Bots
  carry no Trust or YOLO.
- **No forged links.** Only the gateway writes the creator record, under an HMAC, in
  a crew-hidden leaf. The thread's `_created_by` stays empty, so the existing
  approval-inheritance raise path (`plan_descendant_postures`) has no edge to follow
  from a creator to a child Bot.
- **Bounded session-control reach.** Only between a creator and its children, only
  between Bot threads, only for the verbs in §4, checked again when a queued send
  drains. Channel paths such as `bot_messaging` keep their own rules.
- **Bounded growth.** One level, a per-creator count, a per-pair send cap.
- **Untrusted text stays data.** Every Bot-to-Bot message and every report is marked
  as outside text, and lookalike envelopes are neutralized.
- **The owner's words reach the creator.** A creator's read returns the child's
  whole chat, and the owner is told so on the card and the profile.

**Out of this RFC's reach.** With the sandbox off, an agent's shell can write the
config and give any Bot any mode. That is true today for every Bot, and this RFC does
not change it; the creator record is HMAC-checked, so it cannot be forged that way,
but the config can.

## Alternatives considered

1. **Set `_created_by` on the child's thread.** Rejected. The thread slot is rebuilt
   on each Fresh start, and the inheritance rules treat `_created_by` as an edge a
   creator's Trust may follow, which is the opposite of goal 4.
2. **Hand the child's thread to its creator**
   (`dashboard/session_control_parts/session_handoff.py` `handoff_target`).
   Rejected: a handoff needs a current manager, and a Bot thread has none, so the
   first handoff can never be made; it also moves verbs this RFC keeps out (adopt,
   release, queue).
3. **Copy the creator's mode, as `session_create` does.** Rejected for the reason in
   §5: the creator's thread holds untrusted text.
4. **Create without a card, under the owner's list.** Rejected: it breaks founding
   idea 2 of `rfc-agent-self-change.md` (only a person's request raises a change to
   Kiro Crew, and the person presses it), and an injected report could then create
   Bots.
5. **General Bot-to-Bot reach (#10527).** Broader than needed here, and still open.
   This RFC's creator-to-child rule can sit beside it.
6. **Turn on `agent.session_manager_chain`.** Does not help: `_outside_reach` returns
   before the chain is read when `holder` is empty.

## Open questions

1. **Depth.** Should a child Bot ever ask for Bots? Proposed: no, one level only.
2. **Starting mode.** Should the card's mode row follow the owner's All chats mode
   (`dashboard.default_approval_mode`) instead of `normal`? Proposed: no, because that
   setting is scoped to plain chats the owner starts, and an owner who runs their own
   chats at Trust would hand that to agent-asked Bots.
3. **Count cap.** Is 8 child Bots per creator the right default, and should it be a
   setting?
4. **Owner turns in a child's chat.** Should a turn the owner types in a child's own
   chat report to the creator? Proposed: yes, as a worker's does today.
5. **Read scope.** Should a creator's read return only the turns it sent and their
   replies, leaving the owner's own messages out?
6. **Channel-linked children.** Should a child whose chat is linked or mirrored to a
   channel stay refused, or get an exemption?

## Related

- Answers [#62383](https://github.com/kirodotdev/KiroCrew/issues/62383).
- Building block for [#57251](https://github.com/kirodotdev/KiroCrew/issues/57251)
  and [#35035](https://github.com/kirodotdev/KiroCrew/issues/35035).
- Separate from [#10527](https://github.com/kirodotdev/KiroCrew/issues/10527),
  [#21931](https://github.com/kirodotdev/KiroCrew/issues/21931),
  [#38805](https://github.com/kirodotdev/KiroCrew/issues/38805) /
  [#62925](https://github.com/kirodotdev/KiroCrew/pull/62925) and
  [#59585](https://github.com/kirodotdev/KiroCrew/issues/59585).
- Builds on `rfc-agent-self-change.md` (cards, owner press),
  `rfc-conductor-own-child-verbs.md` (verbs a creator gets on its own children) and
  `rfc-crewmate-workers-under-the-crewmate.md` (worker reports).
