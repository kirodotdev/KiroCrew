---
title: Suggested jobs -- a Bot offers the jobs a message implies on one card, and the owner ticks the ones to keep
summary: "Nothing built; it changes no code. Acceptance requested from a maintainer; the status flips to `accepted` when one records it here. No issue was filed. Verified at `ccc2391ddd`: `propose_change` answers only a turn the person sent, and no agent is told to offer a job for something the owner mentions; a Bot's own goal and check-ins cards already offer jobs unasked, from any turn in its thread (`OWN_GOAL_PROPOSALS` in `dashboard/handlers/member_self.py`); a `schedule.create` card holds one job and binds it to no Bot. Proposes a `schedule.suggest` card that the gateway raises from `suggest-job` tag lines at the end of the owner's own reply turn, with up to five one-time jobs and every row unticked until the owner ticks it and presses Add, saved through the `schedule.create` path and its Undo, and `dashboard.suggest_jobs` (on by default) to turn it off."
status: draft
author: jingchaodev
created: 2026-12-24
last-audited: 2026-12-24
audited-at: ccc2391ddd
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Suggested jobs

- Status: draft. Nothing built. Acceptance requested from a maintainer.
- Implementation: not started. Two pull requests follow acceptance (section 8).
- Code read at `ccc2391ddd`.

## Summary

When the owner writes something that implies a later check or reminder ("the design
review is Friday 10:00", "tell me when this PR merges", a trip, a price to watch), the
Bot may end its reply with up to five job suggestions. The dashboard shows them on one
card, one checkbox per job, none ticked. Nothing is saved until the owner ticks a job
and presses **Add**, which saves the ticked jobs through the `schedule.create` path,
with its checks and its Undo. If the owner keeps talking, the card closes and saves
nothing. **Dismiss** also saves nothing, and the kinds of job on a dismissed card are
not offered again in that chat.

Every suggested job runs once. A repeating watch is not offered, because a cron job
has no end today (section 3).

The Bot writes the suggestions as tag lines at the end of the reply it is already
writing, so an offer costs no extra model call. A setting turns the feature off. With
it off, a Bot behaves as it does on main.

## 1. Current state on main

- A `schedule.create` card carries `name`, `message`, and one of `cron_expr` or `at`,
  plus `timezone` (`KINDS` in `src/kiro_crew/change_card_catalog_kinds.py`). Its apply
  is one `POST /api/crons` (`build_preview` in
  `src/kiro_crew/change_card_catalog_plans.py`), and its Undo deletes that job by
  compare-and-delete (the change-card section of
  `docs/system-specs/modules/crew-mode.md`). A card with `at` makes a job that runs
  once. A run that succeeds deletes it; a run that fails leaves it paused on the
  Schedule page (`auto_pause_failed_one_shot` in
  `src/kiro_crew/cron_service/execution.py`). The card carries no script, command, channel,
  agent or Bot field. So a job it makes binds to no Bot, and a card raised in a Bot's
  own thread makes a job that shows on no Bot's Schedules tab (`wakesCrew` in
  `docs/system-specs/modules/learn-cron-dashboard.md`).
- `crew-mode.md` says a change to Kiro Crew that the user asked for is preferably
  offered as a change card. It needs no explicit ask for most kinds: `propose_change`
  answers a turn the person sent from the dashboard (`_resolve_agent_caller` in
  `src/kiro_crew/dashboard/handlers/guide.py` refuses a sub-agent, a scheduled run, a
  channel turn and, for `cards.propose`, a turn the person did not send), and only a
  denied-command, approval or secret change needs the user's exact ask. No agent is
  told to offer a job the user did not ask for.
- A Bot already raises some cards unasked, for its own goal. Any turn in its own
  thread, not only one the owner sent, may raise its `goal`, `key_results` and
  `check_ins` cards through `member.propose_self` (`OWN_GOAL_PROPOSALS` in
  `src/kiro_crew/dashboard/handlers/member_self.py`, `REQ_OWN_GOAL_TURN` in
  `guide.py`; a channel turn is refused). After milestones are confirmed, the Bot is
  told to "offer the reminders with set_check_ins" and "let the card decide"
  (`goal_setup.milestones_offer_tools` in `src/kiro_crew/crewmate_prompts.json`). An
  applied check-ins card writes the check-ins as cron jobs (`sync_schedule` in
  `src/kiro_crew/dashboard/goal_reminder.py`), and a `crewmate.goal` card carries a
  Heartbeat box that is ticked by default (`_goal_heartbeat_offer` in
  `change_card_catalog_plans.py`). These cards cover the Bot's own goal rhythm only.
  No card offers a job for something the owner mentions, such as a meeting, a trip or
  a pull request.
