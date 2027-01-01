---
title: A routed sub-agent start that ran out of room raises its parent's next routed start one tier
summary: "Nothing built; it changes no code. Proposes that, with `decisions.model_route_derive` on, a routed `simple` sub-agent start that ends at a limit stop (`max_tokens` or `max_turn_requests`) makes its parent's next `simple` starts run at `medium` until one of them ends ok, the same one-tier floor a chat turn already leaves (`decisions/points/model_route.py`); five decisions for a maintainer are in its section 9."
status: draft
author: javenciu
created: 2026-12-18
last-audited: 2026-12-18
audited-at: 8632619183
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: A routed sub-agent start that ran out of room raises its parent's next routed start one tier

Status: draft, 2026-12-18. Nothing is built and this document changes no code. Code facts are read at `8632619183`; section 10 lists each with the command that shows it. The decisions a maintainer needs to sign are in section 9.

## Summary

With `decisions.model_route_derive` on, `model.route` steps a chat session one tier up after a turn that stopped at its model's own limit, and steps back once a turn ends ok. An unpinned sub-agent start is routed by the same question, but it is asked with tracking off, so a start that ran out of room on its tier's model tells the next start nothing.

This proposes the same rule with a start as the unit of work. A routed start that ran on the `simple` tier's model and ended at a limit stop (`max_tokens` or `max_turn_requests`) leaves a floor for its parent session: the parent's next routed starts that are answered `simple` run at `medium`. The floor clears when one of those raised starts ends ok. Nothing else moves: no other ending counts, no start is raised above `medium`, a pinned start is never routed, and chat turns keep their own rule. It rides the existing switch, which ships off.

One implementation PR. A standing record per tier and model across sessions is named in section 7 as a later proposal and is not part of this one.

## Motivation

### Current state on main

`model.route` (`decisions/points/model_route.py`) puts a unit of work in one of three tiers, `TIERS = ("simple", "medium", "complex")`, and maps the tier to a model. With `decisions.model_route_derive` on (a bool, default off), a tier the owner left empty takes a derived target: `derive_tier_models` makes `simple` the cheapest advertised model priced below the session's own, `medium` the session's own model, and `complex` the dearest one priced above it. Price is the only input.

The same switch turns on two more things, both accepted with the derived tiers in #19376.

**Escalation, for chat turns.** `settle(session_key, ok)` leaves a floor one tier above the tier a turn ran at when the turn failed, and clears it when a turn ends ok; `escalated_tier` raises the next answer to that floor. What counts as failed is narrow on purpose. `_jev_route_turn_ok` (`dashboard/chat_turn/decisions_hooks.py`) returns `False` only for a stop reason in `_JEV_ROUTE_CAPABILITY_STOPS`, which is `max_tokens` and `max_turn_requests`, and `None` for a cancel, a dead process, a transport error, a provider error or timeout, a refusal and a recovered stall: "None of those says a dearer model would have done better". The stores (`_LAST_TIER`, `_FLOOR`, `_UNSETTLED`) are in memory and bounded at `ESCALATION_MAX_KEYS` session keys.

**Routing of unpinned sub-agent starts.** `_route_unpinned_start` (`subagent_parts/model_choice.py`) asks the same question about a start's task, under the parent's session key, when the start names no model, agent, crew or backend, has no role pin and no kind pin, and is not a continued conversation. It is asked once per run and sets `SubagentInfo.routed_tier` and `SubagentInfo.routed_model`. `routed_spawn_model` passes `track=False` to `routed_model`, whose docstring says that a sub-agent start under its parent's key skips both the escalation read and the tracking.

So escalation has no path from a start. Under the sub-agent packages, `model_route` is called only by `_route_unpinned_start`, and `settle` and `note_applied` are called only from the chat runner's `decisions_hooks.py` (section 10, witnesses).

### The problem

A start that stops at a limit stop is not retried: `classify_stop_reason` (`acp/types_stop.py`) classes both stops as `failed`, "never retried: the turn's steps already ran". The run ends there. When the parent dispatches the work again, that is a new run: it is asked again, and nothing in the router's state differs from the first time, so a task answered `simple` lands on the same derived target that just ran out of room.

