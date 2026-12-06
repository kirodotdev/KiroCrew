---
title: A chat goes back to its own model after a fallback, and backs off a model that keeps failing
summary: "Nothing on main; it changes no code. Answers [#47016](https://github.com/kirodotdev/KiroCrew/issues/47016); acceptance requested from a maintainer. Proposes one rule for kiro-cli's promotions and Kiro Crew's own throttle and refusal fallbacks: the chat goes back to its own model after a failed turn, and from the second failure in a row it stays on the fallback for a window of 5 minutes, doubling to at most 60, trying its own model once per window. Phase 1 is [#47034](https://github.com/kirodotdev/KiroCrew/pull/47034); phase 2 brings the window to Crew's own fallbacks."
status: draft
author: unstablebrainiac
created: 2026-12-06
last-audited: 2026-12-09
audited-at: c03b8eee0cb
doc-pr: null
implementation-prs: [47034]
tracking-issues: [47016]
supersedes: []
superseded-by: []
---

# RFC: A fallback lasts one turn, with a backoff for a model that keeps failing

**Status:** draft. This document changes no code. It answers
[#47016](https://github.com/kirodotdev/KiroCrew/issues/47016), and its first phase
is [#47034](https://github.com/kirodotdev/KiroCrew/pull/47034). Acceptance requested
from a maintainer. Every claim about Kiro Crew was checked at `origin/main`
`c03b8eee0cb`; a symbol this document names as #47034's is in that pull request
only.

It lands on its own because it reverses a recorded rule and changes which model a
chat runs on after a failed turn, which CONTRIBUTING.md lists as a product-shape
decision.

## 1. Problem

Three components move a chat off the model it runs on when that model refuses a
turn or is unavailable. Each serves its own set of harnesses.
`BASELINE_SELECTABLE_BACKENDS` (`agent_sdk/backends.py`) lists twelve: `kiro`,
`kas`, `claude`, `codex`, `opencode`, `pi`, `goose`, `deepseek`, `copilot`,
`strands`, `mimocode` and `antigravity`.

| Who moves the chat | Harnesses | When the chat goes back to its own model |
|---|---|---|
| kiro-cli's own fallback, for a refused prompt or an unavailable model, read by `acp/engine_fallback.py` | `kiro` (kiro-cli's V2 engine) and `kas` (the KAS engine with its model fallback on), the `ACP_BACKENDS_KIRO_FAMILY` set. Kiro Crew reads no such move from any other harness. | After a hop for one turn, at the next prompt. After a promotion, a pinned chat does not go back outside the three cases below, and an unpinned one stays on the fallback for the rest of its live session. |
| Kiro Crew's throttle fallback, `agent.fallback_model` (`advance_fallback_candidate`), on the dashboard, in sub-agent runs and in `stream_and_collect`'s callers such as cron and heartbeat | All twelve. | At the start of the next turn, on the dashboard and in `stream_and_collect` (`probe_fallback_restore`). |
| Kiro Crew's refusal fallback, `agent.refusal_fallback_model` (`_refusal_fallback_retry`), on the dashboard, for a person's own turns | All twelve, when it is set to a model: Kiro Crew reads a refusal from every harness (`STOP_REASON_REFUSAL`). Its `auto` setting needs the model a `kiro` or `kas` refusal recommends (`ACP_BACKENDS_STRUCTURED_REFUSAL`). | At the start of the next turn that is not its retry (`_restore_refusal_fallback`). |

That leaves two problems.

**A kiro-cli promotion moves the chat for good.** When the model a turn runs on
refuses the prompt or is unavailable, kiro-cli can answer it on the next model of
the account's chain and make that model the session's model. KAS names the reason
in `trigger`, `refusal` or `availability`, and marks the move `scope: "session"`.
V2 names it in `cause`, `refused` or `unavailable`, and sends a second notice with
`promoted` set. `normalize_kas` and `normalize_kiro_v2` (`acp/engine_fallback.py`)
read a promotion for either reason, and Kiro Crew follows it, whatever the reason,
everywhere it keeps a pick:

- `EngineFallbackTracker.apply` (`acp/engine_fallback.py`) writes the new model into
  a pinned session's `_model` and clears its inherited default.
- On the dashboard, `record_engine_fallback` (`dashboard/engine_fallback.py`) writes
  it into a pinned chat's `slot.model`, and the move counts as a pick, so a respawn,
  a warm-pool claim and a cold start all ask for it again. It leaves the pin alone in
  three cases: while Kiro Crew's own throttle or refusal fallback serves the chat
  (Crew's record follows the engine, and Crew's restore still returns the chat to its
  pin), when the person picked a model during that turn, and when the session withheld
  the pin at startup.
- Telegram, Discord and Webex move their `/model` pick onto it
  (`follow_engine_promotion`).
- Where Kiro Crew shows kiro-cli's end-of-turn line (the standalone Telegram,
  WhatsApp, Discord and Webex transports and Slack's transport mode show none), it
  ends "answered by <fallback>, now this conversation's model."

Outside those three cases, one failed turn changes the model a chat runs on for its
later turns. A pinned chat keeps the fallback across gateway restarts, because the
session file's metadata line stores `slot.model`. A pinned chat whose model the
account no longer offers can get an availability promotion onto `auto`; the chat is
then an Auto chat from that turn on. An unpinned,
inherited or Auto chat keeps it for the later turns of its live session; a Bot's
thread with no pick of its own asks for the Bot's model again at its next fresh
start (section 9 has the open restart question).
Nobody chose the new model, and the one transcript line that names it is easy to
miss, most of all in a Bot that runs unattended.

**Nothing backs off a model that keeps failing.** Kiro Crew's own two fallbacks go
back at the next turn, so a chat whose model keeps refusing, or stays unavailable,
tries it again at every turn. On the dashboard each try of a throttled model first
spends the throttle ladder, whose waits start at 6 seconds and double
(`throttle_retry_delay`). Making a kiro-cli promotion last one turn would add the
same retry at every turn on `kiro` and `kas`. When the model's availability is low,
every chat on it keeps retrying it.

## 2. The rule this reverses

[#29310](https://github.com/kirodotdev/KiroCrew/pull/29310) made Kiro Crew report
kiro-cli's own model fallback. It also set the rule that
`docs/system-specs/modules/model-fallback.md` states today: "A promotion is the model
kiro-cli is now on, and Crew reflects it."
`test_engine_fallback.py::test_promotion_moves_a_pinned_session_for_good` pins it.
#29310 counted it as a defect that a pinned chat went back to the model that had just
refused the next time its pin was applied, so it made Crew's record follow the
engine: a respawn, a warm-pool claim or a cold start does not undo the move. It left
the pin alone in the three cases section 1 names.

This RFC treats a failed turn as a fact about that turn, not about the conversation:
the model a person, a pin or a Bot's profile chose stays the chat's model. Kiro
Crew's own two fallbacks already follow that rule on every harness. What this RFC
adds is a bound: a model that keeps failing is tried less and less often (section
3). That bounds the cost #29310 named, a chat going back to a model that keeps
refusing, without keeping the move for good.

## 3. Decision

The chosen model is the model a person, a pin or a Bot's profile chose for a chat,
or Auto. A failed turn is one the chosen model did not answer, because it refused
the prompt or was unavailable, and a fallback answered it and still serves the chat
when the turn ends: a kiro-cli promotion, or a swap by Kiro Crew's own throttle or
refusal fallback. A
hop kiro-cli makes for one turn only does not count (section 8). One rule covers
every failed turn, on every harness:

1. **The failed turn.** The fallback answers it. The turn's footer and usage row
   name the model that answered.
2. **No stored pick follows a fallback**: not `slot.model`, and not a Telegram,
   Discord or Webex pick.
3. **Going back.** With no window open (item 4), the chat's next turn runs on the
   chosen model, and the chat's pick, inherited default or Auto setting are as they
   were. Kiro Crew's own two fallbacks do this today, at the start of the next turn.
   For a kiro-cli promotion it is new: #47034 switches the session back when the
   failed prompt ends, through the restore probe the throttle fallback already uses
   (`probe_fallback_restore`).
4. **A window after repeated failures.** Kiro Crew counts a chat's failed turns in
   a row. After the first, no window opens and the next turn tries the chosen model.
   From the second failure in a row, the chat stays for a window on the fallback
   that answered: base 5 minutes, factor 2 per further failure in a row, ceiling 60
   minutes. That is 5, 10, 20 and 40 minutes, then 60 from the sixth failure on.
   - No window after the first failure, because one failure says little about the
     next prompt: a refusal answers one prompt, and an unavailable model may be back
     by the next turn. A second failure in a row is the first sign that the cause
     lasts.
   - 5 minutes is far longer than the retries one turn already makes on a throttled
     model, and short enough that a live chat is back on its model a few turns
     later.
   - The window doubles like Kiro Crew's retry delays (`transient_retry_delay`,
     `throttle_retry_delay`).
   - The 60-minute ceiling limits a model that never recovers to one failed try per
     chat per hour, and puts a chat back on a recovered model within the hour.
5. **The cap.** Inside a window, no turn of the chat tries the chosen model. The
   first turn after the window closes tries it once, so a chat tries its chosen
   model at most once per window.
6. **Reset.** A turn the chosen model answers sets the count back to zero. A change
   of the chosen model (a person's pick, a change to the Bot's model) ends the count
   and any open window. Both are kept in memory with the chat's live session, so a
   gateway restart or a new session also ends them.
7. **What the person sees.**
   - The failed turn's line names why the chosen model did not answer (it refused,
     or was unavailable) and the fallback that answered it, as it does today. For a
     kiro-cli promotion, kiro-cli's end-of-turn line reads "answered by <fallback>
     for this turn." instead of "now this conversation's model."
   - A failed turn that opens a window also says how long the chat stays on the
     fallback and which model it goes back to, for example "<fallback> answers this
     chat for 10 minutes, then <chosen> is tried again."
   - Each turn inside the window names the fallback in its footer and usage row.
   - A pinned chat's model control keeps naming its pin. A pick made there ends the
     window at once.
   - The first turn after the window names the model that answered it. When the
     chosen model fails again, the line names the next, longer window.
   - A turn posts its fallback line only when the line differs from the last one the
     chat posted since its chosen model last answered or changed. A model that keeps
     failing then adds a line only when its window grows, and none once the window is
     at its ceiling; the turn's footer and usage row still name the model that
     answered. The last line is kept in memory with the count. A result delivered on
     its own (a cron run, a heartbeat, a sub-agent's result) keeps its line, because
     nothing else in it names the model that wrote it.
   - A surface that prints no fallback line today (the standalone channel
     transports, which run through `messaging/driver.TurnDriver`) prints none; its
     turns follow the same rule.
8. **A switch back that fails** leaves the session on the fallback, and Kiro Crew
   tries again before the next prompt. A pick made since the move wins and ends the
   record, with one gap that section 6 names (an Auto pick after kiro-cli moved the
   chat onto `auto`).
9. The rule in `docs/system-specs/modules/model-fallback.md` changes with the code
   of each phase.

## 4. Who sees what change

Phase 1 changes kiro-cli's promotions. It reaches only someone whose kiro-cli
promotes a fallback model after a refused prompt or an unavailable model (its V2
engine, or KAS with its model fallback on), and only after such a turn. Each "With this change" entry holds
outside a window; inside one, the chat stays on the fallback (section 3, item 4).

| Who | Today | With this change |
|---|---|---|
| A pinned dashboard chat | outside the three cases in section 1, its pin becomes the fallback, also after a restart; an availability promotion onto `auto` makes it an Auto chat | keeps its pin; the next turn runs on it |
| An unpinned, inherited-default or Auto chat, a Bot's own thread with no model of its own included | stays on the fallback for the later turns of its live session; a Bot's thread asks for the Bot's model again at its next fresh start | the next turn runs on its own model, or on Auto |
| A Telegram, Discord or Webex chat with a `/model` pick | the pick moves to the fallback | the pick stays |
| Any other session that runs more than one prompt (a cron job, a heartbeat, a workflow's pooled or named session, an App Agent's kept conversation), except the two section 8 names | a later prompt in the same session runs on the fallback | it runs on the session's own model |
| A sub-agent run | its later prompts run on the fallback | its later prompts run on the run's own model |
| A chat Kiro Crew's own throttle or refusal fallback serves | Crew's fallback record moves to kiro-cli's target, and Crew's restore still returns the chat to its pin | the session goes back to Crew's fallback model when the prompt ends, Crew's refusal retry and throttle walk skip the model the failed prompt ran on, and Crew's restore still returns the chat to its pin |
| The failed turn itself | answered by the fallback | answered by the fallback, as before |

Phase 2 changes Kiro Crew's own two fallbacks, on every harness. A dashboard chat, a
cron job or a heartbeat whose own model fails twice or more in a row under the
throttle fallback, or a dashboard chat under the refusal fallback, stays on the
fallback for the window and then tries its own model once. Today each later turn
starts on its own model again.

Nothing changes for a chat whose own model answers every turn, or for a first
failure under Kiro Crew's own fallbacks, which already lasts one turn on every
harness.

## 5. Alternatives considered

- **Keep the rule.** Kiro Crew stays in step with kiro-cli, but one refusal silently
  changes a pinned chat's model for good, and an unpinned chat's for the rest of its
  live session, so the pick a person or a Bot's profile made stops holding after the
  first refusal.
- **Keep the move and offer a way back**, such as a notice with a one-click switch
  back. Every chat still moves by default, and an unattended Bot has nobody to click.
- **Turn the refusal chain off in the account's kiro-cli settings.** That changes
  every kiro-cli client on the account, and the refused turn gets no answer at all.
- **Switch back only at the start of the next prompt** instead of at the end of the
  failed one. A reload and kiro-cli's own session record would still name the
  fallback in between. Phase 1 switches back at a prompt's start only after a
  window, or as the retry after a switch back that failed.
- **A window after the first failure too.** One refused prompt would then keep a
  chat on a model nobody chose for 5 minutes. A second failure in a row is the first
  sign that the cause lasts. For an unavailable model, waiting for the second
  failure costs one more hop, and the window bounds every later one.
- **Stop trying after a fixed number of failures.** The chat would then stay on a
  model nobody chose for good, which is the problem section 1 describes. The
  60-minute ceiling bounds the cost instead.
- **One window per model for the whole gateway.** A refusal answers one
  conversation's prompts, so one chat's refusal must not move another chat. For an
  unavailable model a shared window would cut the load further; section 9 keeps that
  open.
- **Count turns instead of time.** A Bot that runs once a day would wait days for its
  own model, and a busy chat would use up its window in minutes. A throttle or an
  outage lasts a span of time, not a number of turns.

## 6. Risks

- **A model that keeps failing.** A chat tries it once on the turn after the first
  failure, then once per window: from the sixth failure in a row, once an hour.
  Today a pinned chat kiro-cli promoted never tries it again, and a chat under Kiro
  Crew's own fallbacks tries it at every turn.
- **The count and the window live in memory.** A gateway restart or a new session
  ends them, so the next turn tries the chosen model and the count starts again.
- **A switch back that fails.** Kiro Crew keeps the pending switch back in memory
  only and tries it again before the next prompt. It is lost, and the session stays
  on the fallback as it does today, when the gateway restarts or kiro-cli respawns
  before it lands (an unpinned chat can then load kiro-cli's session record, which
  names the fallback; a pinned chat asks for its pin at its cold start), when an
  unpinned sub-agent run on its parent's runtime fails its teardown switch back and
  is continued later (a continue inherits a spawn-time pin, so a pinned run goes
  back), and when the reaper ends such a run.
- **While a failed switch back is pending.** An Auto pick after kiro-cli moved the
  chat onto `auto` does not end the record, so the switch back can undo it; an effort
  pick is stored for the fallback model; and under Kiro Crew's own fallback, the
  dashboard can keep naming Crew's fallback after kiro-cli moved the chat back onto
  its own model.
- **A switch back that outlasts a Stop.** A Stop waits up to 30 seconds
  (`_SWITCH_BACK_CANCEL_WAIT_SECS` in #47034) for a running switch back. When it runs
  longer, a pick made in that window can have its effort level overridden on the live
  session by the late switch back; the model and the stored levels stay right.
- #47034 names the last three of these and leaves them for follow-up work.

## 7. Rollout

Two phases, one pull request each, in this order: phase 2 reads the count phase 1
adds.

- **Phase 1, [#47034](https://github.com/kirodotdev/KiroCrew/pull/47034):** kiro-cli's
  promotions on `kiro` and `kas`, for either reason, on every surface that runs them.
  It waits for this RFC's acceptance. At `6f468fddb68a` it makes a promotion last one
  turn whatever its reason (its switch back does not read the reason), keeps every
  stored pick and words the line for one turn. It gains the count, the window, the
  cap and the line rule (section 3, item 7) before it merges, so it adds no retry and
  no repeated line at every turn. Exit: tests show, for a refusal promotion and for an
  availability one, that after one promotion the next prompt runs on the chosen
  model; that after a second in a row the session stays on the fallback, and the
  first prompt after the window runs on the chosen model, once; that a prompt the
  chosen model answers resets the count; that a line the chat already posted since
  then is not posted again; and that a pinned chat's `slot.model` and a Telegram,
  Discord or Webex pick keep the chosen model.
- **Phase 2, one follow-up pull request:** on every harness, Kiro Crew's throttle
  fallback (`probe_fallback_restore` and the dashboard's
  `_probe_fallback_restore_for_slot_locked`) and refusal fallback
  (`_restore_refusal_fallback`) read the same count and hold their restore while a
  window is open, and their notices name the window and follow the same line rule.
  Exit: on a harness outside
  `ACP_BACKENDS_KIRO_FAMILY`, a second throttled turn in a row keeps the chat on the
  fallback for 5 minutes and the first turn after it tries the chosen model once; the
  same holds for a second refused turn in a row on the dashboard.
- No migration and no config change. Picks an earlier promotion already moved stay as
  they are.
- Undo is a revert of each phase's pull request, phase 2 first.

## 8. Not covered

- kiro-cli's own fallback and the account's refusal chain, a hop kiro-cli makes for
  one turn included: kiro-cli starts the next prompt on the chosen model itself, so
  such a hop does not count toward a window. Kiro Crew never moves a session onto a
  fallback to keep a window.
- A move a harness makes without reporting it to Kiro Crew, which Kiro Crew cannot
  count.
- The model-access swap (`_on_acp_model_access`), which moves a chat off a model the
  account cannot use rather than one that failed a turn.
- Repairing picks an earlier promotion moved.
- Keeping a count or a window across a gateway restart or a new session, and a
  pending switch back across a gateway restart, a kiro-cli respawn, a sub-agent run's
  failed teardown or the reaper.
- A turn the agent starts by itself (`AcpProvider.stream_unsolicited`) and the shared
  one-line background session.
- Removing the display-only `engine_promoted_model` slot field, which nothing writes
  after #47034.

## 9. Open questions

- **A restart of an unpinned KAS chat.** When a KAS session starts, Kiro Crew applies
  kiro-cli's `chat.defaultModel` to an unpinned chat as an inherited model
  (`providers/acp_runtime_start.py`). Whether that also happens when a session is
  resumed after a gateway restart was not traced. If it does, such a chat goes back
  to its inherited default at a restart, today and after a failed switch back.
- **Telemetry for the refused turn.** The per-interaction telemetry event names the
  session's model (`_model`). #47034 moves `_model` to the fallback when kiro-cli
  promotes it and puts it back when the refused turn ends, before that event is
  recorded, so the event names the chat's model rather than the fallback that
  answered, as an event for a turn-scoped hop does today. Should it name the model
  that answered?
- **Billing a resumed cron turn.** A cron turn resumed after an interrupted prompt
  bills the credits it carries under the continuation's model, as it does for a hop
  today. After this change the continuation can run on the chat's own model while
  the fallback ran the interrupted prompt. Should those credits name the model that
  ran?
- **Kiro Crew's own fallback on the unattended surfaces.** Today
  `_consume_engine_promotion` (`llm_helpers_parts/model_fallback.py`) moves the
  turn's fallback marker onto kiro-cli's target. With #47034 the marker stays on
  Crew's candidate and the switch back returns the session there. Section 4's row
  describes only a chat.
- **The composer chip of an unpinned dashboard chat.** Today it names the promoted
  model through the display-only `engine_promoted_model` field. Nothing sets that
  field after #47034, so the chip stops naming a promotion.
- **`_model` while a failed switch back is pending.** #47034 sets `_model` to the
  fallback for every chat when kiro-cli promotes, pinned or not, and leaves it there
  until a switch back lands or a pick ends the record.
- **No live refusal.** #47034 proves the switch back against both engines' wire as
  its tests script it. No live run against a model that refuses was made.
- **One window per model for an unavailable model.** An unavailable model fails every
  chat on it, so a window shared across the gateway would let one chat's failure
  spare the others their try. Is that worth the shared state?
- **A chosen model the account no longer offers.** It stays the chat's pick, the chat
  runs on its fallback, and the model is tried once an hour at the window's ceiling;
  with the line rule, those tries add no new line. Should Kiro Crew tell the person
  the model is gone and ask for another pick?
