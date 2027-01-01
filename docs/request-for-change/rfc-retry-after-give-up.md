---
title: Retry after a give-up — an opt-in, bounded retry of a chat turn that ended on a transient failure
summary: "Nothing built; it changes no code. Acceptance requested from a maintainer. Verified at `fe4d56725e`: a dashboard turn whose retries before the first token run out on a provider 5xx or a connection failure ends on the plain `Error:` card with no structural mark (`_on_acp_error_card` in `dashboard/chat_turn/turn_failures.py`), and no caller of `continue_slot_turn` or `start_resume_all` is started by a give-up row. Proposes an opt-in retry through the Resume path after two endings, only for a request that has produced no reply and no tool row, at most twice per chat until a person acts, behind a key that ships off. Nothing acts at boot, and decision D1 of [rfc-subagent-wakes.md](rfc-subagent-wakes.md) is unchanged."
status: draft
author: hickoxd
created: 2026-12-31
last-audited: 2026-12-31
audited-at: fe4d56725e
doc-pr: 63197
implementation-prs: []
tracking-issues: [63196]
supersedes: []
superseded-by: []
---

# RFC: Retry after a give-up

**Status:** draft. Nothing is built, and this document changes no code. It asks a
maintainer to decide whether the gateway may retry a chat turn by itself after its own
recovery gave up, and within what bounds. Code read at `fe4d56725e`. It carries forward
one part of [#20750](https://github.com/kirodotdev/KiroCrew/pull/20750), now closed: the
retry after an error. It proposes nothing at boot and nothing after a crash, and it
amends no other document. It is an RFC because it lets the gateway start a turn with
nobody present, which an automated review note on #20750 called "a permission-path
change, so a maintainer should sign off".

## 1. Summary

One change, behind a key that ships off.

When a turn a person started ends because the gateway's own recovery ran out on a
failure that a later attempt can cure, the gateway waits and then does what the Resume
control does. At most two such retries run per chat until a person acts in it.

Two endings qualify, and only for a request that has produced nothing: no reply and no
tool row since the person's message. Both are named by one structural mark, which the
row's writer sets from the transport's own tag and never from the words of the row:

1. the retries before the first token ran out on a transient provider error that is not
   a throttle;
2. the session start timed out on the shared runtime (`session_start_failed`), once.

The wait is a timer in the running gateway. A restart drops it, so nothing here acts at
boot. A message, a Stop, a Cancel or a closed chat ends it. With the key off, main
behaves as it does today.

It is built in two pull requests. The first adds the mark and changes no behaviour. The
second adds the retry.

## 2. What main does today

**Inside the turn.** A failed turn first goes through recovery of its own:

- A transient provider error before the first token re-prompts the same live session
  (`_on_acp_transient_retry` in `dashboard/chat_turn/acp_recovery.py`),
  `TRANSIENT_RETRIES` (3) times on a backoff. A connection failure keeps going past that
  count until `CONNECTION_RECOVERY_WINDOW_SECS` (300 s) after the first retry, with waits
  capped at `CONNECTION_RETRY_MAX_DELAY` (30 s) (`llm_helpers_parts/backend_errors.py`).
  A throttle waits on a longer curve of its own. On a Kiro backend, Kiro's per-user
  request limit does not use that count: a gate that ships on
  (`agent.request_limit_gate`) paces its re-sends on one budget of their own. When the
  attempts run out, a configured `agent.fallback_model` chain is tried
  (`_on_acp_transient_exhausted`).
- After the first token, a transient error gets one continuation
  (`_recover_posttoken_transient`), except Kiro's per-user request limit while that gate
  paces it: each such throttle continues the turn again.
- A dead agent process resets the session and replays the turn while its count is
  within `SESSION_RECOVERY_MAX_ATTEMPTS` (3) (`_on_process_died`, `recovery/ladder.py`).

**What the chat ends on.** When that recovery runs out, the turn ends on one error row
and nothing follows it. A probe over main's own table of error arms
(`test/test_chat_runner_turn_error_arms.py`), given in this document's pull request,
prints the rows at `fe4d56725e`:

| The recovery that ran out | The row | Structural mark in `meta` |
|---|---|---|
| the retries before the first token, on a provider 5xx | `Error: Internal server error` | none |
| no recovery: an error that is not retried (`terminal-acp-error`) | `Error: bad request` | none |
| the shared agent process kept dying | "The agent process this chat shares kept restarting — please retry." | `notice: shared_runtime_restarting` |
| the chat's own process kept dying, or the session stayed busy | "Session stuck — please start a new chat." | `notice: session_stuck` |
| the session was lost twice | "❌ Could not reconnect this chat's session. Send your message again, or start a new chat if this keeps happening." | `notice: session_reconnect_give_up` |

The first two rows have the same shape: nothing on the row tells a spent ladder from a
refused request. Only a throttle is named there, with `error_kind: "throttle"`
(`_on_acp_error_card` in `dashboard/chat_turn/turn_failures.py`). A session start that
timed out ends on a row of kind `session_start_failed` (`SESSION_START_FAILED_KIND` in
`dashboard/chat_utils_injected_rows.py`). So does a start whose reply was dropped as
oversize, which main's comment calls "a start that failed, never one a retry fixes"
(`acp/runtime_session_create.py`). In that table every arm that requeues nothing asserts
`record.successors == ()`: no turn follows the row.

The same rows can end a later cycle of one request. Main runs a request as a chain of
cycles: after output, a transient error queues a continuation as a new cycle, and a
dead process queues a replay or a continuation. When the retries before the first token
run out in such a later cycle, the chat ends on the same plain card, below the model's
partial reply.

**What the person is told.** A turn that ends on one of these rows also rings the bell:
a note on the channel `system.turn`, titled "⚠ A chat stopped", which Do Not Disturb
does not hold back (`_notify_turn_died` in `dashboard/chat_turn/turn_reply_seams.py`).
For the plain card it reads "The chat stopped with an error. Open the chat to see what
happened." A turn that a recovery arm re-queues rings nothing.

**What a person can do.** The turn reads as interrupted (`is_turn_interrupted` in
`dashboard/state_parts/transcript_rows.py`), so the composer offers Resume. Resume calls
`POST /api/chat/slots/{slot}/continue`, which queues one continuation and dispatches it
(`continue_slot_turn` in `dashboard/chat_api/continue_turn.py`). Typing a message works
too. Two rules already bound a repeat:

- After two `session_start_failed` rows in a row the endpoint refuses a third start
  (`session_start_repeat`), and the card offers a gateway restart in place of Resume.
- After a second spent ladder in a row with no output, `_on_acp_error_card` sends one
  tool-free prompt through a fresh session. Only if that one answers does it discard the
  chat's native conversation and re-queue the message once.

**What continues a chat with nobody pressing.** Main continues a chat by itself in
cases close to this one, each with its own bound:

- After a planned restart or an update, the boot resumes the chats the restart recorded
  (`resume_after_restart` in `dashboard/restart_resume.py`). It takes the record once and
  deletes it before it acts.
- After a crash, the boot wakes the idle parent chats that hold the notices of the
  sub-agent runs the crash cut (`wake_after_crash` in `dashboard/crash_wake.py`), at most
  twice per chat in 24 hours. It does not resume a chat whose own turn was cut
  (decisions D1 and D2 of [rfc-subagent-wakes.md](rfc-subagent-wakes.md)).
- After a usage limit resets, the gateway continues a chat once, and only when a person
  pressed "Continue automatically after <time>" on that card
  (`dashboard/limit_continue.py`: "Nothing is armed unless a person presses the button").
- After the turn that a background job's end started in an idle chat fails, the gateway
  starts one hidden turn in its place, which goes on from the notices the failed turn
  left (`dashboard/failed_job_turns.py`: "A job's end gives at most one such turn"). The
  failed turn answered no prompt, so none of the recovery above ran for it. The hidden
  turn has that recovery, and when it runs out the chat is told that Kiro Crew "does
  not try again".

None of the four is started by a recovery that ran out, and neither is any caller of the
two functions behind Resume. At `fe4d56725e` every caller of `continue_slot_turn` and
`start_resume_all` is one of these: the Resume route, the
image-repair route, the Resume-all run and its route, the hand-back after a conductor's
Pause all, the usage-limit continue, the boot resume, the crash wake, the session tools,
and the Slack code channel's Resume.

## 3. Problem

A chat that works on a long task with nobody watching stops at the first failure that
outlasts the recovery above. Unless something sends it a new turn (a person, a loop, a
conductor or a background job's end, for example), it stays stopped.

Main's own comments treat these failures as passing. One spent ladder "is plausibly a
momentary outage" (`_on_acp_error_card`). A session start that timed out is "host
weather", and "a retry CAN help here once" (`SESSION_START_FAILED_KIND`).

Two reports show what the wait costs:

- [#62308](https://github.com/kirodotdev/KiroCrew/issues/62308), opened 2026-12-29 by
  bolichen97: "A worker is at work and its turn ends in a backend error that outlasts the
  automatic retries (a throttle, a network cut). The worker is idle and can report
  nothing." And: "Nothing is lost, but the time is." That issue asks that the worker's
  conductor be told at once. A chat with no conductor has nobody to tell.
- [#38869](https://github.com/kirodotdev/KiroCrew/issues/38869), opened 2026-11-18 by
  jongaffen: a chat on a long task sat idle for hours after its loop's cycles failed.
  "The sign-in had recovered by 14:07Z: a typed "Continue" ran at once."

Neither report is a case this RFC would cure. #62308 is a conductor's worker that
stopped in the middle of its work, on a throttle or a network cut. #38869 is a loop, and
four of its five failed cycles were a sign-in failure. They show what a stopped chat
costs. They do not show how often the two endings of section 5 occur.

What is not known: how often a turn ends this way, and how often a retry some minutes
later would land. Nothing here was measured (open question 1).

The history. #20750 proposed this retry together with a resume at boot after a crash.
On 2026-11-07 buluoray
[noted there](https://github.com/kirodotdev/KiroCrew/pull/20750#issuecomment-6711614414)
that the planned-restart resume "does not cover crashes or retries". The crash half has
since been decided: D1 of rfc-subagent-wakes.md, accepted 2026-12-29 on
[#61756](https://github.com/kirodotdev/KiroCrew/pull/61756), keeps the Resume button for
a chat a crash cut. I found no decision that covers the retry half. The nearest are
[rfc-provider-throttle-queue.md](rfc-provider-throttle-queue.md), for throttles only, and
"Continue automatically" after a usage limit.

## 4. Goals and non-goals

### Goals

1. With the key on, a chat whose turn ended on a qualifying give-up continues by itself
   after a wait, unless something a person did since says otherwise.
2. The retry is bounded by a small count, visible in the chat and cancellable there.
3. No new way to start a turn. The retry is the Resume path, with every refusal that
   path already makes.
4. With the key off, nothing runs that does not run today.

### Non-goals

- **Anything at boot.** A chat a crash cut keeps its Resume button, as D1 of
  rfc-subagent-wakes.md decided. This RFC keeps no state across a restart, so it cannot
  resume one.
- **The chats a stop nobody chose cut.** That is
  [#53977](https://github.com/kirodotdev/KiroCrew/pull/53977) and its RFC
  [#53978](https://github.com/kirodotdev/KiroCrew/pull/53978), both open. #53977's own
  non-goals name the other side of this line: "No general retry or retry budget for
  interrupted turns (#20750)."
- **A throttle, or Kiro's per-user request limit.** rfc-provider-throttle-queue.md
  decides what a throttled turn does.
- **A usage limit.** "Continue automatically" covers it, armed by a person.
- **A model refusal, a sign-in, an unavailable model, a context overflow.** A retry does
  not cure them, or another decision owns them. The refusal fallback on unattended turns
  is one of three items that bolichen97's
  [decision on #13838](https://github.com/kirodotdev/KiroCrew/issues/13838#issuecomment-6905304711)
  of 2026-11-16 keeps for a design sign-off of their own.
- **Loops.** Whether a stopped loop restarts by itself is the parked request on #38869.
- **A conductor's workers.** Their conductor decides; #62308 tracks telling it at once.
- **Bot threads, channel chats, crons and sub-agents**, in this version.
- **A turn the gateway started for another reason** (a boot resume, a wake, a loop, a
  cron, the usage-limit continue). Each automatic path keeps its own bound, and they do
  not stack.
- **A request that has already produced output or run a tool.** That includes the
  ending where the agent process the chat shares kept restarting (open question 2).
- **A turn a person stopped.**

## 5. Design

### 5.1 Which give-ups qualify

A turn qualifies when all of this holds at its end:

- It ran at the top level of a chat on the chat page. A person's message or Resume
  started it, or an earlier retry of this kind did. The usage-limit continue does not
  count as a person's Resume here, although main starts its turn as a person's
  (`directive_user_origin=True` in `dashboard/limit_continue.py`): the rule reads how the
  turn was started, not that flag. Main records the caller on the audit line only
  (`via="usage_limit_reset"`), and the queue entry of the turn carries no mark of it. So
  the second pull request stamps that entry where the usage-limit continue starts its
  turn, through the `extra_meta` argument that `continue_slot_turn` already has.
- No Stop was pressed in it, by either signal the recovery arms already read
  (`_should_suppress_requeue`, `_stop_pressed`).
- The request has produced nothing. The transcript holds no reply and no tool row
  between the person's message and the give-up row. Otherwise the ending is a failure
  after output, whatever its row says, and it is not retried.
- It ended on one of two rows, and the row carries the mark:

| # | Ending | The row | Why a later attempt can land |
|---|---|---|---|
| E1 | the retries before the first token ran out on a transient provider error that is not a throttle | the plain card, with the new `error_kind: "transient"` | main's comment on this card: one such cycle "is plausibly a momentary outage" |
| E2 | the session start timed out on the shared runtime | the row of kind `session_start_failed`, with the new `error_kind: "transient"` | main's comment on the kind: "a retry CAN help here once: a cold start under load is host weather" |

To decide whether to arm, the retry reads one mark, `error_kind: "transient"`, and
nothing else on the row. Neither row has it today (section 2). The mark is stamped only
when the transport's own tag on the error says transient (the `transient` tag the
transport sets on the error or on its type) and neither that tag nor the classifier
calls the error a throttle. An error with no tag gets no mark. The classifier alone is
not enough, because `acp_error_is_transient` falls back to matching the words of the
message when the tag is missing.

The mark has two writers. `_on_acp_error_card` stamps the plain card. `_on_error` stamps
the `session_start_failed` row of a session start on the shared runtime, whose timeout
carries the tag on its type.

The same rule keeps two session starts out. A start whose reply was dropped as oversize
leaves the same row kind, and its error is not tagged transient, so it gets no mark and
is not retried. A start that times out on a dedicated client leaves the same row kind
and carries no tag today, so it gets no mark and is not retried in this version. The
shared runtime serves the default harness, so a default install is covered; a harness
that runs on its own client is the case left out. Today a row with a `kind` of its own
carries no `error_kind`; the first pull request makes the `session_start_failed` row the
one exception.

The list is closed. Everything else is not retried:

| Ending | Why not |
|---|---|
| a throttle, the per-user request limit | rfc-provider-throttle-queue.md owns it |
| a usage limit | "Continue automatically", armed by a person |
| "Session stuck — please start a new chat." and "❌ Could not reconnect this chat's session. …" | the row's own advice is a new chat or a new message |
| a failure after output or a tool call, in any cycle of the request | the continuation would run on a half-done turn with nobody watching (open question 2) |
| "The agent process this chat shares kept restarting — please retry." | it can end after output or tool calls, and by then main has already gone on with the request by itself (open question 2) |
| a session start whose reply was dropped as oversize | main's comment: "a start that failed, never one a retry fixes" |
| the "… — please retry." rows of a nested turn or of a dropped recovery | the same token is written when a Stop or a newer message ended the recovery, so the token alone cannot arm a retry (open question 3) |
| a sign-in, an unavailable model, a refusal, a context overflow, any `Error:` card with no mark | a retry cannot cure it, or nothing structural says that it can |

### 5.2 The wait and the retry

The mechanism is the one `dashboard/limit_continue.py` has for a usage limit, armed by
the gateway where that one is armed by a button:

1. At the end of a qualifying turn, with the key on and a retry left, the gateway arms
   one wait for the chat. It is a timer in the running gateway and holds the chat only
   weakly, so it does not keep a closed chat alive.
2. When the wait ends, the gateway checks under the slot's lock that the key is still
   on, that the chat is still the one armed, has started no turn since and still ends
   on the same row, and that no Stop was pressed since the wait was armed. Then it calls
   `continue_slot_turn` with `directive_user_origin=False` and
   `require_interrupted=True`.
3. The model receives the text main already sends for a resume that no person asked for
   (`_AUTO_RESUME_MSG`): the turn "is now continued automatically".
4. If that turn ends on a qualifying row again, step 1 runs again with the next wait.

The wait ends with nothing done when a person sends a message or presses Stop, Resume
or Cancel; when the key is turned off; when the chat is closed, is a relay archive, or
is held by a conductor's Pause all; and when the gateway shuts down. Apart from Stop and
the key these are the conditions `limit_continue` checks today (`_may_continue`).

No turn runs during the wait, so the two Stop signals of 5.1 have nothing to compare
with. The wait therefore keeps the slot's and the session's stop generation as they
stood when it was armed, and a change in either ends it. `_on_acp_error_card` guards its
tool-free prompt the same way.

### 5.3 Bounds

- **Count.** Two retries per chat. A person's message or Resume in that chat starts the
  count over. A retry never does. E2 gets one retry. When the tail already holds two
  `session_start_failed` rows nothing is armed: the Continue endpoint would refuse the
  start, and the card already offers a gateway restart.
- **Waits.** 2 minutes, then 10 minutes, each with some jitter.
- **No state on disk.** The count and the wait live in memory. A restart or a crash
  drops both, and no boot path reads them. A retry that brings the gateway down is
  therefore not retried again.
- **The Resume path's own refusals.** A running or stopping chat, queued messages, a
  pending approval, an empty chat and the session-start repeat refuse the retry as they
  refuse a press (`slot_running`, `slot_stopping`, `slot_queue_pending`,
  `slot_approval_pending`, `slot_empty`, `session_start_repeat`). A refused retry is
  logged and spent.
- **No discard by a retry.** A retry's spent ladder does not count toward the tool-free
  prompt and the discard described in section 2. That one-way door stays behind a
  person's press (decision R4).

The numbers are picks, not measurements. Two is the count main already accepts for work
the gateway starts by itself: two automatic resumes of one sub-agent conversation across
restarts (`MAX_AUTOMATIC_RESUMES` in `subagent_restart_resume.py`) and two crash wakes
per chat in 24 hours (D2). The waits are meant to sample the provider later than the
recovery that just ran out did, and to end within a quarter of an hour.

The spec says of the count inside a turn that "a provider that answers with errors is
not helped by a longer wait". This RFC does not lengthen that wait. It asks again later,
twice, and it has no number yet for how often that lands (open question 1).

### 5.4 The switch

One key, `agent.retry_after_give_up`, a boolean that ships `false`. The name is open
(open question 6). The gateway reads it when a turn ends, so turning it off stops new
waits at once, and it also cancels the waits already armed. Settings gets one row that
says what the key does and what it can cost.

There is no per-chat switch in this version. The per-chat controls are Cancel on an
armed wait, and Stop.

### 5.5 What the person sees

- The give-up row stays as it is.
- While a wait is armed, the chat shows one line under that row with the time of the
  retry and a Cancel. The slot summary carries the instant, as it carries
  `limit_continue_at` for the usage-limit wait, so a reloaded page shows it too.
- When the retry runs, its continuation is the row main already writes for a resume
  after a planned restart.
- When the retries are spent, nothing new appears. The last row and the composer's
  Resume are what a person finds, as today.
- The bell rings as it does today, at each give-up, so the person is told at once. With
  a wait armed that note says "Open the chat" while the gateway is about to retry by
  itself, and it rings again for a retry that fails. Whether it should wait until the
  retries are spent, or say that a retry is armed, is open question 5.

The wording of the line and of the Settings row belongs to the second pull request and
its review.

### 5.6 What it costs

- **Provider prompts.** At most two more turns per chat than today for each failure a
  person has not answered, and one turn can send several prompts. A retry that fails
  again spends the in-turn recovery again first: up to `TRANSIENT_RETRIES` re-sends, or
  up to 300 s of them for a connection failure, and the fallback chain when one is
  configured. A retry that lands is the turn the person asked for, plus the
  continuation text.
- **A side effect run twice.** By the rule of 5.1 a retried request has produced
  nothing: no reply and no tool row since the person's message. So a retry has no step
  to repeat.
- **Work nobody sees.** A retry that lands runs tools under the chat's own approval mode
  with nobody present. A turn that a boot resume or a loop wake starts today also runs
  with nobody sending it. It is still the reason this ships off.
- **Code.** One module beside `limit_continue.py`, one value of one field on two rows,
  one key, one Settings row and one line in the chat.

## 6. Edge cases

| Case | Result |
|---|---|
| A message, a Stop or a Cancel during the wait | the wait ends and nothing is retried; a message starts the count over |
| The retry ends on a qualifying row again | the second wait is armed; after the second retry nothing more is armed |
| The retry ends on any other row | nothing is armed |
| A spent ladder in the continuation that follows output | nothing is armed: the request has produced output |
| A second `session_start_failed` row in a row | nothing is armed; the card offers a gateway restart, as today |
| A session start whose reply was dropped as oversize | the row carries no mark; nothing is armed |
| A session start that times out on a dedicated client | the error carries no tag today, so the row carries no mark; nothing is armed in this version |
| The retry hits a throttle or a usage limit | that path takes over; nothing is armed here |
| A planned restart during the wait | the chat has no running turn, so the restart records nothing for it; the wait is gone and the chat keeps its Resume |
| A planned restart during the retried turn | the restart records and resumes it by its own rule |
| A crash during the wait or the retried turn | the wait and the count are gone; the chat keeps its Resume (D1) |
| The chat is closed during the wait | nothing runs |
| An approval is pending or messages are queued when the wait ends | the Resume path refuses; the retry is logged and spent |
| An outage that outlasts both retries | the chat ends on the same row with Resume, as today |
| One outage across many chats | each armed chat retries after its own wait (open question 4) |
| The key is turned off during a wait | the wait ends at once, and the check at firing reads the key again |
| A nested turn, a Bot thread, a worker, a cron, a sub-agent, a turn the gateway started, a turn the usage-limit continue started | never armed |

## 7. Pull requests

1. **The mark.** `_on_acp_error_card` stamps `error_kind: "transient"` on the plain card
   when the retries before the first token ran out. `_on_error` stamps it on the
   `session_start_failed` row of a session start on the shared runtime, whose timeout
   carries the tag on its type. Each does so only when the transport's own tag on the
   error says transient and the error is not a throttle. A session start that times out
   on a dedicated client carries no tag today, so its row gets no mark, and this pull
   request does not tag it. Touches
   `dashboard/chat_turn/turn_failures.py`, `dashboard/chat_utils.py`,
   `docs/system-specs/common/error-handling.md` and the arms table test. Exit criteria:
   - in `test/test_chat_runner_turn_error_arms.py` the `pre-token-transient-exhausted`
     row carries the field, `terminal-acp-error` does not, and no other row of the table
     changes;
   - an error with no tag gets no mark, whatever its words say, and a throttle keeps
     `error_kind: "throttle"`;
   - a session start that timed out on the shared runtime leaves the row kind and the
     mark; one on a dedicated client, and one whose reply was oversize, leave the row
     kind and no mark.

   It changes no behaviour and stands alone: a reader of the slot can then tell a spent
   ladder from a refused request, as it can for a throttle today.
2. **The retry.** The wait module, its arming at the end of a qualifying turn, the stamp
   on the turn the usage-limit continue starts (`dashboard/limit_continue.py`), the
   Cancel route, the key, the Settings row, the line in the chat and the spec. Blocked
   on decisions R1 to R4. Exit criteria:
   - with the key off, no wait is ever armed and the arms table still asserts no
     successor;
   - with the key on, each of E1 and E2 arms one wait and, after it, one continuation
     that is not a person's turn;
   - a spent ladder in the continuation that follows output arms nothing;
   - a tool call that started before the failure has left its tool row, so a request
     that ran a tool arms nothing (5.6 rests on this);
   - a message, a Stop, a Cancel and a close each end the wait with no turn;
   - turning the key off while a wait is armed ends it with no turn;
   - a third give-up arms nothing, E2 arms once, and a tail that already holds two
     `session_start_failed` rows arms nothing;
   - every ending outside the list arms nothing, and so does a turn the usage-limit
     continue started;
   - the retried turn follows the approval table of `AGENTS.md` ("YOLO and Trust stay
     unbound") from its first version: it adds no card and keeps neither mode from the
     turn;
   - a restart with a wait armed starts nothing at boot;
   - on a real gateway with the stand-in engine, a provider failure that outlasts the
     in-turn recovery ends the turn, and the retry lands once the failure is lifted; the
     same command on main ends on the card.

## 8. Backward compatibility

- With the key off the code path is today's. The first pull request adds one value of an
  existing field to the `meta` of two rows. Rows written earlier lack it and are never
  retried.
- No migration. One new key with a default. Nothing is written to disk for the wait or
  the count.
- A two-way door. Removing the key and the module restores today's behaviour, and no
  stored data depends on either.

## 9. Security considerations

- **A turn with nobody present.** The retry is a turn the gateway starts. It runs under
  the chat's own approval mode and changes none. It cannot answer an approval, and a
  pending approval refuses it. It does not count as a turn a person sent, so what only a
  person's turn may do refuses inside it, as in a boot resume.
- **No new entry.** The only new route cancels a wait, behind the same gate as the
  usage-limit routes (`require_owner_dashboard_request`). The owner passes that gate,
  and so does an admitted Shared Crew teammate, so either can cancel a wait. Arming
  has no route. Only the gateway's own row writers set the mark, and the retry reads
  nothing from a row's text, so a model, a tool or a pasted message cannot arm one.
- **Other owners' chats.** A chat an app owns, a relay archive and a chat in a
  restricted memory mode are never armed.
- **No growth without a person.** Two per chat. Only a person's own message or Resume
  starts the count over; a retry, an agent's session tool or an app does not.

## 10. Alternatives considered

1. **Do nothing.** It costs nothing and adds no unattended turn. The person is told at
   once, by the bell (section 2). The work still waits until that person comes back.
   This is the outcome if the RFC is declined, and the first pull request of section 7
   still makes sense alone.
2. **A Retry button only.** Main has one: the composer's Resume. It could also sit on
   the row that says "please retry", which is a small UI change. It helps a person who
   is there. It does nothing for the hours when nobody is.
3. **Arm per chat, by a person:** "Retry automatically" on the row, as "Continue
   automatically" on the usage-limit card. It is the smallest step past a button, and it
   keeps a rule main already has: "Nothing is armed unless a person presses the button."
   But the person must be there when the turn fails, which is the case that needs the
   least help. Arming it in advance for a chat is a per-chat switch, which is more
   surface than one key (decision R5).
4. **A longer recovery inside the turn.** Raise `TRANSIENT_RETRIES` or the 300 s window.
   It keeps the turn open and the chat busy for the whole wait. The spec already says
   why the count is fixed for provider answers: "a provider that answers with errors is
   not helped by a longer wait." It also does not cover E2.
5. **Tell, do not retry.** Main already does this: every give-up rings the bell
   (section 2). Telling alone still needs the person.
6. **#20750 as it was.** A boot pass that resumes crash-cut chats, a budget stored on
   each chat's metadata line, and three settings. D1 has since decided the crash half
   the other way, and one reason the budget was stored was to bound a loop across boots.
   Not proposed.
7. **Keep the count across restarts.** Needed only if something acts at boot. Nothing
   here does.

## 11. Decisions

| # | Question | Proposed pick |
|---|---|---|
| R1 | May the gateway retry a turn by itself after its own recovery gave up | yes, behind a key that ships off |
| R2 | Which endings qualify in this version | E1 and E2, and only for a request that has produced nothing; the shared-process ending waits on open question 2 |
| R3 | Count and waits | 2 per chat until a person acts; 2 minutes, then 10 minutes; E2 once |
| R4 | May a retry's spent ladder lead to the tool-free prompt and the discard | no |
| R5 | Where it is switched | one gateway key; no per-chat arm in this version |
| R6 | State across a restart | none |

## 12. Open questions

1. How often does a turn end on E1 or E2, and how often does a retry some minutes later
   land? Not measured. A count from a gateway's own logs before the second pull request
   would size the waits.
2. A failure after output or a tool call: should a later version retry it, and behind
   what guard? The nearest case is the ending where the agent process the chat shares
   kept restarting (`shared_runtime_restarting`). Its row asks for a retry, and the
   arm's comment says such a session "is not stuck at all". By that row main has already
   gone on with the request by itself while the count was within
   `SESSION_RECOVERY_MAX_ATTEMPTS`, and a retry would be a continuation, not a replay.
   It is left out here so that this RFC retries only a request that has produced
   nothing.
3. The "please retry" rows of nested turns and of dropped recoveries: should their
   writers mark the cases that no Stop caused, so that a later version can use them?
4. One outage across many chats: should retries go through the Resume-all run's bound on
   concurrent turns, or is jitter enough?
5. With a wait armed, should the bell note of a give-up wait until the retries are
   spent, or say that a retry is armed?
6. The key's name and its section.
7. After a crash, a Bot or Slack thread has no Resume button (rfc-subagent-wakes.md,
   section 2). Should a later version cover such threads?