For a chat turn the same case is already handled: the next turn runs one tier up. A start cannot use that path as it stands. It is asked "under its parent's key" (`routed_model`'s docstring), and the chat stores hold one unit of work per session key, so a parent's own turn and its concurrent children would overwrite each other there. What #19376 rejected for starts is a step-up on a recovery respawn; a new start after a limit stop is a different event.

#3267, the request #19376 answered, states the rule this extends as its third invariant: "only demote high-confidence mechanical work; escalate once on failure and stay escalated for that unit of work."

### What is not measured

How often a derived `simple` target ends a start at a limit stop is not measured here. `kirocrew usage models --by-tier` already counts them: its `Limit` column (`limit_stops` in the JSON output, from `model_outcomes` in `usage_model_outcomes.py`) shows each model and routed tier's runs whose latest recorded stop reason is a limit stop. This document reports no measured rate from that view; it claims the mechanism and makes no claim about a rate.

## Goals

- A start answered `simple` is not sent to the tier's model again right after a start under the same parent ran out of room there.
- One definition of the evidence: the two limit stops chat escalation already reads, and nothing else.
- The rule can only undo a downgrade. It never sends a start to a model above the `medium` tier.
- With `decisions.model_route_derive` off, nothing here is read, written or sent.

## Non-goals

- Any other ending. A cancel, a dead process, a provider error, a timeout and a refusal stay neutral, as for chat turns, so an outage cannot change where starts run.
- A run Crew itself ends at the sub-agent's turn limit. That prompt is cancelled (`end_limited_prompt` in `subagent_manager/limit_bail.py`), and a cancel is neutral. The two limit stops here are the ones the backend reports.
- A recovery respawn. A respawned run keeps the routing it has (#19376: "a dead process says nothing about the tier").
- A start that names a model, an agent, a crew or a backend, or that a role pin or a kind pin covers. A chosen model is never routed.
- Chat turns. Their stores and their rule are unchanged, and a parent's own floor and its starts' floor are separate.
- A limit stop on `medium` or `complex`. Raising the next start to `complex` would send it to the dearest model (section 9, question 3).
- A record that outlives the parent session, any threshold, and any exploration (section 7).

## 1. What counts as evidence

Exactly what `_jev_route_turn_ok` reads today, applied to the completion of a routed start's run:

| Ending of the run | Reading |
|---|---|
| ok | clears the floor, when this start was raised by it |
| `max_tokens`, `max_turn_requests` | sets the floor, when this start ran on the `simple` tier's model |
| everything else | nothing |

The two stops are named once. `acp/types_stop.py` already has `STOP_REASON_MAX_TOKENS` and `STOP_REASON_MAX_TURN_REQUESTS`; `_JEV_ROUTE_CAPABILITY_STOPS` spells the same two strings. The implementation moves the set beside the escalation stores in `model_route.py` and has the chat runner import it, so chat turns and starts cannot drift apart.

A start is followed only when its session served the routed model, the twin of `note_applied` for a chat turn. A session that withheld the routed id and stayed on the backend default did not run on the tier's model, so its limit stop says nothing about that model. `_resolved_model_of` (`subagent_parts/model_choice.py`) already reads the served model through the provider's public accessor.

## 2. The unit of work and the stores

A routed start is one run whose `routed_tier` is set. It is asked once, so it has one tier for its whole life.

Two small maps, beside `_FLOOR` in `model_route.py`, written only while the switch is on, in memory, bounded by `ESCALATION_MAX_KEYS` with the oldest key dropped first:

- **per run id:** the tier the start ran at, and whether it was raised by a floor. Written when the start is routed, removed when its run ends.
- **per parent session key:** the floor its starts left, `medium` or nothing.

They are separate from the chat stores. A parent's own failed turn does not raise its children, and a child's limit stop does not raise the parent's next turn: each is evidence about a different piece of work.

A forgotten key costs at most one more limit stop. Nothing is persisted, for the reason the chat floor is not: a restart forgets it, and the first start after a restart is classified on its own.

## 3. Set, apply, clear

**Set.** When a followed start that ran at `simple` ends at a limit stop, its parent's floor becomes `medium`.

**Apply.** `routed_spawn_model` reads the parent's floor after the tier is answered. An answer of `simple` under a floor of `medium` becomes `medium` and resolves through the same effective map as any `medium` answer: the owner's pin when `medium` is pinned, else the inherited model. An answer of `medium` or `complex` is unchanged. The start is marked as raised.

**Clear.** When a raised start ends ok, the floor is removed. A start that was already in flight when the floor was set is not raised, so its ok ending does not clear the floor: a sibling of the failed start that happened to finish cannot undo the evidence.

**Order of events for one failed task:** start A is answered `simple`, runs on the cheap target and stops at `max_tokens`. The parent dispatches the task again as start B. B is answered `simple`, is raised to `medium`, runs on the parent's own model and ends ok. The floor clears. Start C, a different task, is classified on its own.

## 4. What is recorded

The route row a start already gets (`record_spawn_outcome`, `subject: "subagent"`, with the run id) carries the tier the routing decision chose. A raised start's row also carries `escalated_from: "simple"`, the field `build_outcome` already writes for a raised chat turn, so a reader tells a raised start from one answered `medium`.

`SubagentInfo.routed_tier`, and with it the usage row and `kirocrew usage models --by-tier`, keeps the tier the routing decision chose. That is not proof the tier's model served the run: when the window guard refuses a `simple` target, `routed_spawn_model` returns `("", "simple")`, `_route_unpinned_start` still saves `simple`, and the start inherits its parent's model. The model column, not the tier, shows where credits were spent (section 9, question 5).

## 5. What does not change

- The question, its scopes and its consent. No new text leaves the machine: a raised start is asked exactly as before, and only what is done with the answer differs.
- The envelope. A raised start runs on the `medium` tier's model, which is the owner's pin or the session's own model. With `medium` unpinned, a start this rule touched runs on the model it would run on with routing off.
- The price baseline (`inherited_baseline`), the window guard (`permits_smaller_window`), and the once-per-run rule.
- Every row and every start while the switch is off.

## 6. Migration plan

**PR 1: the rule.** The shared set of limit stops, the two maps with `note`, `floor` and `settle` functions for a start, the read in `routed_spawn_model`, the report of a routed run's ending where `run_turn._run_inner_impl` already hands each completion to its usage row, the spec text (`docs/system-specs/modules/decisions.md`, "Derived tiers") and tests.

Exit criteria, each a test:

1. A followed `simple` start that ends at `max_tokens` or at `max_turn_requests` makes the parent's next `simple` answer run at `medium`, and its route row carries `escalated_from`.
2. Every other ending of that start (cancel, dead process, provider error, timeout, refusal, recovered stall) leaves the next start where it was answered.
3. A raised start that ends ok clears the floor; a start asked before the floor was set does not.
4. A start whose session did not serve the routed model sets nothing.
5. A limit stop at `medium` or `complex` sets nothing, and no start is raised above `medium`.
6. A parent's chat floor and its starts' floor do not read each other.
7. With the switch off, no map is written and `routed_spawn_model` returns what it returns today.
8. Both maps stay within `ESCALATION_MAX_KEYS`.

**Blocked on section 9:** nothing in PR 1 needs an answer to questions 2 to 5 to be built as written here; each answer that differs changes one branch and its test. Question 1 decides whether PR 1 adds a key.

## 7. Alternatives considered

- **A clean-rate floor per tier and model, read from usage rows.** It would count a provider error as a weak model. #19376 rejected that for chat turns: "escalating on every error (an outage would climb to the dearest model)". It also needs a threshold and a window, which this rule does not.
- **A standing record per tier and model across sessions,** so that a target that keeps running out of room on a tier stops getting that tier's starts. This is what a router that learns would keep. It needs a threshold, a rule for trying the target again, and a decision on whether to seed it from stored rows, and there is no measurement yet of how often it would act. It is left for a proposal that can cite numbers.
- **Step the failed run itself up.** A limit stop is not retried, and #19376 removed the respawn step-up it once had.
- **Track a start in the chat stores.** One unit of work per session key: concurrent children overwrite each other and the parent's own turn.
- **Persist the floor.** A restart would apply evidence about a batch that is over. The chat floor is not persisted either.
- **Raise a `medium` start's successor to `complex`.** See question 3.

## 8. Backward compatibility and security

Compatible. The switch ships off, and with it off nothing here runs. With it on, the only starts that change are those answered `simple` under a parent whose routed `simple` start ended at a limit stop; they run on the `medium` tier's model. A route row for a start may carry `escalated_from`, a field chat rows already carry.

No new consent, scope or request. The floor is held in memory and is never read from a transcript, a config file or anything an agent can write, the same rule the `jev_route` flag follows. An agent that forces limit stops in its own sub-agents can only move its later `simple` starts to the `medium` tier's model, which the owner's map already allows for any start.

## 9. Open questions for maintainers

1. **One switch or a key of its own?** Proposed: the existing `decisions.model_route_derive`, because #19376 chose one switch for derivation, start routing and escalation, and this is escalation for starts. The alternative is a mode key (`off`, `shadow`, `enforce`) for a staged rollout.
2. **When does the floor clear?** Proposed: on the first raised start that ends ok, the chat rule. The alternative is to hold it for the parent session, which #3267's "stay escalated for that unit of work" also reads as. Clearing early sends the next `simple` answer back to the cheap target; in a batch of like tasks that can repeat the limit stop every other start.
3. **Should a limit stop at `medium` raise the next start to `complex`?** Proposed: no. For a chat turn it does. A sub-agent run is often one long turn with many tool calls, so `max_turn_requests` can mean a long task as much as a weak model, and the derived `complex` target is the dearest model.
4. **Both stops, or `max_tokens` alone, for a start?** Proposed: both, so chat turns and starts share one definition. Question 3's reason applies here too.
5. **Which tier does `routed_tier` keep for a raised start?** Proposed: the raised tier the routing decision chose, with the answered tier on the route row as `escalated_from`.

## 10. Audit table: code facts at `8632619183`

Run from the repository root. Each command prints the cited symbol.

| Fact | Command |
|---|---|
| The three tiers | `git grep -n 'TIERS: tuple' -- src/kiro_crew/decisions/points/model_route.py` |
| Derived targets are read from prices | `git grep -n 'def derive_tier_models' -- src/kiro_crew/decisions/points/model_route.py` |
| The switch is a bool read through the gate | `git grep -n 'def model_route_derive' -- src/kiro_crew/decisions/gate.py` |
| The escalation stores and their bound | `git grep -n -e '^_LAST_TIER' -e '^_FLOOR' -e '^_UNSETTLED' -e '^ESCALATION_MAX_KEYS' -- src/kiro_crew/decisions/points/model_route.py` |
| A failure leaves a floor, a success clears it | `git grep -n -e 'def settle' -e 'def escalated_tier' -e 'def note_applied' -- src/kiro_crew/decisions/points/model_route.py` |
| Only the two limit stops count as failed | `git grep -n -A1 '_JEV_ROUTE_CAPABILITY_STOPS =' -- src/kiro_crew/dashboard/chat_turn/decisions_hooks.py` |
| Every other ending is neutral | `git grep -n -A16 'def _jev_route_turn_ok' -- src/kiro_crew/dashboard/chat_turn/decisions_hooks.py` |
| The two stops have named constants | `git grep -n -e 'STOP_REASON_MAX_TOKENS =' -e 'STOP_REASON_MAX_TURN_REQUESTS =' -- src/kiro_crew/acp/types_stop.py` |
| A limit stop is classed failed and never retried | `git grep -n 'never retried: the' -- src/kiro_crew/acp/types_stop.py` |
| Which starts are routed, and once per run | `git grep -n -A22 'async def _route_unpinned_start' -- src/kiro_crew/subagent_parts/model_choice.py` |
| A start is asked with tracking off | `git grep -n 'track=False' -- src/kiro_crew/decisions/points/model_route.py` |
| The run record keeps the tier and the model | `git grep -n -e 'routed_model: str' -e 'routed_tier: str' -- src/kiro_crew/subagent_parts/run_record.py` |
| The start's route row and `escalated_from` | `git grep -n -e 'def record_spawn_outcome' -e 'escalated_from' -- src/kiro_crew/decisions/points/model_route.py` |
| Each completion of a run reaches its usage row | `git grep -n '_persist_usage_row' -- src/kiro_crew/subagent_manager/run_turn.py` |
| A run cut at Crew's own turn limit is a cancelled prompt | `git grep -n -A11 'async def end_limited_prompt' -- src/kiro_crew/subagent_manager/limit_bail.py` |

### Witnesses for absence claims

Nothing reports a start's ending to `model.route`. Under the sub-agent packages the point is called four times, all in `_route_unpinned_start`, and none reads or writes an ending:

```
$ git grep -n 'model_route\.' -- src/kiro_crew/subagent_manager src/kiro_crew/subagent_parts src/kiro_crew/subagent.py
src/kiro_crew/subagent_parts/model_choice.py:    (:func:`~kiro_crew.decisions.points.model_route.inherited_baseline`) -- not its
src/kiro_crew/subagent_parts/model_choice.py:        if not model_route.derive_enabled():
src/kiro_crew/subagent_parts/model_choice.py:        baseline = model_route.inherited_baseline(provider)
src/kiro_crew/subagent_parts/model_choice.py:        chosen, tier = await model_route.routed_spawn_model(
src/kiro_crew/subagent_parts/model_choice.py:            rate_of=model_route.rate_lookup(provider),
```

`settle` and `note_applied` have no caller outside the chat runner:

```
$ git grep -n -E 'model_route\.(settle|note_routed|note_applied|escalated_tier)\(' -- src/kiro_crew
src/kiro_crew/dashboard/chat_turn/decisions_hooks.py:        model_route.settle(session_key, ok)
src/kiro_crew/dashboard/chat_turn/decisions_hooks.py:        model_route.note_applied(session_key, routed)
src/kiro_crew/dashboard/chat_turn/decisions_hooks.py:    model_route.note_applied(session_key, routed)
```

The line numbers `git grep -n` prints are left out above, because they move with every edit of those files.
