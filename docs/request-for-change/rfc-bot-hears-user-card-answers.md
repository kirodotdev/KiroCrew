---
title: A Bot wakes for one turn when the user answers its card or runs its command
summary: "Decided 2026-11-16 by the repository owner (buluoray) and shipped in [#32182](https://github.com/kirodotdev/KiroCrew/pull/32182), merged 2026-11-17. A Bot's own thread gets one hidden `[User action]` turn, once idle, after the owner answers its card or uses Run in terminal on its command (`dashboard/mate_user_actions.py`, queued by `dashboard/mate_thread_wakes.py`); the card lines point to `[CHANGE CARD RESULTS]` instead of repeating it. Verified at `c157748343`. Amended 2026-12-24 on maintainer bolichen97's [answer on #58068](https://github.com/kirodotdev/KiroCrew/issues/58068#issuecomment-8015946504): in every chat but a Bot's own, the agent continues by itself when a terminal command the user ran ends (`dashboard/terminal_run_wake.py`). Amended 2026-12-28 with the agent self-change design: in every chat but a Bot's own, a card's Apply, failed Apply or Undo continues the chat the same way (`dashboard/card_continuation.py`)."
status: implemented
author: buluoray, with kirocrew-worker
created: 2026-11-16
last-audited: 2026-11-20
audited-at: c157748343
doc-pr: 32182
implementation-prs: [32182, 56842]
tracking-issues: [58068]
supersedes: []
superseded-by: []
---

# RFC: A Bot wakes for one turn when the user answers its card or runs its command

