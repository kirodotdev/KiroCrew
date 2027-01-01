---
title: Pinned memory -- a chat pins existing memories, sent again after every compaction, and a starter chat pins them onto its workers
summary: "Nothing on main. Answers [#46328](https://github.com/kirodotdev/KiroCrew/issues/46328). Sections 1-9 describe the open stack [#46364](https://github.com/kirodotdev/KiroCrew/pull/46364), [#46450](https://github.com/kirodotdev/KiroCrew/pull/46450), [#47044](https://github.com/kirodotdev/KiroCrew/pull/47044) and [#47068](https://github.com/kirodotdev/KiroCrew/pull/47068), read at `9eb15e0ec67`: a chat pins existing memories of its own store and the gateway sends them again after every compaction, behind `memory.pinned_memory` (on by default since the 2026-12-18 decision record). Section 10 (reading pins in a side-panel item) is in progress with no pull request; section 11 (a starter chat pins onto its workers) is proposed, not built."
status: in-progress
author: buluoray, with kirocrew-worker
created: 2026-12-04
last-audited: 2026-12-04
audited-at: 9eb15e0ec67
doc-pr: 47319
implementation-prs: [46364, 46450, 47044, 47068]
tracking-issues: [46328]
supersedes: []
superseded-by: []
---

# RFC: Pinned memory

