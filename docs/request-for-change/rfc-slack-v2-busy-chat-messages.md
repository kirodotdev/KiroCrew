---
title: Slack v2 busy chat - hand every waiting message to the Bot in one turn, each under its sender
summary: "Nothing built; it changes no code. Joe Guo (maintainer, @iamwhatever) decided its four questions on 2026-12-20 (that document's section 11); a maintainer's approval of [#56225](https://github.com/kirodotdev/KiroCrew/pull/56225) is the sign-off. A Slack v2 Bot's chat takes every message that waited behind its running turn as one turn, each under its own sender header, with one trust mark per turn; a turn holds at most 5 messages by default (the setting `channel_servers.join_waiting_max_messages`, 1 to 50) and 8,000 characters, and a message over 2,000 characters runs alone (bounds changed 2026-12-29 at the owner's request). Verified at `25dbe3aedb`: `deliver_to_session` (`channel_host/deliver.py`) refuses a message while the chat runs a turn, `EventsShim._take` (`channel_host/shim.py`) starts one turn per event of a poll page, and no code joins waiting channel events into one turn. Synced to main `1797089ac4` on 2026-12-29: the Slack path now hands `_take` one stream frame per call, `*` covers listed channels, a turn carries one reply destination and one sender block, a Stop withdraws waiting messages of its thread, a card line goes to one thread, and the retry timer fix is on main; the document's section 12 lists the five design questions this opens."
status: accepted
author: zejiangg
created: 2026-12-20
last-audited: 2026-12-20
audited-at: 25dbe3aedb
doc-pr: 56225
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Slack v2 busy chat - how a Bot takes the messages that wait

**Status:** accepted. Joe Guo (maintainer, @iamwhatever) asked for this design before any build and
decided its four questions on 2026-12-20 (section 11). The bounds were changed on 2026-12-29 at the
owner's request (section 11). A maintainer's approval of
[#56225](https://github.com/kirodotdev/KiroCrew/pull/56225) is the sign-off, and its merge records
it. Nothing is built; this document changes no code. Code claims were read at `acd5204086`; between
it and `25dbe3aedb` the cited files changed only through #56205 (section 6). Numbers come from a read-only
review of 2026-12-20 on the owner's host, at commit `4dfa555b47` (`channel_host/shim.py` and
`kirocrew_channel_slack/inbox.py` are the same at all three commits).

## In short

When the Bot's chat becomes free, it gets every Slack message that waited, in one turn, oldest
first, each under its own header with its sender. Nothing waits on a clock.

1. A message arrives while the chat runs a turn. It waits in the Slack server's queue on disk, as today.
2. The turn ends. The host asks the server for what waits. That step exists today.
3. New: the host hands the waiting messages to the chat together, as one turn.
4. The Bot reads each header (sender, role, conversation, thread, message id) and answers each
   message in its own thread. It can also hand parts to its workers.
5. A turn follows the chat's Trust exactly when each message in it would on its own. The host cuts
   the group where that answer changes. On a Bot whose list has no `*` this cut does not happen in
   normal running.
6. The host moves its cursor once, after the chat saved the turn. A refused group moves nothing.
7. At most 5 messages and 8,000 characters go in one turn. The 5 is a setting,
   `channel_servers.join_waiting_max_messages` (1 to 50), so it can be raised later. A message of
   more than 2,000 characters is never batched: it runs as a turn of its own. The rest waits, in
   order, and forms the next turn.

Target: five messages at once with 4 s of work per turn have all started within 5 s, in at most two
turns. With one message per turn and the retry timer fixed, the last one starts near 16 s.

## 1. Marks and words

**read in code**: read at `acd5204086`, not run. **ran it (review)**, **seen in logs (review)**:
measured in the review on a fake Slack with no real model, or read from the owner's live logs.
**not tested**: nobody ran it. Sections 4 to 9 are design: none of it is tested.
**Slack v2**: one Slack server process per Bot plus the channel host in the gateway. **Turn**: one
run of the model. **Group**: the waiting messages the host hands to the chat as one turn. **Mark**:
whether a turn follows the chat's Trust, YOLO and always-allow (trusted) or none (untrusted).

## 2. Today

- A Bot on Slack v2 has one chat for every channel, thread and DM (`channel_host/bot_grant.py`).
  While it runs a turn, a message is refused and stays in the server's queue
  (`deliver.deliver_to_session`: "Never steered"). **read in code**
- A poll page can hold 50 messages (`PAGE`, now in `kirocrew_channel_kit/inbox.py`), but the host
  hands the chat one message per call (`EventsShim._take`). **read in code**. All 209 Slack rows in
  the owner's Bot chat hold one message each. **seen in logs (review)**