Status: implemented, the amendments of 2026-12-24 and 2026-12-28 below included. The repository owner (buluoray) decided on 2026-11-16 to
keep this behaviour and to record it here, in the same pull request that builds
it ([#32182](https://github.com/kirodotdev/KiroCrew/pull/32182)), which merged
on 2026-11-17 (`dashboard/mate_user_actions.py`,
queued by `dashboard/mate_thread_wakes.py`). Every code reference was read at
`e1d7ff2428` with #32182 applied.

Related: [`rfc-crewmate-goals.md`](rfc-crewmate-goals.md) (its §3.8 wakes a Bot
after a goal or milestones card, and keeps a goal card's Undo silent; this RFC
keeps that rule) and [`rfc-crewmate-heartbeat.md`](rfc-crewmate-heartbeat.md)
(its §3.2 has the Bot hear a card's ending at the start of its next turn; this
RFC adds a turn for that ending and keeps the milestones card's Decline silent).

## 1. Problem

A Bot often needs the user to do something before it can go on: apply a
setting, a schedule or a tool grant on a card, or run a command it handed over.
Today most of those answers start no turn.

- Only the goal, milestones, capabilities, tool-access and page-offer cards wake
  the Bot when applied. Every other card kind (`setting.change`,
  `schedule.create`, `crewmate.update`, `mcp.*`, `secret.save`, ...) starts no
  turn on Apply, and no kind starts one on Decline or Undo.
- The outcome reaches the Bot only as a `[CHANGE CARD RESULTS]` block on its next
  turn, and the user has to start that turn.
- Run in terminal (a shell code block or a run-it-yourself card) tells the Bot
  nothing at all, ever.

So the Bot sits idle after the user answered, and the user has to type "done" or
"I declined it" to get the work moving again.

## 2. Decision

### 2.1 What wakes which Bot

| User action | Bot told | Note line |
|---|---|---|
| Apply, Decline or Undo on a card the Bot raised in its own thread | that Bot's own thread | one short line; the facts come from `[CHANGE CARD RESULTS]` (§2.3) |
| Undo pressed but refused or failed | that Bot's own thread | its own line: the change is still in place |
| Apply pressed again after a reported failure, and it failed again | that Bot's own thread | its own line, with the error |
| Run in terminal on a command from the Bot's own main transcript: ran, copied, or did not run | that Bot's own thread | its own line, with the source and the reason |

Exceptions, kept from the earlier RFCs:

- A card whose apply already wakes the Bot (goal, milestones, page offer,
  capabilities, tool access) marks the request `REQ_CARD_OWN_WAKE`, so that
  apply sends no second note.
- A `crewmate.goal` card's Apply and Undo send nothing (`rfc-crewmate-goals`
  §3.8). Its Decline and a failed Apply or Undo do.
- A `crewmate.key_results` (milestones) card's Decline sends nothing; the Bot
  hears it once through `[CHANGE CARD RESULTS]` (`rfc-crewmate-heartbeat` §3.2).

Nobody else is woken: not the main assistant, a worker, an app, or another Bot.
A card raised outside a Bot's own pinned thread sends nothing.

**What a run printed (amended by #56842, at a maintainer's request: [decision](https://github.com/kirodotdev/KiroCrew/pull/56842#issuecomment-7938234528)).** A Run in
terminal that names its new tab is watched until it ends, and its exit code and
output tail reach the chat the command came from: a Bot's own thread in the
line above, and every other chat (a plain chat, a conductor mode root, a
folder's conductor, a worker) as pending context for its next turn, which
started no turn until the [2026-12-24 amendment](#amendment-2026-12-24-any-other-chat-continues-by-itself-when-the-command-ends). The request carries the slot of the transcript it came from
(`RunInTerminalOriginSlot`, which every chat pane now sets to its own slot), and
only the host's own slot reports; a side chat, another slot's window, a reply
thread or an app embed still runs but sends nothing. A copied or failed run
sends no output, and only a Bot's own thread hears that.
Expiry, a closed chat's card retirement and hiding a
finished card are not the user's answer and send nothing.

### 2.2 One turn

Each answer becomes one line queued on the thread that owns the card or command
(`mate_thread_wakes.queue_user_action`). The thread's existing flush sends every
queued line as ONE hidden `[User action]` turn, and only once the thread is
idle. It never steers a running turn. A thread holds at most
`MAX_PENDING_LINES` (12) lines; past that the oldest is dropped, and the turn
says once how many earlier answers it does not list (`user_action.dropped`).

### 2.3 What the wake turn carries

The turn opens with `[User action]` and the shared `wake.preamble`, then the
queued lines, then a short guidance line. The guidance says these are facts
about what the user already did, not a new request.

A hidden turn already carries `[CHANGE CARD RESULTS]` for every card outcome the
Bot has not heard (`turn_dispatch_gates.py`, `take_unreported`). So a card line
does NOT repeat the card's title, kind, status, result or error: it is one fixed
line (`user_action.card_answered`) that points the Bot at that block, queued once
however many cards were answered. Two card outcomes the block cannot carry keep
their own line naming the card: an Undo that was refused or failed (the card's
status does not change), and an Apply that failed again after its first failure
was reported (the status repeats one already heard). Run in terminal has no
block, so its lines carry the facts.

## 3. Cost and loop limits

- **Who can start it.** Only the owner's own action in the dashboard: a card
  step on the card routes, or `POST /api/chat/slots/{slot}/terminal-run`, which
  is owner-only and refuses app tokens. The Bot cannot press its own card or
  report its own command run, so a Bot's own actions wake nothing.
- **No chain of wakes.** The wake turn is a hidden gateway turn. Nothing it does
  queues another `[User action]` line: a card it raises in that turn waits for
  the user's next press, and that press is a new human answer.
- **One turn per idle point.** Many answers while the Bot is busy become one
  turn, not one each. A busy thread waits.
- **Cost.** At most one extra model turn per idle point that follows a real user
  answer. A user who answers nothing costs nothing.

## 4. Alternatives rejected

| Option | Why not |
|---|---|
| Keep today's behaviour | The Bot stays idle until the user nudges it, which is the hand-holding a Bot's thread is meant to remove |
| A per-Bot or global setting to turn it off | Nobody asked for one; it can be added if users report unwanted turns |
| Steer the running turn | A steer interrupts work in flight; waiting for idle keeps the turn whole |
| Repeat the card facts in the note | `[CHANGE CARD RESULTS]` already carries them in the same turn; two copies drift apart |
| A new channel for these notes | `mate_thread_wakes` already delivers worker reports and upgrade notices this way |

## 5. How to undo it

Revert the pull request that ships it. Its parts are additive: the
`mate_user_actions` module, the `terminal-run` route, the `queue_user_action`
queue in `mate_thread_wakes`, the `_note_card_step` hook in `change_cards`, the
frontend report in `useRunInTerminalBridge`, and the `user_action.*` prompt
strings. With them gone, card outcomes reach the Bot only through
`[CHANGE CARD RESULTS]` on its next turn, as before.

## Amendment 2026-12-11: no tool-access card

Owner decision 2026-12-11 removed the per-Bot Dynamic capabilities switch and
with it the tool-access (Preview opt-in) card. The cards whose apply wakes the
Bot are the goal, milestones, capabilities and page-offer cards.

## Amendment 2026-12-24: any other chat continues by itself when the command ends

Accepted and built by the change that closes
[#58068](https://github.com/kirodotdev/KiroCrew/issues/58068)
(`dashboard/terminal_run_wake.py`); it replaces the "no turn" of section 2.1.
Maintainer bolichen97 answered ["yes"](https://github.com/kirodotdev/KiroCrew/issues/58068#issuecomment-8015946504)
on 2026-12-24 to a question that asked for the decision and the limits below. The
design notes were not in that question; a maintainer's approval of the pull request
that adds this amendment accepts them. Decision entry:
[2026-12-24](../decisions/2026-12-24-the-agent-continues-by-itself-when-a-terminal-command-the-user-ran-ends.md).

**Decision.** In every chat except a Bot's own, when a command the user ran from the
chat ends (the run-it-yourself card, a code block's Run button, or `!`), the agent
continues by itself, with one new turn that carries the output. This is the default,
with no setting.

**Limits.**

- One turn per run, started once the chat is idle. Runs that end close together share
  one turn. If the user writes first, their message carries the output and no extra
  turn starts.
- No turn after Stop, at a usage limit, in a closed chat, after a gateway restart, or
  when the terminal tab is closed before the command ends.
- The turn uses the chat's own approval mode. In a chat on Trust or YOLO, the agent can
  therefore act on the output without asking, within what the
  [2026-12-21 entry](../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)
  still asks for. The output is marked as untrusted data and approves nothing itself.
- A Bot's own chat keeps the delivery of section 2.1.

**Design notes.**

- Only a command a person runs starts the turn. The agent's own shell commands, nudges
  and scheduled turns never do, and a turn this starts cannot start another: a command
  it offers waits for the user's click.
- A long command continues the chat when it really ends. After 120 seconds its output
  so far is queued with no turn, and its end is watched for one more day.
- A command the user types an answer into is still waited for. Its output is read only
  up to that typing.
- "After Stop" is about a command already running when the user pressed Stop. One
  started after it continues the chat as usual, and in a dashboard chat the user's next
  message lifts the hold for a command that is still running. A conversation reset while
  a command runs gets neither its output nor a turn.
- A command whose output cannot reach the chat starts no turn: one that was copied or
  did not run, one in a tab the gateway cannot read, one whose end the terminal does not
  show, and output held back because it looks like a credential.
- It reuses the way a finished workflow continues its chat, and the chat shows a folded
  note that the command finished.

## Amendment 2026-12-28: every other chat continues by itself after a card's answer

Accepted with the agent self-change design: its RFC (`rfc-agent-self-change`) and the
decision entry of 2026-12-28 that every change to Kiro Crew itself is a card a person
presses in every mode, both added by the pull request that lands that design. Built
by `dashboard/card_continuation.py`; it replaces "A card raised outside a Bot's own
pinned thread sends nothing" of section 2.1.

**Decision.** In every chat except a Bot's own thread, when a person presses a card
the chat raised and it applies, partly applies or fails, or they press Undo and it
undoes, the agent continues by itself, with one hidden `[Change card result]` turn
that reads the outcome from `[CHANGE CARD RESULTS]`. Decline starts no turn: the
person is there, and their next message carries it. A Bot's own thread keeps
section 2.1.

**Limits.**

- One turn, started once the chat is idle. Answers close together share it. If the
  person writes first, their message carries the results and no turn starts.
- No turn after a Stop pressed since the answer (in the chat or in the channel thread
  linked to it), at a usage limit, in a closed or replaced chat, or while the gateway
  stops.
- An Undo that was refused or failed, and an Apply that failed again after its first
  failure was reported, start nothing: the block has nothing new to say, and the card
  itself shows it.
- An apply whose route already woke the chat (`REQ_CARD_OWN_WAKE`) starts no second
  turn.
- The turn is the gateway's, not a person's request, and it uses the chat's own
  approval mode, as the 2026-12-24 amendment's does.

**Design notes.** The idle wait, and the rule that it never runs into a turn, a queued
message, an open approval or a Pause, is the 2026-12-24 amendment's, now shared by
both in `dashboard/gateway_wake.py`.
