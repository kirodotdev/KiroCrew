---
title: Bot chat context cap -- an opt-in cold-cache trim for a Bot's own KAS chat
status: draft
author: jingchaodev
created: 2026-12-09
last-audited: 2026-12-09
audited-at: 3e48ca08da
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Bot chat context cap

- Status: draft. Nothing built on main. Acceptance requested from a maintainer.
  It asks for the design sign-off that the
  [2026-11-22 decision](../decisions/2026-11-22-a-bots-heartbeat-cannot-reset-its-conversation.md)
  says a widening of that rule needs (section 4).
- Extends [rfc-conductor-context-cap.md](rfc-conductor-context-cap.md) to one
  more scope, the way [rfc-worker-context-cap.md](rfc-worker-context-cap.md)
  extended it to workers. That RFC's sections 2 and 10 leave "other crewmates"
  to a later RFC; this is that RFC for a Bot's own chat.
- Code read at `3e48ca08da`.

## Summary

Add `session.bot_context_cap`, off by default. When an operator turns it on, a
Bot's own KAS chat gets the conductor cap's cold-cache trim, with its own
250K-token line. Every dashboard turn in that chat is checked, a Heartbeat or
check-in wake included. With the switch off, nothing changes.

## 1. Problem

A Bot's own chat runs on `kirocrew-mate-conductor`. Neither
`session.context_cap` (`kirocrew-conductor` only) nor `session.worker_context_cap`
(`kirocrew-worker` only) reaches it, and KAS summarizes only at 80% of the
window. Measured on the author's install over one week:

| Bot chats on KAS, one week | Value |
|---|---|
| Context per wake, mean | about 505K tokens |
| Heartbeat wakes that started after the 5-minute prompt cache expired | 915 of 1,057 |
| Cache write on each of those wakes | about 500K tokens |

With the price fit in rfc-worker-context-cap.md section 1 (0.048 + 0.452
credits per 100K tokens, plus 0.802 per 100K when the cache is cold), a cold
first request costs about 6.4 credits at 505K and about 1.9 at 150K.

## 2. Goals and non-goals

Goals:

- An operator can bound a Bot chat's context the way a goal conductor's is
  bounded: no model call, no wait inside a turn, the transcript kept whole.
- Off by default, and byte-identical behaviour while off.

Non-goals:

- Any change to `reset_conversation`: it stays refused on a turn no person
  sent, with the same reply.
- A Bot's workers (`kirocrew-mate-worker`), sidebar chats, channel sessions with
  no dashboard chat, and Bots bound to a shared agent template, whose chat does
  not run `kirocrew-mate-conductor`.
- A trim on a warm cache, a configurable line, a Settings page control, or any
  change to KAS's own compaction.

## 3. Design

The conductor cap's check, holds, damping guard and seed stay as they are
(rfc-conductor-context-cap.md sections 3.2 to 3.5, as amended 2026-11-03). Three
things are new:

| Part | Value | Why |
|---|---|---|
| Switch | `session.bot_context_cap`, boolean, default `false` | the same shape as `session.worker_context_cap`; read at each turn start |
| Scope | the live KAS session runs `kirocrew-mate-conductor` | a Bot chat's slot names the Bot, not an agent, so the slot checks the other scopes use cannot see it; `read_effective_agent` names the agent the session started on |
| Line | 250K tokens | a trim lands near 150K (LOW) and the damping step is 50K; 250K is LOW plus two steps, so a Bot chat keeps 100K of new conversation between trims, twice a goal conductor's; it stays under the worker's 300K |

The rule is Rule B: a Bot chat over 250K whose previous turn ended 300 s or more
before is trimmed at that turn's start. A warm cache is never trimmed. The seed
is the conductor's: the trim note, the session-ledger snapshot, the tool-result
pointer list and the newest messages as text, up to about 90K tokens.

## 4. The recorded rulings this revisits

Two rulings by Bolin Chen (maintainer) bear on this scope:

1. **2026-11-22: a Bot's heartbeat cannot reset its conversation.** The decision
   refuses `reset_conversation` on a turn the gateway starts in a Bot's chat, and
   its evidence says that letting a turn no person sent reset a conversation
   needs a maintainer's design sign-off
   ([#37072](https://github.com/kirodotdev/KiroCrew/issues/37072#issuecomment-7073092704)).
   The trim ends the KAS conversation with the same teardown,
   `discard_conversation(replay=True)`. So with the switch on, a Heartbeat wake on
   a cold cache starts on a new session. That is the widening this RFC asks to
   be signed off.
2. **#18931: on KAS, Crew keeps the engine's own compaction thresholds.** The
   conductor RFC (section 4) and the worker RFC revisited it for their scopes.
   This RFC asks the same for Bot chats, for the same reason: KAS's 80% line
   sits far above where a cold request is cheap.

What makes the trim different from the reset that stays refused:

| | a reset, if a wake could call one | the trim |
|---|---|---|
| Who chooses | the model, inside an unattended turn | the operator, ahead of time, in `config.json`, which the agent sandbox mounts read-only |
| When | whenever the model calls it | only on a cold cache over 250K, when the next request writes the whole cache again anyway |
| What the model keeps | a normal cold start's replay | the trim note, the ledger snapshot, tool-result pointers and up to about 90K tokens of the newest messages |

The trim also waits while a question card or approval is pending, sub-agents
are attached, a reset is queued or another turn holds the session.

The Bots guide line "A wake cannot reset the bot's conversation" gains a clause
for the switch. Whether the acceptance is recorded as a decision entry that
supersedes the 2026-11-22 one or one beside it is the maintainer's call, since
the tool rule stays as it is.

## 5. Alternatives

- **The Bot's own "Summarize old messages at" threshold** (#37131), the route the
  2026-11-22 decision names. It works on KAS today through the engine's
  `_kiro/session/compact` verb. Each run is a model call that keeps only a
  summary. The conductor RFC (section 4, point 2) measured KAS's summarization at
  77 s to 404 s inside a turn, landing at 32K to 50K whatever the target, and the
  verb timed out at 300 s in its probe. It stays available beside the cap.
- **Trim only on turns a person sent.** No ruling is touched, but the measured
  cost is in Heartbeat wakes, and a Bot that works unattended for days would
  never be trimmed.
- **A longer cache life.** KAS exposes no cache-life setting (conductor RFC
  section 4, point 3).

## 6. Plan

One implementation PR, after acceptance: the key in `config/sections_session.py`
and the loader, the scope branch and `CONTEXT_CAP_BOT_TOKENS` in
`dashboard/chat_turn/context_cap.py`, tests, the user doc rows
(`configuration.md`, the Bots guide line) and the module specs.

Exit criteria, each testable:

- With the switch on, a Bot chat over 250K whose previous turn ended 300 s or
  more before starts that turn on a new KAS session seeded as the conductor's.
- A warm Bot chat, or one at or under 250K, keeps its session.
- With the switch off, no Bot chat changes behaviour, and the two other caps
  neither reach a Bot chat nor are reached by its switch.
- A slot that names a Bot but whose session runs another agent is out of scope.

## 7. Backward compatibility

The key is new and off by default. Off, a Bot chat leaves the check before any
session change, as today. A config that sets the key keeps loading after a
revert: the loader keeps an unknown key and logs it.

## 8. Security

The switch lives in `config.json`, which only the operator writes: the agent
sandbox mounts it read-only, and no change card or Settings control writes the
key, so a Bot cannot turn it on or ask for it with a card. No trust boundary
moves: the trim reads the agent of a session the gateway itself started, and it
changes nothing the person sees in the transcript.

## 9. Open questions

- The line: 250K follows from the marks above. A maintainer may prefer the
  conductor's 200K or the worker's 300K.
- Whether the 2026-11-22 entry is superseded or a new entry stands beside it
  (section 4).