- Other offers of a schedule are in words. Once its goal is clear, a Bot "may offer a
  schedule, and sets one up only after the user agrees"
  ([rfc-crewmates-launch.md](rfc-crewmates-launch.md), the 2026-10-10 amendment). A
  saved goal offers the Heartbeat in plain words
  ([2026-10-29](../decisions/2026-10-29-a-saved-goal-offers-the-heartbeat-in-plain-words.md)).
- A reply can already carry a control tag that costs no model turn: the note chip's
  `<!-- option-action:note=<label> -->` ([rfc-agent-offered-note-chip.md](rfc-agent-offered-note-chip.md)).
  The backend reads tag lines with `_is_string_tag_line` and `_is_string_tag_partial`
  (`_STRING_TAG_FAMILIES` and `_STRING_TAG_OPENER` in `src/kiro_crew/constants.py`).
  The dashboard reads them with `isStringTagLine`
  (`website/src/app-sdk/protocol/keepVisibleMarker.ts`) and with `findTags`
  (`website/src/app-sdk/protocol/optionActionTag.ts`, which `stripOptionActionTag`
  uses for display and search). Every channel strips them from its copy of a reply.
  At most 8 tag lines are read at a reply's tail (`_STRING_TAG_MAX_LINES`).
- One card can list rows the person ticks: `memory.send` shows one ticked row per
  memory, and its only editable field is the unticked list
  (`FIELD_SKIP` in `src/kiro_crew/change_card_memory_send.py`).
- A card's outcome reaches the proposing chat's next turn as a
  `[CHANGE CARD RESULTS]` block, which starts no turn (`render_change_card_results` in
  `src/kiro_crew/context_blocks.py`). In a Bot's thread an apply, decline or undo also
  queues one `[User action]` line (`src/kiro_crew/dashboard/mate_user_actions.py`),
  except the outcomes a kind keeps silent (`_GOAL_SILENT_OUTCOMES`,
  `_MILESTONES_SILENT_OUTCOMES`).
- On a Bot's Profile card, the Schedules tab has a **Proactive** section with the
  Heartbeat, the goal check-ins and the patrol row (`CrewProfilePanel.tsx` in
  `website/src/pages/members/`, decided in
  [2026-12-02](../decisions/2026-12-02-a-bots-heartbeat-and-check-ins-sit-in-one-proactive-section-on-schedules.md)).
- Each turn's message carries the reply-format guidance (`interactive_guidance` in
  `src/kiro_crew/context_assembly/turn.py`): the `[OPTIONS:]` rule ("as the very last
  line -- exactly once, nothing after it") and, on a turn a person sent, the
  `suggest_followup` line (`user_origin_gate_admits` in
  `src/kiro_crew/directive_origin.py`). `build_message`
  (`src/kiro_crew/context_assembly/turn_message.py`) sends that block once per engine
  conversation on the harnesses in `ACP_BACKENDS_COMPACTION_REPORTED` (`kiro`, `kas`,
  `codex`, `claude`) and again when it changes; other harnesses get it on every message.

## 2. Problem

A person who mentions a meeting, a trip or a pull request they are waiting on gets no
offer of a job for it. They must ask for each reminder or check in words, and then
confirm a card. No agent is told to offer one, and no card holds several jobs to
choose from: a `schedule.create` card holds one job, and a Bot's own check-ins cards
hold only its goal's check-ins. Other agent products now offer this. Hermes Agent
v1.1.0 (2026-12-23, "Reminders you choose") offers the jobs a message implies on one
card, one checkbox each. Grok Bot's docs show a "Suggested routine" card with Add and
Dismiss.

## 3. Goals and non-goals

Goals:

- One card per turn, at most, with the jobs the Bot would set up, each one ticked by
  the owner before it is saved.
- The jobs save through the `schedule.create` path, with its checks and its Undo.
- No model call that would not run anyway: the offer rides the reply.
- One setting that turns it off, and with it off, the behaviour of main.

Non-goals:

- Repeating jobs. Every suggested job runs once. A repeating job on the
  `schedule.create` path has no end, so a watch would keep spending one model turn
  per run after the event it watched, until the owner removed it. A pull request is
  better watched by the turn-free monitor (section 11).
- Jobs that run a script or a command, or post to a channel (Slack, Telegram and the
  others). Such a job keeps its own path and its own card (section 4.4).
- Suggestions from repeated work or from history. A suggestion answers the message the
  owner just sent.
- Suggestions in a turn no person sent: a schedule, a Heartbeat, a loop wake, a
  `session_send`, a sub-agent result or a channel message.
- Edits of a row on the card. The owner edits a saved job on the Schedule page.
- Any change to `schedule.create` itself, to `cron_add`, to a Bot's own goal cards, or
  to how an asked-for schedule is made.

## 4. Design

### 4.1 The card

A new kind, `schedule.suggest`, sits beside `schedule.create`. It holds one to five
rows. Each row shows:

- the job's kind: **Reminder** (runs once, before something the owner named) or
  **Follow-up** (runs once, after it);
- its name;
- when it runs, drawn like a one-time `schedule.create` card's (`ScheduleBody` and
  `fmtOneShot` in `website/src/cards/`);