- Synced to main `1797089ac4`: the Slack path reads the server's queue through `events/stream`,
  not a poll page. Each frame carries one event, and `EventsShim._stream` hands `_take` one event
  per call (`{"events": [event]}` in `_stream`, `channel_host/shim.py`). Frames from one read of the
  server's queue share a `READ_META` mark (`_stream`). Only the poll path
  (`SpecEventsShim`) hands `_take` a page of several events. **read in code**
- One edge: on an idle chat whose own queue holds work, the message joins that queue and counts as
  taken (`session_deliver._deliver_peer`, `DELIVERED_QUEUED`). **read in code**
- Five messages at once, 4 s of work per turn, start at 0.0, 7.5, 15.5, 31.5 and 61.6 s, the same
  in three runs. **ran it (review)**. The wait is a retry timer that stays at 30 s
  (`RETRY_CAP_SECS`). Without it the review computes 16 s for the last one; that was not run.
- On 2026-12-20, 132 waiting messages took 3,969 s for 631 s of work. **seen in logs (review)**
- The built-in Slack (v1) folds such a message into the running turn in 8 ms. **ran it (review)**

**The timer is not part of this RFC.** Its fix was picked on 2026-12-20 and is being built as its own
pull request: the wait starts again after each taken message, and the shim wakes when the turn ends.
It comes first. Every comparison below is against "one message per turn with the timer fixed".
Synced to main `1797089ac4`: that fix is on main. `EventsShim.run` starts the wait again after each
taken message, and `_wait_held` returns when the running turn ends. The five-message case in
`test/test_channel_host_held_wait.py` expects starts near 0, 4, 8, 12 and 16 s on a fake; 61.6 s
above is the review's measurement before it. **read in code**; not measured live.

## 3. The owner's positions

> 应该是一次性发给Bot，带好里面的发送人，这样Bot可以将他们的permission一起抽出来做验证，或者由Bot将他们切割转发给worker

The waiting messages go to the Bot in one go, each with its sender. The Bot reads each sender's
permission, or splits the work and hands parts to workers.

> 我觉得是否需要分来自名单完全没必要。。。因为这个是靠许可名单来控制的。许可的人的具体permission则要bot通过记录的rule信息来分别加一区分

No sorting of messages by "is the sender on the list". The allow list at the door already controls
who gets in. What each allowed person may do is the Bot's job, from its recorded rules.

> 如果slack server是马上给bot转，那么就不要积攒吧

No gathering window. Nothing waits on a clock to form a group.

> trust是bot level，和补读无关