- Status: in-progress. Sections 1 to 9 describe what the stack builds. Two parts are
  on main: [#46364](https://github.com/kirodotdev/KiroCrew/pull/46364) (merged)
  builds the pins, the send after compaction and the tool, behind the
  `memory.pinned_memory` preview, off by default (on by default since the
  2026-12-18 decision record);
  [#46450](https://github.com/kirodotdev/KiroCrew/pull/46450) (merged) draws each pin
  change as a line in the chat. Two are still open:
  [#47044](https://github.com/kirodotdev/KiroCrew/pull/47044) reminds the agent to
  tend its pins; [#47068](https://github.com/kirodotdev/KiroCrew/pull/47068)
  pins a lesson a person taught. Section 10 ("Reading pins") is in progress with no
  pull request yet. Section 11 ("Pinning onto workers") is proposed, not built.
- Tracking issue: [#46328](https://github.com/kirodotdev/KiroCrew/issues/46328).
  Decision record: `docs/decisions/2026-12-03-pinned-memory-ships-as-a-preview-off-by-default.md`,
  added by #46364.
- Code read at `9eb15e0ec67`, the head of #47068, which carries the whole stack.
  Code is cited by file and symbol name at that commit. Main was `2533228d` when this was written.
  Where an earlier design note and the code differ, the code wins and this document
  says so.

## 1. Summary

A long chat is compacted to fit the model. After a compaction the gateway sends the
learned rules again, but it ranks them against the current message and cuts them at
a 37,000-character budget, so nothing guarantees that a given rule comes back. The
agent can search memory itself, but it often does not.

Pinned memory lets a chat name a few memories it must not lose. A pin names one
existing memory of the chat's own store: a fact, a lesson or an episode. After every
compaction the gateway reads each pinned memory as it is now and sends it whole,
ahead of the ranked rules. The agent pins, on its own judgement or when the person
asks; the person has no picker. It is on by default (decision record 2026-12-18), with
one switch in Settings -> Memory that turns it off.

This RFC also proposes one addition: a chat that starts worker chats can pin memories
of its own store onto them. A bot puts its hard rules in every task brief, and a
brief can drop out of a worker's context at compaction. With this addition the
worker gets those rules back after every compaction, the same way, and at once when
a rule is pinned while it runs.

## 2. Motivation

What comes back after a compaction today (main, and the same on the PR head without
the pinned step):

| Part | What decides | Budget |
|---|---|---|
| Learned rules | word overlap with the current message, person-taught first | 37,000 chars |
| Learned findings | the same; none when no word is shared | 1,650 chars |
| Facts and episodes | not re-sent; the agent must call `memory_recall` | none |

Sources: the rule budget is `_LESSONS_STARTUP_CAP` in `context_assembly/budget.py`;
the ranking and the two cut notices are in `vector_memory_runtime/lessons.py`
(`get_lessons_context`). The ranking is recomputed at each compaction against that
turn's message.

So a rule a person taught early in a chat can still be in the store and missing from
the prompt. The design review for #46364 also tried to pick memories automatically
for each message (a score floor, then a small model choosing among search results).
No setting picked needed memories reliably enough to ship, so that line was dropped
in favour of letting the chat say once what it must keep.

Workers have the same gap in a sharper form. A bot writes its hard rules at the top
of each task brief. After a worker's chat is compacted the brief may be gone. In one
day of normal use, workers broke rules their briefs carried four times. The bot
cannot fix this: the `pinned_memory` tool acts only on the calling chat
(`pinned_memory` in `mcp_tools/learn.py` posts with the caller's own session key).

## 3. Goals and non-goals

Goals:

1. A chat keeps the memories it pinned through every compaction, restart and
   same-store fork.
2. A pinned memory is sent as it reads now: an edit shows up; a delete drops the pin
   and the chat says so once.
3. The agent does the pinning. The person manages nothing by hand.
4. No limit and no limit message a person can hit. Size is handled in the system.
5. A starter chat can pin its own store's memories onto the workers it started
   (section 11, proposed).

Non-goals:

- Text that belongs to a chat alone. A pin names a memory; there are no chat-only
  notes (decision record 2026-12-03).
- Pins into another store. Copy the memory into that store first; a copy is
  independent of its source.
- Cron chats, chats connected to Slack or another channel, and old-format
  transcripts. They are refused with a reason.
- A re-send between compactions.
- Measuring again how much a chat loses at compaction.
- Using pins as a security control. A pin is a reminder. It grants no permission and
  bypasses no approval or deny rule.

## 4. What a person sees

- One switch, **Settings -> Memory**, with a Preview badge (`memory.pinned_memory`,
  `off` or `enforce`, default `enforce` since the 2026-12-18 decision record;
  `config/memory_sections.py`).
- A short line in the chat for each pin and unpin: `Pinned: <first 80 characters>`
  (#46450; drawn by `PinnedMemoryRow`, used in `website/src/cards/ConversationCard.tsx`).
  It has nothing to press.
- One line, once, when a pinned memory was deleted, replaced by a newer lesson, or
  has expired (`_NOTICES`, `pinned_memory.py`).
- To pin something, the person tells the agent ("keep this in mind for the rest of
  the chat"). With #47068, a lesson the agent saves on a turn the person opened is
  pinned to that chat on its own (`dashboard/handlers/cron_lesson_autopin.py`).

The person never sees a size guard, a count or a refusal.

## 5. What the agent sees

- One tool, `pinned_memory` (`mcp_tools/catalog/learn.py`), with `list`, `pin
  {kind, id}`, `unpin {kind, id}` and `remember_and_pin {kind, content}`. It is a
  stateless shim over `POST /api/pinned-memory`
  (`dashboard/handlers/pinned_memory.py`), which takes the caller's attested
  session key and serves one call per chat at a time.
- While the switch is on, one line in the agent prompt says the tool exists
  (`{{PINNED_MEMORY_BLOCK}}` in `config/prompt.md`).
- After each compaction, one block:
  `[Kiro Crew pinned memory]`, the line "Memories this chat pinned, as they read now.
  Each applies until it is unpinned." (`_BLOCK_INTRO`, `pinned_memory.py`), then one
  `- [<kind> <id>] text` line per pin, in pin order.
- With #47044, a one-line reminder on the next turn when the context nears the
  compaction point, or when the pinned block nears its size guard
  (`pinned_memory_upkeep.py`; `FULL_SHARE` is 0.8).

## 6. How pins survive compaction

- **Where the list lives.** In the transcript's metadata line, field
  `pinned_memories`: `{store, pins: [{kind, id, incarnation, pinned_at, said}]}`
  (`Pin`, `pinned_memory.py`). It is read each time, never cached; an unreadable
  line is an error, never an empty list (`load`). It is written only when
  the line still holds the list the writer read (`save`). The line follows
  the transcript through delete, restore, rotation and rewind.
- **One binding.** `chat_binding` (`pinned_memory.py`) is the only way pin code
  learns a chat's store and mode. It serves `dashboard:` chats only (`_supported_key`): ordinary chats, bot chats and a bot's work chats.
- **Sent as it reads now.** Each pin is read by id from the chat's own store, redacted
  and scrubbed like recalled memory, and sent (`read_record`). The block is
  sent on the first prompt after a compaction or context rebuild
  (`context_assembly/turn.py`) and, inside a running turn, right after the
  backend compacted it (`dashboard/chat_turn/session_events.py`).
- **Not twice.** A lesson the block sent whole is left out of the ranked rules, and
  its share of the budget goes to the next one (`exclude_keys`, `turn.py`).
- **Life id.** Each record gets a random life id when it becomes active. A fact
  deleted and saved again under the same key gets a new one, so the old pin reads it
  as deleted, not as the new value (`memory_record_metadata.py`).
- **What changed is said once.** A deleted record drops its pin; a lesson replaced by
  a newer one is followed to it; an expired fact is still sent. Each is said once
  (`_settle`).
- **Fork.** A forked chat keeps its parent's pins only when both use the same store
  (`dashboard/chat_fork_pins.py`).

## 7. Size

- No count limit, and no pin is refused for its own size. Each memory's writer
  already bounds it (a fact or lesson at 4,096 bytes, an episode at 2,000 characters;
  memory-skills-hooks spec, "Pinned memory").
- One guard on the whole block: `HARD_CHARS`, 30,000 characters
  (`pinned_memory.py`), under the 37,000-character rule budget. Past it, the most
  recently pinned that fit are sent, in pin order (`_fit`). The block's last
  line names the rest to the agent and asks it to unpin what the chat no longer needs
  (`_left_out_line`). The person sees none of it.
- The list itself must fit the metadata line: `HEADER_MAX_BYTES`, 56 KiB
  (`pinned_memory.py`). A pin past it is refused to the agent as `pins_full`.
  A pin is a few dozen bytes, so a normal chat does not come near it.

Earlier design notes proposed 20 pins at most, 2,000 characters per pin and a tidy
reminder at 6,000 characters. The code has none of these; it has the two guards above
and the 80% reminder of #47044.

## 8. Preview switch and rollout

- `memory.pinned_memory=off` stops every send and change and keeps each chat's list;
  the tool answers that it is off. `enforce` turns it on.
- On by default (decision record 2026-12-18, which supersedes the 2026-12-03 one that
  shipped it off). A rule-loss bench on main (3 rules taught early, the same 3 saved as
  plain lessons beside 500 or more short rules that share more words with the next
  task, then a compaction) kept 1 of 3 as plain lessons and 3 of 3 pinned; the block
  for 3 rules is 529 characters, sent only on the first turn after a compaction. The
  switch carries the same Preview badge as other preview settings.
- Turning it on later starts sending the pins a chat already has. A chat whose prompt
  was built before the switch went on gets the tool line once on its next turn.
- Section 11 rides the same switch. No new setting.

## 9. Security and privacy

- **One store.** A pin names a record of the chat's own store and is read only from
  it. In a bot's chat, a Global id answers `not_in_bot_memory` whether or not Global
  holds it, so a refusal does not reveal another store.
- **Mode.** A temporary chat is refused everything and sent nothing. An incognito chat
  may list, pin and unpin existing memories and save none (`still_bound`).
- **Framing.** The block opens with its own marker and each memory is scrubbed of
  frames, so a memory cannot close the block or pose as the person.
- **Who may change the list.** Only the gateway route, for the attested caller's own
  chat. The transcripts are write-protected against agent file edits
  (`security/paths_lists.py`), which also guards the `created_by` field
  section 11 relies on.
- **What a pin is not.** A pin is text the agent reads. It is not a permission and not
  a guard.

## 10. Reading pins (in progress)

The person reads a chat's pins in one place: an item in the chat's side panel that
lists the chat's pins with their full text. The `Pinned: ...` line in the chat opens
it. Today that line is cut at 80 characters and cannot be expanded; this item fixes
that. It is being built; no pull request is open for it yet.

The item shows each pin's full current text, in pin order. It shows what the agent
gets: a deleted memory is not listed; a pin the size guard left out is listed, since
it is still pinned. Section 11 adds one thing to it: who pinned a pin, when it was not
this chat.

## 11. Pinning onto workers (proposed, not built)

### 11.1 The need

A starter is a chat that opens other chats with `session_create` and sends them work.
A bot's chat is one; an ordinary chat acting as a conductor is another. The starter
knows which of its rules a worker must keep. It cannot pin them today.


### 11.2 The design

One mechanism: today's pins, plus who pinned each one.

- **Tool.** `pinned_memory` takes an optional `chat`: a session key that
  `session_create` returned. With `chat`, only `pin`, `unpin` and `list` are allowed,
  and `list` shows only the pins this caller made there, so a starter that was itself
  compacted can still find what it pinned. `pin` with `chat` takes one memory
  (`kind`, `id`) or several (`items`); each item is checked and pinned on its own and
  gets its own answer. `remember_and_pin` is not allowed with `chat`: a starter saves
  a memory in its own chat first, the ordinary way, then pins it.
- **Data.** A `Pin` gets one optional field, `by`: absent for the chat's own pin, or
  the starter's key. Only the route writes it, after its checks. It lives in the
  worker's metadata line beside today's fields. `_pin_from_json` (`pinned_memory.py`)
  reads the fields it knows, so the format stays one list. If the starter pins a
  record the worker already pinned, that pin gets `by`.
- **Send after compaction.** Unchanged. The worker's block is read from the worker's
  store, as today. A starter's pin carries a short tag on its line, so the worker
  knows where it came from.
- **Replacement.** When a pinned lesson is replaced, `_settle` builds a new `Pin` for
  the new lesson (`moved`, `pinned_memory.py`). It must copy `by`, and when the old pin
  is dropped because the new lesson is already pinned, the surviving pin takes `by`.
  Otherwise a corrected rule would quietly become the worker's own.
- **Prompt.** The starter must be told it can do this, or it keeps writing rules into
  briefs. The existing `pinned_memory` prompt line and the bot sentence
  `conductor.pinned_memory_item` (`crewmate_prompts.json`) each get one clause. They
  ride the same switch.
- **Normal path.** The starter calls `session_create` without `message`, pins, then
  sends the task. A full session start sends the pinned block, so pins made before the
  first message reach the first prompt. A pin made after the worker started reaches
  it at once (11.3).

### 11.3 A pin made after the worker started

Maintainer's ruling, 2026-12-04: a pin made while the worker runs is like the starter
sending it a message. It does not wait for a compaction.

- **When.** The route treats the worker as started when its chat already holds a turn
  row. Otherwise no message is needed: the first prompt carries the block.
- **The path.** The route hands one message to the worker's
  `_ChatSlot.enqueue_or_run_prompt` (`state_parts/slot_turns.py`) with a new
  gateway-prompt kind, `pin`, added to `GATEWAY_PROMPT_INJECT_KINDS`
  (`chat_utils_injected_rows.py`), the path that workflow follow-ups and heartbeat
  prompts already take. An idle worker runs it as its next turn. A worker in the middle
  of a turn gets it queued, and reads it when that turn ends. A queued gateway prompt
  cannot be edited by a person, and it carries the containment stamp every queued
  entry carries.
- **What it says.** One sentence naming the sender, then the memories inside the
  existing pinned-memory frame, built by `render` for the new pins only. It does not
  call `_send`, so it settles nothing and resends no other pin. The text is read at
  that moment from the worker's bound store (`read_record` through `chat_binding`) and
  redacted and scrubbed as the block is. Several items in one call give one message.
  They are fitted with `_fit` (30,000 characters); one that does not fit is named by
  kind and id.
- **Kinds the worker may read.** A kind that the worker's settings withhold (lessons or
  memory) is named by kind and id only, as the block withholds it. Until the worker's
  first prompt build after a restart, every item is named by kind and id only.
- **Data, not a person.** The row is role `inject`, which
  `memory_origin_gate.classify_turn` counts as automatic. So the turn it opens is never
  a person's turn: it cannot be used to let the worker unpin a starter's pin
  (`_person_in_turn`), and it does not wake the person.
- **Registry.** It is an injected message. This RFC adds one entry for it to
  `docs/system-specs/common/injected-messages.md`.
- **Cannot be delivered.** The pin is written first. The message follows only when
  that write landed. When the worker's chat is closed, archived or not loaded, no
  message is sent and nothing is retried. The pin is in the list, and the next session
  start or compaction sends it.
- **The starter's answer** says whether the message ran at once or was queued behind
  the worker's current turn.
- **Unpin (the conductor's addition, not a ruling).** An unpin by the starter is told
  to the worker the same way, one line with the kind and id and no text. On an idle
  worker this costs one short turn.

### 11.4 Rules, and why

| Rule | Why |
|---|---|
| Only the chat that created the worker may pin onto it. The route resolves the attested caller to its slot (`caller_slot_key`, `caller_access.py`) and checks it with the existing creator fence `_created_by_other`, which fails closed on a blank or unverified creator. | `session_create` stamps `_created_by` (`session_create.py`) and saves it as `created_by` in the session record, so it survives a restart. |
| A new manager after a handoff cannot pin; only the creator can. Maintainer's ruling, 2026-12-04. | Memory verbs already stay with the creator; a handoff moves only the verbs that run a session (`HANDOFF_WIDENED_OPERATIONS`, `caller_access.py`). |
| Starter and worker must use the same store, each read by `chat_binding`. | A pin names a record of one store. This keeps one store's text out of a chat that uses another. |
| Only existing memories of the starter's store. | The person can read every pinned memory on the Memory page and in the panel. No new text channel opens between chats. |
| A person removes a starter's pin by asking the worker or the starter. There is no button. Maintainer's ruling, 2026-12-04. | The worker may unpin a starter's pin only on a turn a person opened or steered into (`_person_in_turn`, `cron_lesson_autopin.py`). Routine cleanup by the worker cannot drop the rules it was given. |
| The starter may unpin what it pinned. | It made the pin. |
| The route locks and writes on the worker's key, and writes the usual line in the worker's chat, naming the starter. | One writer per chat, as today; the person sees each change where it lands. |
| A refusal names neither the record nor the target chat. | A wrong target must not learn what another chat holds. |

### 11.5 Settled cases

These are the maintainer's rulings of 2026-12-04.

| Case | Rule |
|---|---|
| A worker starts its own workers | It pins onto them the same way: it is their creator. Nothing passes down on its own. |
| Sub-agents (`spawn_run`) | Not pinnable: they are short lived. Their keys start with `subagent:`, which `_supported_key` already refuses (`pinned_memory.py`). |
| The starter's chat is closed or archived | Nothing special. Its pins stay on the worker and keep being sent. After that only the person can remove them, by asking the worker. |
| A pinned memory is edited | The next send reads it as it is then (today's behaviour). |
| A pinned memory is deleted | The next send drops the pin and the worker's chat says so once (today's behaviour and line). |
| A pin made while the worker runs | Delivered at once as one injected message (11.3). |
| Fork of a worker | Today's fork copies the list (`chat_fork_pins.py`), `by` included, so the starter's pins stay and stay labelled as the starter's. The old starter gets no reach: it did not create the fork. |
| Citations in this RFC | File plus function name, no line numbers. |

### 11.6 Other cases

| Case | Behaviour |
|---|---|
| Bot starter | Pins its own store onto its workers, which run on that store. |
| Ordinary conductor | Pins Global memories onto workers that also run on Global (`agent_kind: "template"`). The worker could already read them with `memory_recall`, so nothing new reaches it. A worker on another store is refused. |
| Fork of a starter | No effect on its workers. |
| Incognito, temporary | Each side is checked as today. A temporary chat cannot pin or be pinned onto. |
| Cron or channel chat | Refused on either side, as today. |
| Gateway restart | `_created_by` is restored and re-verified (`slot_persistence/metadata_codec.py`). An unverified creator gets no reach. Pins already made keep being sent. |
| Size | One 30,000-character guard, as today. Starter pins are fitted first, then the worker's own, newest first, since the worker cannot remove starter pins. The left-out line and the upkeep reminders (`pinned_memory_upkeep.py`) name only the worker's own pins. The starter's pin answer says when its pins no longer all fit. Nothing reaches the person. |

### 11.7 What the person sees

Nothing new to do by hand. In the worker's chat, the existing line names the starter.
In the side-panel item, a starter's pin carries one byline, `Pinned by {starter chat
name}`, and the worker's own pin carries none (maintainer's ruling, 2026-12-04). When
the starter chat no longer exists, the byline is simply absent.

| Place | Text (proposed, not approved) |
|---|---|
| Worker chat line, starter's pin | `Pinned by {starter chat name}: {first 80 characters}` |
| Worker chat line, starter's unpin | `Unpinned by {starter chat name}: {first 80 characters}` |
| Side-panel item, starter's pin | `Pinned by {starter chat name}` |
| Agent block, tag on a starter's pin | `- [<kind> <id>, from your starter] text` |
| Agent block intro, when starter pins are present | `Memories pinned for this chat, as they read now. Each applies until it is unpinned.` |
| Message to a running worker, first line | `Your starter pinned this memory for you. It applies until it is unpinned. No reply is needed.` |
| Same, the memory | the pinned-memory frame with one `- [<kind> <id>] text` line per memory |
| Message to a running worker, unpin | `Your starter unpinned [<kind> <id>].` |
| Starter's prompt, added clause | `To make a worker keep a rule after compaction, create it without a message, pin the rule on it (chat), then send the task.` |

### 11.8 Alternatives considered

| Alternative | Why not |
|---|---|
| The starter re-sends the brief after each compaction | The starter must notice each compaction and stay awake. A re-sent brief also replays finished steps. |
| A standing-brief field on the session | A second mechanism, and chat-only text, which the decision record rules out. An edit to a rule would not reach it. |
| The worker pins the rules itself | It must act before it loses the brief, may not do it, and can unpin them. |
| Put the rules in the worker's agent prompt | The agent prompt is re-sent after compaction, so this works for rules every worker shares. It needs a person to edit the agent, and cannot carry rules for one task. |
| Pins in gateway-owned storage, apart from the transcript | A second store and a migration. The only chat that could edit a worker's line is the worker itself, and the text is read only from its bound store (`_send` in `pinned_memory.py`), so no store's text can leak that way. |
| Two selections per pin (the worker's and the starter's) | Only matters when both pin one record. One `by` field covers it. |
| An `Unpin` button or a `/pin` command for the person | A person does not know memory ids and would not use them by hand. Asking the agent already works. |
| A `pins` field on `session_create` | Saves one call. The tool call after create does the same. |
| A mid-run pin waits for the next compaction | Ruled out: the worker would work without the rule until then. |
| A new `Origin` kind in `session_deliver.deliver` | Needs a new queue kind and a branch in several drain and queue tables. A gateway-prompt kind needs one table entry. |

### 11.9 Known limits

- A worker of a cron chat or a channel chat cannot be pinned onto; neither side can
  pin today.
- A starter whose creator record cannot be verified after a restart loses reach; its
  pins stay.
- A worker that edits its own transcript line can drop its own reminders, as it can
  for any pin today. The tool gate write-protects transcripts (section 9); this is not
  a security control.
- An archived starter reopened under the same key can pin again.
- The message to a running worker is stored in its transcript with the text it had
  then. A later edit or delete does not change that row; the block after the next
  compaction has the current text.
- A pin is a reminder. It keeps a rule in the worker's prompt; it does not stop the
  worker from breaking it.

### 11.10 Tests

- A bot creates a worker without a message, pins, then sends; the worker's first
  prompt and the prompt after a compaction hold the rule. The worker's transcript
  exists before the pin, or `can_hold_pins` refuses with `no_transcript`.
- A pin onto a running worker queues one `pin` gateway prompt; the worker reads it
  when its turn ends. A pin onto an idle, started worker runs it as the next turn.
- That message holds only the new pins, with their current text from the worker's
  store; no other pin is resent and no "said once" notice is spent.
- Several items in one call give one message; a refused item gets its own answer and
  is not in the message.
- A withheld kind is named by kind and id only; after a restart, before the first
  prompt build, every item is.
- The turn that message opens is not a person's: the worker's `unpin` of a starter's
  pin on it is refused.
- A closed or archived worker gets no message; the pin is recorded and sent at the
  next session start.
- The starter's unpin of a running worker's pin gives one line with no memory text.
- A Global conductor pins onto a Global template worker; a worker on another store is
  refused.
- A sibling, a grandparent (also with `agent.session_manager_chain` on), a new
  manager after a handoff, and an unrelated chat are refused, and the refusal names no
  record and no chat.
- The worker's `unpin` of a starter's pin is refused on its own turn and allowed on a
  turn a person opened.
- The starter closes; the pin is still sent; the person has the worker remove it; the
  side-panel item shows no byline.
- Edit, replace and delete of a starter's pin behave as today; a replaced lesson keeps
  `by`.
- A fork of a worker keeps the starter's pins with `by`.
- Depth: a worker pins onto its own worker; nothing passes further down.
- `subagent:` keys, cron and channel chats, and temporary chats are refused.
- Size: starter pins are fitted first; the left-out line names only own pins.
- Switch off: the tool answers off; the pins stay.

## 12. Known limits (whole feature)

- Whether the agent pins the right rules has not been measured.
- Pinned memory does not serve cron chats or channel chats.
- A context withheld by settings (lessons or memory) withholds the pinned kinds it
  covers (memory-skills-hooks spec).

## 13. Tests

Built: `test/test_pinned_memory.py`, `test_pinned_memory_no_repeat.py`,
`test_chat_fork_pinned_memory.py`, `test_chat_pinned_memory_lifecycle.py`,
`test_memory_record_incarnation.py` (#46364), plus the tests of #46450, #47044 and
#47068. Section 11 adds the cases in 11.10.

In the design review for #46364, 12 constructed cases were each run 3 times right
after a compaction, with the rule pinned and with it only in the store. With the pin,
36 of 36 runs followed the rule; without, 5 of 36. One model answered and the rule was
already pinned, so this shows the send works, not that the agent pins the right rule.

## 14. Open questions

None. The questions raised in review were ruled on by the maintainer on 2026-12-04
and are recorded in 11.4, 11.5 and 11.7.