- its prompt, the text the job runs, in full.

Every row starts unticked. **Add** stays disabled until one row is ticked. **Dismiss**
closes the card. The card's title and labels are fixed copy; only the rows carry text
the Bot wrote. The ticks are the card's only editable field (`pick`, the row numbers
ticked), so a tick is a re-preview at a new revision, as an untick is on `memory.send`.

### 4.2 When a Bot may offer

The gateway reads a reply for suggestions only when all of these hold:

1. The setting is on (section 4.6).
2. The chat is the owner's plain dashboard chat or a Bot's own thread
   (`crew_mode.slot_is_mate_thread`), and its agent takes Kiro Crew's context
   (`_agent_includes_crew_context`). Not a conductor-mode chat or one of its workers
   (`crew_mode.slot_in_crew_tree`), not a Bot's worker
   (`members.is_crewmate_worker_session`), not an app's chat
   (`deny_override.slot_is_apps`), not a scheduled run's tab
   (`session_control.UNATTENDED_SLOT_PREFIXES`, or a tab linked to a `cron:` session),
   and not a chat born in or bound to a channel.
3. The turn is the machine owner's own dashboard turn with no channel text and no
   other person's text in it (`deny_override.turn_is_owners`, and
   `_turn_foreign_steered` unset). A schedule, a Heartbeat, a check-in, a loop or
   nudge wake, a `session_send`, a sub-agent's result, an app's message and a
   teammate's turn are not.
4. The turn is not one the
   [2026-12-17](../decisions/2026-12-17-a-bots-job-turn-asks-nobody.md) entry makes ask
   nobody (`background_tasks.wake_asks_nobody`: a background job's turn in a Bot's
   chat, or a typed turn that reads one).
5. The turn ended normally: not stopped, failed or replaced by a recovery turn.
6. No message from the owner waits in the chat's queue
   (`_has_user_queued_followup` in `dashboard/chat_turn/steer_queue.py`). A waiting
   message means the owner kept talking. A steer the owner typed into the running turn
   is part of that turn, so it does not stop the offer.
7. The stored reply row holds no `[OPTIONS:]` marker (`OPTIONS_RE_LINE` in
   `src/kiro_crew/constants.py`). A reply that offers choices and jobs both raises no
   card (section 4.3).

This is narrower than the gate of a Bot's own goal cards (section 1), which admits any
turn in the Bot's thread.

The guidance line (section 4.3) is added to a turn that passes tests 1 to 4, beside
the `suggest_followup` line, unless every kind is dismissed in the chat (section 4.5).
On main the reply-format block already changes between a person's turn and any other
turn, because that line follows the turn's origin. So the new line changes the block
only between the owner's turn and a teammate's, between a typed turn that reads a
background job's turn and one that does not (test 4), when the setting changes, and
when a kind is dismissed. That matters on the harnesses that get the block once per
conversation, which send it again when it changes. Tests 2 to 7 run at turn end, so a
tag in any other reply raises nothing. The tag lines are stripped either way.

### 4.3 How the Bot offers: a reply tag

The Bot ends its reply with one tag line per job, and that reply has no `[OPTIONS:]`
line:

```
<!-- suggest-job:reminder|2026-12-26T09:45|America/Los_Angeles|Design review prep|Remind me the design review starts at 10:00 and link its doc. -->
```

The fields are `KIND|WHEN|ZONE|NAME|PROMPT`. `KIND` is `reminder` or `follow_up`.
`WHEN` is a local ISO-8601 date-time, the `at` of a one-time `schedule.create`. `ZONE`
is an IANA zone or empty. `NAME` holds no `|`, and `PROMPT` comes last, so it may hold
one. The line keeps the shared tag grammar: a tail-anchored comment line, no `>` in
it, at most 256 characters after the colon. A kind, a time of up to 19 characters, a
zone of up to 32 (the longest IANA name), a name of 40, a prompt of 140, the four
separators and the space before `-->` take at most 245 of them. The tail read stops at
the first line that is not a tag, so a line over the bound raises nothing and keeps the
tag lines above it as plain text; the field limits keep a row 11 characters under the
bound. Five rows leave room under the cap of 8 tag
lines for the note chip's line and the keep-visible marker.