Trust is set at the Bot level (his ruling in
[#56202](https://github.com/kirodotdev/KiroCrew/issues/56202)).

## 4. Options

Compared with "one message per turn, timer fixed" (option d).

| Option | What a person in Slack feels | Does not help | Size | Risk |
|---|---|---|---|---|
| **a. Hand over together at turn end** | A message sent while the Bot works starts when that turn ends, with all others that wait. Five at once: all started within 5 s, not 16 s. | One message behind one long turn: it waits for the turn's end, as in d. | Host only, about 250 lines. Server: none. | The model answers in the wrong thread. One failed or stopped turn touches several people. Both bounded by the count and size limits (5.8: 5 messages by default). |
| b. Add to the running turn (steer), as v1 | The Bot sees the message at its next model step, seconds later. | A message whose mark differs from the running turn's. A turn in its last step. | Large. The steer path carries no mark, and an unused steer is put back without it (`_requeue_unconsumed_steers`). | A grant wider than the decision record. Loss on restart: a pending steer is in memory only. |
| c. One chat per Slack thread, as v1 | Threads run side by side. | Messages in the same thread. Each new thread pays a cold start (2.35 to 4 s, **ran it (review)**) and starts with no memory of the others. | Largest: sessions, memory, Trust and the Bots page all become per thread. | It ends "one lasting chat per Bot", which is what Slack v2 is. |
| d. One message per turn, timer fixed | Five at once: last starts near 16 s. | A backlog: N messages are still N turns. | In progress. | Low. |

**Pick: a, on top of d.** It is what the owner described, it needs no change in the server, and it
keeps order, the cursor and the mark simple.

**Not b now.** v1 itself is careful about whose words join a turn: a shared user's message is
queued, and in a thread linked to a dashboard chat another person's words run as their own turn
(`_steerable` in `slack/events.py`, `route_linked_thread`). **read in code**. The pull request that
made steer the v1 default (#42495) names the limit: "a steer joins a turn with that turn's approval
mode". On Slack v2 that would break the decision record. A narrow steer (a person corrects their own
running request) is the one case option a does not help. It can come later, once a steer carries
the mark and survives a restart. It is not designed here.

**Not c.** The Bot's one memory across threads is the point of Slack v2. The owner's own answer for
parallel work is the Bot handing parts to workers.

## 5. Design

### 5.1 How the host forms a group

```mermaid
flowchart TD
  P[Poll page: waiting events in arrival order] --> N{Next event}
  N -- repeat, malformed, conversation not listened in --> X[Skipped, as today] --> N
  N -- Stop press --> Y[Handled as in 5.7. Never part of a group] --> N
  N -- message, same mark, inside the bounds --> A[Add to the group] --> N
  N -- large message, group empty --> L[A group of that one message] --> D
  N -- other mark, past a bound, large message, page end --> E{Group empty?}
  E -- yes --> Z[No turn. The cursor moves past the skipped events]
  E -- no --> D{Chat starts a turn with the group now?}
  D -- yes --> C[Cursor moves to the group's last event, saved once]
  D -- no --> K[The group's messages stay. They come in the next page]
```

1. The server is not changed. A poll already returns every waiting event from a sender the Bot
   hears, up to 50, as soon as one exists (`Inbox.poll`). **read in code**
2. The host walks the page in order (`EventsShim._take`). Each event gets the same answers as today:
   the conversation list, the `channels` policy and the mark (`proven_listed` in
   `channel_host/boot.py`). The mark is read once, when the message is taken, as today.
   Synced to main `1797089ac4`: on the Slack path the events of one server read come as separate
   stream frames, one per `_take` call (section 2). This section reads "page" as one such read;
   how the host gathers it from the frames is open (section 12).
3. The group is the longest run from the front of the page that has one mark and stays inside the
   bounds (5.8). A large message (5.8) is never in a group with another: at the front it is a group
   of its own; behind other messages it ends their group and goes alone next. A group is never
   reordered and never skips a message that could be delivered.
4. Skipped events move the cursor as today, turn or no turn: a page of only skipped events ends
   with the cursor at the page's own cursor. A policy hold holds the page, as today.
5. The host builds one text (5.2) and makes one `deliver_to_session` call with the group's mark. The
   call is start-only (`admit`, `peer(start_only=True)`): the group starts a turn now or is refused.
   It never joins the chat's own queue. While that queue holds work, the group waits in the server's
   queue, which is on disk. This closes the edge of section 2 for every channel turn.
6. No timer forms a group: it is whatever waits when the chat can take a turn. One goes alone.

### 5.2 What the Bot reads

A group of two or more starts with one line from the host. Then each message has today's line
(`deliver.event_text`): label, conversation, thread, message id, role, sender, text.

```
[3 channel messages waited while this chat was busy. Oldest first. Each starts with its own header. Answer each in its own conversation and thread.]
[Channel message, owner] [slack-a:C1 #team thread:1797.1] [msg 1797.5] [role owner] W1 (Kim): text
[Channel message, allowed sender] [slack-a:D2 @ana] [msg 1797.6] [role member, named Ana by the owner] U2 (ana): first line
  second line of the same message
```

- Every line of a message's text after the first is indented by two spaces, in a group of one too.
  A line break is any character `str.splitlines` splits on. So only the host's own header starts a
  line with `[Channel message`, and a sender who types a fake header on a new line cannot pass for
  another sender. Synced to main `1797089ac4`: today `_unheadered` (`channel_host/deliver.py`)
  already turns the bracket of a header lookalike in a message's text into `(`, so a turn with one
  message no longer has this gap; the indent also shows which lines belong to which message.
- The role and name are words for the model (`deliver._role_block`). No gate reads them.
  **read in code**. So "what each allowed person may do" is the Bot's reading of its recorded rules,
  as the owner said. This RFC gives the Bot the sender of every message; it builds no gate per
  person. How a Bot hands a part to a worker is its own tool use, unchanged. **not tested**
- Synced to main `1797089ac4`: the host now also stamps one sender on the turn's saved row. For a
  proven post of a person who is not the owner, `sender_meta` (`channel_host/deliver.py`)
  gives the turn that person's `[CURRENT USER]` line and `[SLACK SENDER]` block (`row_meta` in `boot.deliver`).
  A row holds one such stamp. How a group of several senders carries them is open (section 12).

### 5.3 Order

Arrival order is the server's cursor order: the order in which the server read the messages from
Slack, one queue for all channels, threads and DMs of the Bot (`Inbox.run`). **read in code**. A
group is always the front of what waits. A cut or a bound ends a group; it never moves a message.
Groups run one after another, so message N never starts before message N-1. As today, a message
found late by a catch-up read takes its place by when it was read.

### 5.4 Trust

The record, synced to main `1797089ac4`: decision 2026-12-18, as replaced in part on 2026-12-21
and 2026-12-23 (and on 2026-12-26 for one default). A message proven live from an id written in
`allow_senders`, a person's or another bot's, starts a turn that follows the chat's Trust. `*` in
that list stands for every sender, a person or another bot, in a conversation the Bot's
`allow_conversations` lists: never a one-to-one direct message, and nobody while that list is
empty (`proven_listed` and `admits` in `channel_host/boot.py`). A thread takes at
most `slack.trusted_bot_turn_limit` posts in a row (200 by default) from bots heard only through
`*`. A message not proven live, a reaction or button press, and every Slack turn under the
`--approval yolo` launch flag stay untrusted. "Proven live" is what the record and the 2026-12-20 entry that
[#56205](https://github.com/kirodotdev/KiroCrew/pull/56205) added say; this RFC reads the host's one
answer and does not touch it.

**The rule: one mark per turn. A turn holds only messages that have the same mark today.** So every
message's turn takes exactly what its own turn takes today. The design changes when a turn starts
and how many messages it holds. It never changes a mark.

- The host adds no sender check. The allow list at the server's door (`_hears` in `inbox.py`) stays
  the only one. The cut reuses the answer the host computes per message today.
- A trusted group grants nothing new: each message in it would start a trusted turn alone, and the
  turn follows one thing, the chat's own Trust.
- As today, an untrusted turn waits under Trust while Kiro Workflows can run, and holds what is
  behind it (`hold_under_grants`).

| Messages that wait, in order | (i) List has no `*` (the owner's Bot, 16 listed people) | (ii) List has `*` |
|---|---|---|
| Three listed people, all proven live | One turn, follows Trust | One turn, follows Trust |
| Listed, then a `*`-only sender in a listed channel, then listed, all proven live | Cannot happen: the `*`-only sender is dropped at the door | One turn, follows Trust (since 2026-12-21) |
| Three `*`-only senders in a listed channel, proven live | Cannot happen | One turn, follows Trust (since 2026-12-21) |
| Two messages read back after a server restart, then one live | Two turns: untrusted, then Trust | The same |
| A reaction or button press between two live messages | Three turns; the press is untrusted, as today | The same |
| Any, under the `--approval yolo` launch flag | One turn, untrusted | One turn, untrusted |
| Any, on the Rust build or off Linux (no message proven live) | One turn, untrusted | One turn, untrusted |

For Bot (i) the owner's position holds in full: in normal running every waiting message has the same
mark, and all of them go in one turn. The cut shows only where the record itself draws a line.

**The one case where the position and the record cannot both hold** was row 2 for Bot (ii): a listed
person and a `*`-only person write while the chat is busy. In one turn, either the stranger's words
run under Trust (wider than the record) or the listed person loses Trust. Decided: cut (decision 1).
Synced to main `1797089ac4`: since the 2026-12-21 decision a `*`-only sender's proven post in a
listed channel has the same mark as a listed person's, so row 2 no longer cuts. The cut of decision
1 still applies wherever two marks differ, as in rows 4 and 5.

### 5.5 Replies

- Each header names the conversation, the thread and the message id. The Bot answers with the
  server's tools, which take these ids as arguments (`reply_in_thread(conversation, thread_id, ...)`,
  `add_reaction(conversation, message_id, ...)` in `kirocrew_channel_slack/server.py`). **read in code**
- No check today is tied to "the message that started the turn". The host and the server check the
  Bot's session, the chat app, the conversation and the text (`Guard.__call__`, `ChannelBridge.send`,
  `posture_gate`). In reply-only mode (`SLACK_REPLY_ONLY=1`, off by default) a reply is allowed
  once a heard message from that conversation reached the server (`ReplyGrants.note`). **read in
  code**. So no check breaks when one turn holds several messages.
- Synced to main `1797089ac4`: one check is now tied to the message that started the turn. Under
  the 2026-12-26 decision (a text reply where a message came from needs no approval), `boot.deliver`
  gives the turn of a heard message one reply destination, `(server, bot, conversation)`
  (`replies_to` in `channel_host/boot.py`), and `reply_grant.allows` (`channel_host/reply_grant.py`) lets a
  text reply there go without approval. A turn holds one destination or none; a queue drain ends a
  merge where the next entry's destination differs (`reply_grant.py`, module text). The sentence
  above no longer holds for that grant. What a group across conversations carries is open
  (section 12).
- The host checks nothing new. It cannot know which answer belongs to which question. A reply in the
  wrong thread is the model's mistake. What limits it: one header per message, the first line, and
  the count bound (5.8: 5 by default). It is measured before the default changes (section 8, test 12). A message the
  Bot judges is not for it gets no reply, as today.

### 5.6 Nothing lost, nothing run twice

The server drops an event only when the host polls with a later cursor (`Inbox.ack`; its 10,000
bound apart). **read in code**. The host saves its cursor only after the chat saved the turn's
first row (`flush_slot_now`). A group is start-only (5.1), so "taken" always means a turn on disk.

| Case | What happens |
|---|---|
| The chat is busy, paused or closed, or its own queue holds work | The group is refused. Nothing moves. The same messages come in the next page, with any newer ones. |
| The gateway dies before the chat saved the turn | The cursor did not move. After the restart the messages are offered again, once. |
| The gateway dies after the chat saved, before the cursor saved | The group comes again as a second turn. Today's window (a few ms between two writes), now up to one group, not one message. Not closed here (section 12). |
| The server is killed | Waiting events are in `inbox.json`. **ran it (review)**: 20 of 20 came back. They are no longer proven live, so their turn is untrusted, as the record says. |
| The server restarts after the host took a group | The host's next poll carries the later cursor, and the server drops those events. |
| The turn fails, or the gateway restarts in the middle of it | The messages were taken. The chat's own recovery handles the turn, under the same mark, as today. The host does not offer them again: a reply may already be posted. **not tested** |

### 5.7 The Stop button

Today a Stop press from any heard person, in any conversation the Bot listens in, cancels whatever
turn runs in the Bot's chat. The host reads only the conversation (`stop` in `boot.py`,
`deliver.stop_session`). **read in code**. With one message per turn that already stops another
person's work. With a group it would stop several people's.

Synced to main `1797089ac4`: the shim now tells a Stop for waiting work from one for the running
turn (`EventsShim._withdraw` in `channel_host/shim.py`, called from
`_answer_held_stops`). The running turn counts as the thread whose message started a turn last. When a
turn runs and that thread is the Stop's own, or unknown, the Stop cancels the turn, as above. When
the running turn is another thread's, or no turn runs, the Stop takes the messages of its own
thread that wait ahead of it off the queue: they start no turn, and the running turn goes on. With
no such waiting message, the Stop still cancels what runs. **read in code**

1. The host remembers the group of the turn it started: each message's conversation and thread. A
   message with no thread counts as the thread of its own message id, because the Bot's reply opens
   that thread (`ReplyGrants.note` reads it the same way). In memory, until that turn ends.
2. A Stop ends that turn only when the group holds a message from the Stop's conversation and, when
   the Stop names a thread, that thread. A Stop in a DM names no thread and matches by conversation.
   A Stop from elsewhere stops nothing of it (decision 2).
3. Only when the press did cancel the turn (`stop_session` must report that; today it returns
   nothing) are the messages of the other threads handed over again, first, ahead of newer ones. One
   line tells the Bot which thread was stopped, not to continue it, and to check what it already
   answered. Their mark is asked again, so it can only tighten. A press that cancelled nothing (the
   turn had ended, or the cancel was declined) hands nothing over.
4. A Stop found on a page after a message of the group is taken with the group and stops nothing,
   as today (`EventsShim._take`: it was pressed before that message's turn began).
5. A message of the stopped thread that still waits in the server's queue runs in its next group:
   a Stop ends running work, not waiting work, as today. Synced to main `1797089ac4`: "as today"
   no longer holds; today a Stop withdraws its own thread's waiting messages (see above). How this
   step and the withdrawal fit together is open (section 12).
6. The rule ends with the turn the group started. Any other turn is stopped as today: one typed in
   the dashboard, a scheduled job, a worker's result, a recovery turn. A Stop is still never a
   message, never trusted, and answered while a message is held (`_answer_held_stops`).

Limits: the memory in step 1 does not survive a gateway restart, so step 3 does not either. A turn
handed over again can answer a thread twice; the Bot's chat history shows what it posted. Whether
an app made from the Bots page gets Stop presses at all is **not tested**.

### 5.8 Bounds

A group is bounded by count and by size. At least one message always goes.

**What is measured.** A message's size is the length, in characters (Python `len`), of its text
after today's cut to 8,000 (`_TEXT_MAX` in `deliver.py`) and before the indent of 5.2. The host's
framing (the first line of 5.2, each header, the two-space indents) is not counted. So a message
that today's cut kept always fits the 8,000 of a group, and the bounds measure message text, not
the whole prompt. **read in code** for the cut.

| Bound | Value | Where it lives |
|---|---|---|
| Messages in one group | **5** by default, 1 to 50 | the setting `channel_servers.join_waiting_max_messages` |
| A large message | more than **2,000** characters | a constant in `channel_host/shim.py` |
| Characters in one group | **8,000** in all | a constant in `channel_host/shim.py`, equal to `_TEXT_MAX` |

1. **A large message runs alone.** It is never in a group with another message. At the front of what
   waits, it is a group of one. Behind other messages, it ends their group, and it goes alone in the
   next turn; the messages behind it form the turn after. So order holds.
2. **The message that would pass a bound ends the group.** When one more message would make the
   group 6 messages (at the default), or more than 8,000 characters, the group ends before it. That
   message is not cut and not dropped: it stays in the server's queue, unacked, and is the first
   message of the next group.
3. Past a bound, the rest stays in the server's queue, unacked, in order. It forms the next group
   when this turn ends. Nothing is dropped or cut by this design. The server's own bound stays:
   10,000 waiting events, oldest dropped past it (`MAX_PENDING`).

Why these numbers:

- **5 messages.** A first, small change. The largest backlog seen was 132 messages (**seen in logs
  (review)**); 5 makes that 27 turns, not 132. Fewer headers per turn means fewer chances to answer
  in the wrong thread (5.5) and fewer people touched by one failed or stopped turn.
- **8,000 characters in a group.** A group never holds more message text than one message may hold
  today. Its framing adds one header line per message, at most 5 at the default; the turn's
  message text is never larger than a turn with one message can carry now.
- **2,000 characters for a large message.** A quarter of the group's size. Five short messages fit
  in one group of 8,000; one long message gets a turn, and the model's full attention, of its own.

**The count is a setting.** Models get better at answering many threads from one turn, so the count
should be raised later without a code change. The setting follows how `channel_servers` keys are
named and read today:

- Key `channel_servers.join_waiting_max_messages` in `config.json`, an integer, default 5. A new
  field of `ChannelServersConfig` in `config/sections_channels.py`, with its label and help text in
  `_meta(...)`, so Settings shows it, as `channel_servers.webhook_inbox` is shown.
- Range 1 to 50. 1 gives one message per turn, as with the switch off. 50 is the most one poll page
  can hold (`PAGE = 50`, now in `kirocrew_channel_kit/inbox.py` at `243bd81961`), and a group
  comes from one page (5.1). The load path clamps a stored value out
  of range and logs it, through `SectionReader.read` with a bounds pair, as
  `browser.windows.max_open` does (`WINDOWS_MAX_OPEN_CAP`). The dashboard's write path refuses it,
  through an `{"type": "int", "min": 1, "max": 50}` entry in `_EDITABLE_CONFIG`
  (`dashboard/core_config_schema.py`).
- Read per delivery from the live config, as the switch is (section 7). No restart.

**The size bounds are not a setting.** They are tied to `_TEXT_MAX`, a code constant that the rest
of the host is sized for. A larger group size would let a turn's prompt grow past what one message
can be today; that is a change to `_TEXT_MAX` too, and needs its own review. A model that answers
more threads well is helped by a larger count, not by larger messages. So the one setting is the
count, which test 12 tunes. All three numbers are a first guess, to be tuned by test 12.

### 5.9 What stays as it is

- **The server, in both builds.** The Python build (`src/kirocrew_channel_slack`) already gives the
  host the page, the per-event cursor, the ack and the `live` list. The Rust build
  (`channel-servers/slack-rs`) has the same page, cursor, ack and Stop query (`PAGE`, `Inbox::poll`).
  It sends no `live` list and no MAC, so every message is untrusted today, and a group there is one
  untrusted turn. **read in code**; the Rust build was not run.
- **"Nothing to do" turns.** Every channel message from a listed person still reaches the Bot,
  mention or not. One side effect: such messages that arrive while the chat is busy now cost one
  turn together. The review counted 154 such turns in one day at 4.4 s each (**seen in logs
  (review)**); how many would have shared a turn is **not tested**.
- **The first visible sign.** The host and the server still post nothing on their own.
  Synced to main `1797089ac4`: one automatic line exists now. When a turn a Slack message started
  raises a card, the host posts one line in that message's thread (`card_notice.note_card`). The
  turn remembers one thread, the one `boot.deliver` gave `card_notice.note_turn`. Which thread a
  group's card line goes to is open (section 12).
- The MCP events wake (`SpecEventsShim`) and Kiro bot messaging (`routing.Delivery`).

## 6. Work in flight

| Work | What it is | How this design sits with it |
|---|---|---|
| The retry timer fix (on main at `1797089ac4`) | The wait starts again after each taken message; the shim wakes at turn end. | Done first. The group is formed at the wake it adds. |
| [#56201](https://github.com/kirodotdev/KiroCrew/issues/56201), open as [#56235](https://github.com/kirodotdev/KiroCrew/pull/56235) | The server's reconnect loop and catch-up reads. | Server files only. This design changes no server file. |
| [#56205](https://github.com/kirodotdev/KiroCrew/pull/56205), merged 2026-12-20 | A catch-up message read in the server's current run is proven live. | Changed which messages are trusted, in `socket_feed.py`. This design reads that answer and changes none of its files. With it, fewer cuts happen. |
| [#56097](https://github.com/kirodotdev/KiroCrew/pull/56097), [#56102](https://github.com/kirodotdev/KiroCrew/pull/56102) | Open: a listed sender granted nothing gets a read-only session of their own; the owner grants roles from the Bot's own app. | They edit `boot.py` and `deliver.py`, as this build will. Whichever lands second rebases. Decision 4 is the one shared rule. |

## 7. Rollout and compatibility

- Inside the `slack_v2` Feature Preview, which is off by default.
- Its own switch: `channel_servers.join_waiting_messages`, read per delivery from the live config, as
  `boot.workflows_on` reads its switch. No restart.
- Its count: `channel_servers.join_waiting_max_messages`, default 5, 1 to 50, read the same way
  (5.8). Raising it needs no code change; each raise is checked with test 12 first.
- Off (the default in the first build): today's code path, unchanged. On: the default from the
  second build, once test 12 passed (decision 3).
- No stored format changes: the cursor file, `inbox.json`, the poll answer and the chat's rows stay.
  No grant widens: every message keeps the mark it has today (5.4).

## 8. Tests

On the fake Slack with a scripted model, unless said otherwise. Names are the proposed test names.

1. `test_five_messages_at_once_all_start_within_one_turn`: the owner's case. Five messages, 4 s of
   work per turn. Target: the last has started by 5 s; at most two turns. Baseline with the timer
   fixed: near 16 s, five turns. Today: 61.6 s (**ran it (review)**).
2. `test_group_keeps_arrival_order_across_threads_and_dms`.
3. `test_group_is_cut_where_the_mark_changes` (listed live, read back after a restart, a press),
   and `test_untrusted_message_never_shares_a_trusted_turn`.
4. `test_cursor_moves_once_per_group_after_the_chat_saved`, and
   `test_refused_group_moves_nothing_and_comes_again`.
5. `test_group_never_joins_the_chats_own_queue`.
6. `test_page_of_only_skipped_events_moves_the_cursor`.
7. `test_each_message_is_delivered_once_across_a_host_restart_and_a_server_kill`.
8. `test_group_stops_at_the_count_setting_and_at_8000_characters` (default 5, and a set value),
   `test_message_over_the_size_bound_starts_the_next_group`,
   `test_large_message_runs_alone_and_keeps_order`, and
   `test_count_setting_out_of_range_is_clamped_to_1_to_50`.
9. `test_stop_ends_only_a_turn_that_holds_its_thread` (a top-level message, a thread, a DM),
   `test_stop_hands_the_other_threads_over_only_when_it_cancelled`, and
   `test_stop_after_a_group_message_on_the_page_stops_nothing`.
10. `test_a_typed_header_on_a_new_line_is_indented` (with `\r`, U+2028 and U+0085 too).
11. `test_switch_off_is_one_message_per_turn`, and `test_rust_page_is_one_untrusted_turn`.
12. A probe with a real model, not in CI (it needs the owner's sign-in): 20 groups of 3 to 5
    messages across threads and DMs. Pass: no reply in a wrong thread. It also counts messages with
    no answer and how long a turn with several messages takes; on the fake a turn takes 4 s whatever
    it holds. The verdict is written into this document.

## 9. Build plan

The retry timer fix was its own small pull request and is on main at `1797089ac4`. The
four decisions of section 11 stand; the open points of section 12 are answered before PR 1. Both wait for this document to be on main.

| PR | What | Size guess | Exit |
|---|---|---|---|
| 1 | The group: sections 5.1 to 5.4, 5.6, 5.8, the switch (off), the count setting, the spec text. Files: `channel_host/shim.py`, `boot.py`, `deliver.py`, `host.py`, `config/sections_channels.py`, `dashboard/core_config_schema.py`, their tests, `channel-host.md`. | 250 lines of code, plus tests | Tests 1 to 8, 10 and 11 pass. With the switch off, the existing channel host tests pass unchanged. |
| 2 | The Stop rule (5.7), test 9, the probe (test 12), and the default on. | 120 lines of code, plus tests | Test 9 passes; the probe's verdict is in this document; `status` is updated. |

## 10. What the breaker found

A fresh sub-agent that saw this document and not the reasoning behind it made one attempt to break
sections 4 to 9 against the code. It found eight breaks. All are fixed in the text above. It found
no way to a grant wider than the record. Of eight "read in code" claims it checked, two were wrong
in part (the queue edge, and when the cursor is saved); section 2 and 5.6 now say so.

| # | What broke | Fix in the text |
|---|---|---|
| 1 | On an idle chat whose own queue holds work, a group joined that queue and the cursor moved. A restart could then drop the group or park it as an unsent card. | 5.1 step 5: the group is start-only and never joins the chat's queue. |
| 2 | A Stop pressed in the Bot's reply thread did not match the top-level message that opened it. | 5.7 step 1: a message with no thread counts as the thread of its own id. |
| 3 | A Stop behind a message on one page ended the group and then cancelled that group's new turn. | 5.1 chart, 5.7 step 4: such a Stop stops nothing, as today. |
| 4 | The hand-over fired when the Stop had cancelled nothing, so threads were answered twice. | 5.7 step 3: only when the press did cancel the turn. |
| 5 | A page of only skipped events had no cursor rule, so it could come back forever. | 5.1 step 4. |
| 6 | A fake header on a new line still worked in a turn with one message. | 5.2: the indent applies to every turn, on every kind of line break. |
| 7 | The Stop rule did not say it ends with the first turn of the work. | 5.7 step 6. |
| 8 | A Stop left its own thread's waiting message alive, and the hand-over line did not name the stopped thread. | 5.7 steps 3 and 5. |

## 11. Decisions on the four questions

Decided 2026-12-20 by Joe Guo (maintainer, @iamwhatever), after he read the questions with a pick
and another answer for each. His words: "Go with your four picks". So each pick below is the rule.

1. **Bot with `*`: a listed person and a `*`-only person write while the chat is busy.** Decided:
   cut, so each keeps today's mark (5.4). Cost: on such a Bot a group can shrink to one message, as
   today. Not taken: one turn, untrusted as a whole, where a stranger who writes at the right moment
   takes Trust away from the listed person; and one turn under Trust, which would widen the record.
2. **Stop.** Decided: a Stop ends a channel turn only when the turn holds its thread, and the other
   threads' messages come again (5.7). Cost: a listed person can no longer stop the Bot from an
   unrelated thread; the dashboard's Stop still does. Not taken: any heard Stop ends the turn.
3. **Default.** Decided: its own switch, off in PR 1, on in PR 2 after the probe with a real model.
   Not taken: on from PR 1.
4. **A group with the owner's message and another person's (#56102).** That pull request lets a
   turn the owner's own message opened change roles. Decided: a group counts as opened by the owner
   only when every message in it is the owner's. Cost: a grant the owner sends while others write
   may have to be sent again.

**Change of 2026-12-29, before any build.** The owner asked for three rules on the bounds, and 5.8
now holds them: a group is bounded by size as well as count, and a large message runs alone; the
count drops from 20 to 5 for a first, smaller change; the count comes from a setting, so it can be
raised as models improve. The size bound of 32,000 characters became 8,000, with 2,000 as the
large-message line. The four decisions above are unchanged.

**Synced to main on 2026-12-29.** Sections 2, 5.1, 5.2, 5.4, 5.5, 5.7, 5.9, 6, 9 and test 3 now also say what
main `1797089ac4` does, where it changed after this document's audit. Those notes describe code
and decisions; they change no decision above.

## 12. Not checked

- **Open after the 2026-12-29 sync.** Main changed under five parts of the design. Each needs a
  design answer before PR 1; none is answered here:
  1. The Slack path hands `_take` one stream frame per call (section 2). How the host gathers the
     frames of one server read into a group, and when it knows that read has ended.
  2. A turn now holds one reply destination for the 2026-12-26 reply grant (5.5). What a group of
     messages from several conversations carries.
  3. A row now holds one sender's `[SLACK SENDER]` block (5.2). What a group of several senders
     carries.
  4. A Stop now withdraws its own thread's waiting messages (5.7). How 5.7 step 5 fits with that.
  5. A turn now remembers one thread for its card line (5.9). Which thread a group's card line
     goes to.

- Nothing here was run. Every "today" number is the review's.
- A real model and real Slack: how well a Bot answers several threads from one turn, how long such
  a turn takes, and whether a model honours the indent of 5.2.
- The bounds of 5.8 (5 messages, 8,000 and 2,000 characters) are a first guess; no turn was
  measured at them.
- The second-turn window in 5.6. Closing it needs the chat's saved row to carry the cursor, so a
  restart can read it back. Left out to keep the first build small.
- How the chat's own recovery treats a failed turn that holds a group, and whether a Stop of the
  Bot's turn also stops the workers it started.
- What fields Slack sends with a Stop press. The Rust server's socket and catch-up code.
- Pull requests #56097, #56102 and #56205 were read as descriptions, not as code.