A reply that offers jobs has no `[OPTIONS:]` line. So the `[OPTIONS:]` rule ("the very
last line ... nothing after it") stays as it is on main, in the per-turn guidance and
in the dashboard's critical rules, which are fixed per session
(`_critical_rules_for` in `context_assembly/output_contract.py`) and so could not
follow the setting. It also means no option chip sits beside the card: a chip sends a
message, and a message would close the card.

A reply that breaks the guidance and carries both raises no card (test 7). One limit
stays: tag lines written above an `[OPTIONS:]` line are not at the tail, so they are
not tags, and every linked channel, Slack included, shows them as text. Main shows any
control tag written there the same way. Both linked legs strip tags at the row's tail
(`_mirror_row_text` in `dashboard/chat_turn/turn_reply_seams.py`) before they split off
the options line: `extract_options` in `dashboard/chat_turn/turn_spec_hooks.py` for a
chat linked to Slack, and `channel_egress_parts` in `src/kiro_crew/messaging/egress.py`
for the other channels.

`suggest-job` joins every tag reader named in section 1: `_STRING_TAG_FAMILIES`,
`_is_string_tag_partial` and its opener on the backend, so a line still streaming is
held back too, and `isStringTagLine` and `findTags` in the dashboard. So the dashboard
draws nothing for the lines, search and copy leave them out, and every channel strips
them, as it strips `option-action`.

When the turn ends, the gateway reads the tag lines at the tail of the newest reply
row of the turn as it is stored (`_turn_reply_rows` in
`dashboard/chat_turn/turn_reply_seams.py`), from the turn-ending path in
`dashboard/chat_turn/turn_ending.py`. It does not read `_turn_full_reply_text`, which
returns the mirror copy after `_mirror_row_text` has stripped the control tags. If
tests 1 to 7 pass, it
raises one `schedule.suggest` card in the chat through `propose_in_slot`
(`dashboard/handlers/change_cards_propose.py`), the path a typed `/mcp add` already
uses with no agent request. The card's row lands after the reply.

The Bot learns it may do this from one line in the reply-format guidance, beside the
`suggest_followup` line:

> (Suggested jobs: if the user names a later time (a meeting, a deadline, a trip, a pull request to check on) and asked for no schedule, you may offer up to 5 one-time jobs. Give that reply no [OPTIONS:] line, and end it with one line per job: `<!-- suggest-job:KIND|WHEN|ZONE|NAME|PROMPT -->`. KIND: reminder (before that time) or follow_up (after it). WHEN: a local time like 2026-12-26T09:45. ZONE: an IANA zone or empty. NAME: at most 40 characters, no |. PROMPT: the job's task, at most 140 characters. No > anywhere. Skip a job this chat already has. Nothing is saved until the user ticks a job and presses Add.)

Without the backticks, the line is 614 characters, about 154 tokens; the
`suggest_followup` line is 330. When one kind was dismissed in the chat, the line ends
with "Not in this chat: <kind>."

`propose_change` refuses `schedule.suggest` with a code that names the tag, and
`list_kinds` leaves it out, as it leaves out the kinds only the gateway raises. So
there is one way to offer, and every gate above sits on it.

### 4.4 What Add saves, and Undo

When the gateway raises the card, it checks each row and drops a row that fails:

- the row as a one-time `schedule.create` proposal passes `validate_params` for that
  kind, and `check_param_text`, which refuses a credential-shaped value;
- its time is still ahead (`one_shot_context`, the check that refuses `at_in_past`);
- its kind was not dismissed in this chat (section 4.5);
- it is not an exact copy of a job the owner already has: the same Bot binding, the
  same time and the same prompt;
- it is not a copy of an earlier row on the same card.

Rows past the fifth are dropped. If no row is left, no card is raised and nothing is
said: silence is the cheaper failure for an offer nobody asked for. Dropped rows are
named in the card's summary, and every close keeps those names in it, so the
`[CHANGE CARD RESULTS]` block that reports the card's end names them.

**Add** runs one `POST /api/crons` step per ticked row. Each body is the one-time body
`schedule.create` builds for that row. One thing is added, and only in a Bot's own
thread: the gateway binds the job to that Bot (`agent` and `member_id`), as the
schedule step of a `crewmate.create` card binds its job (`_create_schedule_step`). The
job then runs as the Bot and shows on the Bot's Schedules tab, as a job the Bot makes
with `cron_add` does. In a plain chat the job is exactly what a one-time
`schedule.create` card raised there makes.

The binding never comes from the tag. The route and its checks are the same. Each step
records the job's id. A row whose time passed while the card waited cannot be ticked,
and **Add** saves the other ticked rows. Each saved job runs once, and is deleted or
left paused as any one-time job is (section 1).

**Undo** removes each job the card saved with the compare-and-delete a
`schedule.create` Undo uses (`remove_job_if_async`). A job edited in another tab since
**Add** no longer matches, so it is kept, and the Undo says which.

Some jobs cannot be a row, because the tag has no field for them: a job that runs a
script or a command, posts to a channel, or repeats. The Bot can say in words that it
could set one up, such as a watch on a pull request with the turn-free monitor
(`monitor_watch`). If the owner says yes, the Bot uses the path an asked-for job takes
today, with its own review.

### 4.5 Typing on, Dismiss, expiry

- **The owner keeps talking.** When the owner sends the chat another message (sent
  now or queued), edits one, regenerates or rewinds, every open `schedule.suggest` card
  in the chat closes as `expired` with the summary "closed when you wrote again" and
  saves nothing. This happens before the next turn's context is built, so its
  `[CHANGE CARD RESULTS]` block reports the close.
- **Dismiss** is the card's decline. The card becomes `cancelled` and saves nothing,
  and the kinds of its rows join the chat's dismissed kinds. That list is kept with the
  chat's own metadata, so it holds after a restart, and later rows of those kinds are
  dropped in that chat (section 4.4). A dismissed kind does not come back in that
  chat. Once both kinds are dismissed, the chat gets no guidance line at all, so it
  costs nothing more. In a Bot's single thread that lasts for the Bot's life; the owner
  can still ask the Bot for any job in words. Open question 8 asks whether a later
  phase adds a way back.
- **Expiry.** An unanswered card expires after 24 hours, as every card does
  (`CARD_TTL_SECONDS`).

No outcome of this kind starts a `[User action]` turn in a Bot's thread: added,
partly added, dismissed, closed and undone all stay silent, as a goal card's apply
does. The Bot hears each at its next turn through the `[CHANGE CARD RESULTS]` block.
An open `schedule.suggest` card does not count as an open card for that block's
"still unanswered" line, because that line asks for a `get_change_status` call. A
chat holds at most one open suggestion card, because the owner's next turn closes it.

### 4.6 The setting

`dashboard.suggest_jobs`, a boolean, on by default. It is a switch in Settings, Chat:
**Suggest scheduled jobs**, "Your Bots and chats may offer jobs on one card when you
mention a time. Nothing is saved until you tick a job and press Add." It is read from
the live config on each turn and again at turn end, so turning it off works from the
next turn. It joins `_CANNOT_WIDEN_SETTINGS`, because no value lets an agent do
anything without a person's click, and a `setting.change` card can turn it off when
the owner asks "stop suggesting jobs".

With it off, the built turn message is byte-identical to main's, a reply's tag lines
raise nothing, and no suggestion card or Proactive row appears. The switch is the only
new thing on screen. A card raised before the switch-off can still be answered, and
closes as usual.

### 4.7 Open suggestions in the Proactive section

On a Bot's Profile card, the Schedules tab's **Proactive** section gets one more row,
after the patrol row, while a `schedule.suggest` card in that Bot's own thread is open:
"Suggested jobs" with the count of rows and **Open**, which opens the Bot's chat at the
card. The row reads the thread's open cards from `GET /api/cards/pending?slot=`. The
owner decides on the card only, so the two places cannot disagree. The row is for an
owner who left the chat before answering: the Profile card is where they look to see
what the Bot will do without them, and an open offer is a job that waits on one
press. A plain chat has no Profile card and gets nothing beyond its card.

### 4.8 Harness parity

The guidance line rides the turn's message, and the tags ride the reply's text. The
gateway reads them in the dashboard's turn-ending path, which every harness's
dashboard turn goes through. So every harness in `ACP_BACKENDS_KNOWN` that runs a
dashboard chat can offer, and none needs a Kiro Crew MCP server for it.

| Turn | Gets the line | A tag raises a card |
|---|---|---|
| The owner's turn in a plain chat or a Bot's thread, on any harness | yes | yes |
| An agent with `includeCrewContext: false` | no, as for every dashboard nudge | no (test 2) |
| A schedule, Heartbeat, wake, `session_send`, sub-agent result, app or channel turn | no | no |
| A conductor-mode chat, a worker, a scheduled run's tab | no | no |

On the four harnesses that receive the reply-format block once per conversation, a
later turn may still hold the line in the engine's history. Tests 2 to 7 at turn end
cover that, and the tag is stripped.

### 4.9 Languages

Every string the owner reads is a catalog key in the dashboard's thirteen languages:
the kind label, the row kinds, **Add**, **Dismiss**, the press note, the result line,
the Proactive row and the setting's label and description. Times go through the
`src/i18n/format.ts` seam that the `schedule.create` card uses. A row's name and
prompt are shown as the Bot wrote them, in the language it replies in. The guidance
line and the `[CHANGE CARD RESULTS]` summaries are agent-facing and stay English, as
all agent-facing text does.

### 4.10 Cost

- To decide and to offer: no model call. The Bot decides in the reply it is writing,
  and the gateway reads the tags with string checks.
- The line: 614 characters on each built message where it applies, zero with the
  setting off or with both kinds dismissed in the chat. On `kiro`, `kas`, `codex` and `claude` the block goes out once per
  conversation and again when it changes; elsewhere on every message.
- An offer: about 50 output tokens per row, only when the Bot offers.
- Dismiss, typing on, expiry, Add and Undo: no turn.
- After **Add**: each saved job runs once, one model turn, as any one-time job does.

## 5. The five rules

| Rule | Where it holds | Test in the code PR |
|---|---|---|
| 1. With the setting off, a Bot behaves exactly as on main. | 4.6: no line, no card, no Proactive row. | The built message of a turn is byte-identical to main's with the setting off, and a reply with tags raises no card. |
| 2. Nothing is saved without the owner's tick and Add. Dismissing or typing on saves nothing. | 4.1, 4.4, 4.5: rows start unticked, Add needs a tick, and only Add runs `POST /api/crons`. As on every card, a press counts only from a person who passes the owner gate. | Dismiss and typing on make no `POST /api/crons`. Add with two of three rows ticked makes two jobs. |
| 3. Only a turn a person sent; never a cron, worker, sub-agent or channel turn; at most one card per turn; a dismissed kind is not offered again in that chat. | 4.2 tests 1 to 7; one read per turn end; 4.5 dismissed kinds. | Each listed turn kind raises nothing. More than five rows give one card of five. A dismissed kind's rows are dropped, also after a restart. |
| 4. A ticked job saves through the `schedule.create` path, with its Undo and its checks. A job that runs a script or posts somewhere keeps its own card. | 4.4: the same body, route and compare-and-delete; no tag field for a script, command, channel or repeat. | Each saved job equals what a one-time `schedule.create` card with that row saves, plus the binding in a Bot's thread. Undo removes them, and keeps one edited since. |
| 5. A suggestion costs no extra model call until a job is saved. | 4.3, 4.5, 4.10: a reply tag, not a tool; no outcome starts a turn. | A turn whose reply offers jobs sends the harness as many requests as the same turn without the tags. No outcome starts a turn in a Bot's thread. |

## 6. Nearby cases

| Case | Answer |
|---|---|
| A message with two dates | One card with a row for each job, five at most across both. Never two cards in one turn. |
| The owner edits the message | The edit starts a new turn, so the open card closes and saves nothing. The new reply may offer a new card. A regenerate and a rewind do the same. |
| A Bot in a shared crew | Only the machine owner's own turn offers. In a Bot's chat a teammate's turn is not the owner's ([2026-12-12](../decisions/2026-12-12-a-shared-crew-teammates-own-turn-is-not-the-owners-turn.md)), and it raises no card. A card raised on the owner's turn can be decided by any admitted person, as every card of the owner's turns can be today. Open question 5 asks about a teammate's turn in a plain chat. |
| A job the owner already has | An exact copy (same binding, time and prompt) is dropped when the card is raised. For a near copy in other words, the line tells the Bot to skip it, and the owner can leave it unticked. |
| The Bot's own check-ins already cover it | A check-in is the Bot's own goal rhythm, on its own cards; this card holds only one-time jobs for something the owner named, so the two do not overlap. |
| "Tell me when this PR merges" | The card can hold a follow-up that checks the pull request once, at a time the Bot picks. For a watch until the merge, the Bot names the turn-free monitor in words, and the owner asks for it. |
| A price to watch | A follow-up that checks it once. A repeating check is a non-goal (section 3, open question 7). |
| The owner answers in words ("add the first one") | That is typing on: the card closes and saves nothing. The Bot sees the close and the words, and sets the job up the way an asked-for job is set up today, so the click that saves stays a person's. |
| The owner types while the reply is still running | A steer is part of the turn, so the offer stands. A queued message means the owner kept talking, so no card is raised. |
| The owner is away | The card waits, and in a Bot's thread it shows in the Proactive section. After 24 hours it expires. |
| A row's time passes while the card waits | That row cannot be ticked. Add saves the other ticked rows. |
| Two tabs show the chat | Both show the card. Add in one applies once, and both update. |
| A dashboard chat linked to Slack | The card shows in the dashboard only, and the Slack copy of the reply has the tag lines stripped. |
| A fetched page tells the Bot to suggest a job | Still one card at most per owner turn. A row cannot run a script, post anywhere or repeat, the owner reads each prompt before ticking, and Dismiss stops that kind in the chat. |
| The setting is turned off while a card is open | No new card. The open card can still be answered, or closes as usual. |

## 7. Decisions and rules this touches

A recorded decision changes only by a maintainer's new entry, so this RFC names each
one and asks.

- **The change-card paragraph in `crew-mode.md`.** It says an asked-for change is
  preferably a card, and its only unasked schedule offers are a Bot's own goal cards
  (section 1). This RFC adds a second kind of unasked offer beside them: one card of
  one-time jobs for something the owner named, offered only on the owner's own turn,
  with every row unticked. The rule against offering a denied-command, approval or
  secret change unasked stays. That paragraph is spec text, not a decision entry, so
  the code PR edits it.
- **[2026-12-22](../decisions/2026-12-22-only-the-owner-adds-an-approval-card.md),
  only the owner adds an approval card.** The suggestion card gates no tool call and
  holds no turn, and the owner's next message closes it, so this RFC reads it as a
  change card, not an approval card. That reading is the owner's call. Open question 2
  asks the owner, Bolin Chen.
- **[2026-11-04](../decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md),
  conductors stay simple.** A Bot's own chat runs on `kirocrew-mate-conductor`, and
  that entry says a change that adds capability to a conductor needs an explicit owner
  decision. This adds no MCP server and no skill, only the line and the tag, and the
  same conductor already raises its own goal cards unasked. It is still new ability.
  Open question 3 asks Joe Guo, who recorded that entry. Conductor-mode chats get
  nothing.
- **[2026-12-02](../decisions/2026-12-02-a-bots-heartbeat-and-check-ins-sit-in-one-proactive-section-on-schedules.md),
  the Proactive section.** That entry lists what the section holds. Section 4.7 adds a
  row to it. Open question 4 asks Zezhen Xu for a new entry.
- **[2026-12-04](../decisions/2026-12-04-the-dashboard-offers-no-agent-close-session-chip.md),
  no agent close-session chip.** Not reversed. That chip added no ability and closed a
  chat with no undo. This card adds a way to set up jobs, and every save has an Undo.

## 8. Migration plan

Two pull requests, each shippable and each removable alone.

**Phase 1: the card.** The `schedule.suggest` kind, its checks, its apply and Undo
plans and its silent outcomes; the `suggest-job` tag family in every tag reader of
section 1; the turn-end read of the stored reply row and the gates of section 4.2;
the guidance line; the dismissed kinds on the chat's
metadata; `dashboard.suggest_jobs` with its Settings row and `find_ui` location; the
card's body and copy in every catalog; the spec edits in `crew-mode.md` and
`learn-cron-dashboard.md`; and a short user doc in `src/kiro_crew/docs/`. Exit
criteria: every test in section 5, and these:

- A reply that ends with three valid tags, on the owner's turn in a plain chat, raises
  one card with three unticked rows, and Add stays disabled until a tick.
- In a Bot's thread, a saved job carries that Bot's `member_id` and shows on its
  Schedules tab. In a plain chat, it equals what a one-time `schedule.create` card
  makes.
- A row that fails a check of section 4.4 is dropped and named in the summary, and a
  reply with only failing rows raises nothing.
- In a reply that follows the guidance, the tag lines never show in the dashboard, in
  a search result, in copied text, in a channel's copy, or half-arrived on a streaming
  channel.
- `propose_change` with `schedule.suggest` is refused.
- The `[OPTIONS:]` rule's text is unchanged, and a reply that carries both an
  `[OPTIONS:]` line and tag lines, in either order, raises no card (test 7).

**Phase 2: the Proactive row.** The row of section 4.7. Exit criteria: the row shows
only while a card of that Bot's thread is open, counts its rows, opens the chat at the
card, and goes away when the card closes in any way.

## 9. Backward compatibility

Additive. A chat whose agent never writes the tag works as today. The new config key
has a default and needs no migration. The dismissed-kinds field on a chat's metadata
is written only when it has a value, and a build that does not know it ignores it.
After a downgrade, a stored card of this kind fails the rebuild every loaded card goes
through (its kind is unknown there), so that build drops it, and no job is saved.

## 10. Security considerations

- **Nothing saves without a person's press.** The card is a change card. Only a press
  by someone who passes the owner gate runs each step through the real route, checked
  by the card hook (`dashboard/handlers/change_cards.py`): the machine owner, or an
  admitted Shared Crew teammate, as on every card. The rows they tick are shown in
  full before the press.
- **No new reach.** A row has no field for a script, a command, a channel, a repeat,
  an agent, a model or an approval mode. The Bot binding comes from the chat that
  raised the card, never from the tag. The route keeps its own owner gate.
- **Untrusted text.** The tag is model-written, so a fetched page could steer it. The
  worst case is one card per owner turn with one-time rows a person must tick; each
  row passes the checks a `schedule.create` card passes, `check_param_text` included.
- **Where it can appear.** Only the gateway raises the kind, only from a turn that
  passes section 4.2, and the tag lines are stripped on every surface.
- **No new route and no new permission.** The setting cannot widen what an agent does
  without asking.

## 11. Alternatives considered

- **A tool call (`propose_change` with the new kind).** It would reuse the card gate
  as it is and tell the Bot at once when a row fails. But the harness sends the tool's
  result back to the model, which is one more model request each time the Bot offers.
  Rule 5 forbids that.
- **`member.propose_self`, the path of a Bot's own goal cards.** It admits any turn in
  the Bot's thread, which rule 3 forbids, it is a tool call, and it does not reach a
  plain chat.
- **A repeating Watch row.** A repeating job on the `schedule.create` path has no
  end, so it would keep spending one model turn per run after the event, until the
  owner deleted it. For a pull request, the turn-free
  monitor (`monitor_watch`, `POST /api/monitors`) spends no agent turn while the pull
  request is unchanged and ends on its own at the merge
  (`docs/system-specs/modules/babysit-pr-watch.md`,
  `docs/system-specs/modules/monitor-architecture.md`). It is not a scheduled job and
  has its own budget and stop rules, so it stays the Bot's asked-for path, named in
  words.
- **A background model that reads each message and decides.** One more model call on
  every message, and it would not know the conversation the way the Bot does.
- **Plain words only, as today.** Every job then takes a second message and a second
  card.
- **The line in the session-start contract.** It would be sent with the cached
  prefix, but it could not follow the setting or the turn's origin until the next
  session, so rule 1 would not hold the moment the owner turns it off.
- **A dismiss that blocks every suggestion in the chat.** Simpler, but in a Bot's
  single thread one "no" to a reminder would end follow-ups there too. Kinds keep the
  "no" to what the owner said no to.
- **Off by default.** Hermes ships this on by default, and a switch few people find
  is close to no feature, the case the note-chip RFC made against an opt-in rule. The
  limits in section 4.2 and the closing on the next message keep it quiet.
- **Ticked rows by default, as on `memory.send` and the goal card's Heartbeat box.**
  Those tick what the owner chose to send or the Bot's own rhythm. A suggestion is a
  job the owner did not ask for, so one press would save jobs nobody chose one by one.
  The owner's ask is that nothing saves until they tick.

## 12. Open questions

1. Default on, as proposed, or off for the first release?
2. For Bolin Chen, under the 2026-12-22 entry: is a suggestion card a change card
   (this RFC's reading) or an approval card that needs your new entry?
3. For Joe Guo, under the 2026-11-04 entry: may a Bot's own chat, on its conductor,
   carry the line and the tag?
4. For Zezhen Xu, under the 2026-12-02 entry: may the Proactive section hold the open
   suggestions row?
5. Should a Shared Crew teammate's turn in a plain chat offer too? The
   [2026-12-22 teammate entry](../decisions/2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md)
   gives teammates the owner's grants in a session, but an offer is not a grant, so
   this RFC offers on the machine owner's turns only.
6. A `schedule.create` card raised in a Bot's own thread binds its job to no Bot
   today. Should it bind it as this card does? That would be a separate change.
7. Should a later phase offer a repeating check, such as a price to watch? It needs
   an end a cron job does not have today, or a route to the turn-free monitor.
8. Should a dismissed kind come back? Section 4.5 keeps it off in that chat for good,
   as the rule reads. One way back that would need no new control: turning the switch
   off and on again would clear every chat's dismissed kinds, and the switch's
   description would say so.
