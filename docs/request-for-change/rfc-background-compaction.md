---
title: Background compaction for KAS chats — write the summary early, switch at a turn start
status: draft
author: zejiangg
created: 2026-12-16
last-audited: 2026-12-16
audited-at: 75d361d9695
doc-pr: 54463
implementation-prs: []
tracking-issues: [54458]
supersedes: []
superseded-by: []
---

# RFC: Background compaction for KAS chats

**Status:** draft. Nothing is built, and this document changes no code. It answers
[#54458](https://github.com/kirodotdev/KiroCrew/issues/54458). Crew claims were checked
at `origin/main` `75d361d9695` (and first at `8db22383377`; nothing between them touches
compaction). Citations name a file and a symbol. Numbers marked *measured* come from one
operator's host (KAS backend, Claude Opus 5.5 with a 1,000,000-token window), 2026-12-09
21:00 to 2026-12-16 21:30 UTC. A claim marked *inferred* was not proven in code or logs.

## Owner note: who can do this at all

Background compaction only helps on a harness that lets Crew control compaction. Several
harnesses compact on their own and give Crew no hook into it: KAS (and kiro-cli's
engine), Claude Code, and Codex rewrite their own message list, and no backend offers
Crew a call that sets that list (`decisions/points/compaction_keep.py`, module docstring:
"Nothing in Kiro Crew can replace a harness's message list").

What Crew CAN own is a **switch**: end the harness session and start a new one seeded with
text Crew built. This RFC covers only harnesses where Crew already owns such a switch on
main. Every other harness is out of scope and keeps today's path unchanged.

| Backend (`agent_sdk/backends.py`) | Who compacts in place | Crew can trigger it (`ACP_BACKENDS_COMPACT`) | Harness compacts by itself | Crew can build the new context | Crew-owned switch on main | This RFC |
|---|---|---|---|---|---|---|
| `kas` | KAS | yes, the `_kiro/session/compact` verb, only at an explicit threshold and when the engine advertised the verb (`CompactionCoordinator.crew_compacts_harness_managed`) | yes, at ~80% of the window, mid-turn (`ACP_BACKENDS_HARNESS_MANAGED_COMPACTION`) | yes: new session + seeded replay | **yes**: the context cap (`dashboard/chat_turn/context_cap.py`, `_context_cap_discard`) | **in scope** |
| kiro (kiro-cli, id `""`) | kiro-cli | yes, `/compact` with an async status | not shown in any capture (`backends_turns.py`, comment on `ACP_BACKENDS_HARNESS_MANAGED_COMPACTION`) | new session + replay (inferred) | no | out of scope |
| `claude` (Claude Code) | Claude Code | yes, `provider.compact()` | yes (the `cc_managed` gate rung; `autoCompactEnabled` is Claude Code's setting) | inferred | no | out of scope |
| `codex` | codex | yes, `/compact`, inline | only with `model_auto_compact_token_limit` set | inferred | no | out of scope |
| `opencode`, `goose`, `pi`, `copilot`, `mimocode` | the harness | yes, inline | not recorded | inferred | no | out of scope |
| `deepseek` | nobody | no | no | yes: Crew recycles it (`ACP_BACKENDS_CONTEXT_RECYCLE`) with a text replay and no summary | recycle only | out of scope |
| `strands`, `antigravity` | in no compaction set | no | unknown | unknown | no | out of scope |

On every out-of-scope backend, and on KAS whenever any condition in section 4.3 fails,
compaction is exactly today's: Crew's threshold `/compact`, the harness's own
summarization, or the recycle.

The owner's premise needs one correction for KAS: KAS's *in-place* summary is indeed KAS's
alone, but KAS is in scope because Crew already ends and re-seeds KAS conversations through
the context cap. This RFC adds a summary to that switch. It does not hook KAS's own
summarization.

## 1. Summary

Before a KAS chat reaches the point where KAS summarizes it, Crew writes a summary on its
own background session while the chat keeps working. It records the transcript row the
summary covers. At the next dashboard turn start, when the summary is ready and the chat
is close to KAS's point, Crew switches the chat to a new KAS session seeded with that
summary plus every transcript row written since the snapshot. The switch is the context
cap's existing discard-and-seed path, so it costs no model call at switch time. Anything
not ready or not safe falls back to today's path, where KAS's own summary still bounds
the context.

## 2. Motivation

### 2.1 Current state

- **Crew's threshold** (`CompactionCoordinator.check_context_usage` ->
  `_trigger_compaction` -> `_compact_session` -> `_compact_in_place` in
  `session_compaction.py`) fires after a turn ends. It takes the session's turn permit
  and sends the harness `/compact`; the next turn waits behind it, up to
  `COMPACT_WAIT_TIMEOUT_SECS` (300 s, `constants.py`), 360 s on KAS
  (`session_compaction_kas_budget.compact_run_budget_secs`, #53361).
- **On KAS it does not fire at the global threshold.** `_gate_rung` declines a
  harness-managed backend unless the threshold is explicit (a slider override or an
  agent's `autocompact_pct`), because KAS summarizes on its own.
- **KAS summarizes at ~80%, mid-turn.** Its `summarization_completed` frame resets Crew's
  meter (`acp/session_handle_kas.py`, `KIND_SUMMARIZATION_COMPLETED` ->
  `reset_after_compaction`) and the dashboard appends a `Conversation compacted:` row
  (`dashboard/chat_utils.py`, `_broadcast_compaction_result`).
- **The context cap** (`rfc-conductor-context-cap.md`, `rfc-worker-context-cap.md`) runs
  at a dashboard turn start (`dashboard/chat_turn/live_session_settle.py`). Over 200K
  tokens for a conductor or a Bot's chat, or 300K for a worker behind
  `session.worker_context_cap`, and only once the previous turn ended 300 s or more ago,
  it ends the KAS conversation (`discard_conversation(replay=True)`) and the cold start
  is seeded with a trim note, the session-ledger snapshot, tool pointers and a text tail
  (`dashboard/chat_turn/prompt_assembly.py`, `_take_context_cap_seed` and
  `_context_cap_seed_head`). It spends no model call and writes no transcript row.
- **Background turns exist.** `run_bg_oneliner`
  (`llm_helpers_parts/background_turns.py`) runs one tool-free prompt on an ephemeral
  `_bg` session as `kirocrew-lite`, on the model `agent.role_models.background`, with a
  `timeout`, an output cap and a usage row that can be billed to a named session.

### 2.2 Problems (measured)

| Event, 7 days | Count | Each |
|---|---|---|
| KAS's own summarization (a `tombstone` row of kind `summarization` in the KAS `messages.jsonl`, matched one-to-one by a `Conversation compacted:` Crew transcript row) | 10 | turn stopped 43–72 s, median 65 s; ~10–11 auxiliary credits |
| Crew threshold `/compact` | 0 | — |
| Context cap trims (3 days of gateway log; older logs rotated) | 25 | no model call |

- 9 of the 10 summaries were preceded by a reading of 80.0–81.7% and left 20%.
- The stop is the gap from the last stored KAS event (a `tool_result` in 8 of 10) to the
  tombstone. KAS does not store its `summarization_started`, so the gap is an upper
  bound on the summary call itself.
- Credits are the step in KAS's `creditSplit.auxiliary` across each tombstone (for
  example 10.7 -> 21.9 in one session). Inferred: all of that step is the summary.
- 7 of the 10 stops hit `kirocrew-worker` chats and 3 hit Crew member chats (read from
  each summary's own first line). The worker
  cap is off by default, and the cap trims only on a cold cache, so a chat that keeps
  working reaches KAS's 80% with the cap never acting.

## 3. Goals and non-goals

**Goals**

1. On an in-scope KAS chat, the summary is written while the chat keeps working, and
   the switch at a turn start takes no model call.
2. Nothing a user or the model said after the snapshot is lost: every row after it is in
   the new seed.
3. Any failure falls back to today's path, with no change on out-of-scope backends.
4. Post-compaction re-injection (the `[REINJECTED AFTER COMPACTION — …]` blocks,
   `docs/architecture/context-management.md` §2) happens exactly once, or not at all
   where the fresh session already carries the full start.

**Non-goals**

- Hooking or replacing KAS's, Claude Code's or Codex's own compaction.
- A switch in the middle of a turn.
- Any backend other than KAS in the first phases.
- New user-facing knobs beyond one on/off switch.
- Changing the context cap's warm-cache ruling (section 7, question 1).

## 4. Design

### 4.1 Trigger

Two Crew-only lines, read as a share of the window:

- **start** (phase 1 constant, 60%): at a turn end on an in-scope chat whose reading
  is at or above it and that has no summary in flight, start one.
- **switch** (phase 1 constant, 72%): at a turn start, switch if a summary is ready and
  the reading is at or above it, or the cache is cold (the context cap's own rule).

Both sit below KAS's ~80%, so a turn that starts at the switch line still has room. KAS
ignores Crew's threshold either way, so these lines change nothing KAS does.

### 4.2 Where the summary runs

`run_bg_oneliner` on the `_bg` session, with `crew_log_kind` and `crew_log_session_key` both
set, so its usage row is the chat's (the helper writes none unless both are set). It holds no permit of the chat. Its input is the text Crew
already replays (`build_session_replay`, whose `REPLAY_ROLES` keep user, assistant and
inject rows plus the sub-agent and nudge rows that opened a turn, and drop tool I/O) plus `build_tool_pointers`. If that is larger than the
background model's window, phase 3 adds a rolling summary: oldest first, each chunk once,
the previous summary as the next chunk's head.

### 4.3 Snapshot, delta and switch

- **Snapshot.** At the start of the summary, record per chat key: the KAS session id, and
  the `mid` and `ts` of the last transcript row the summary reads. Kept in memory beside
  `_CONTEXT_CAP_TRIMS`.
- **Delta.** Every transcript row after the snapshot row, built by `build_session_replay`
  given a new "after this row" bound. Tool calls and results in the delta reach the
  model as pointers, as in the context cap's seed.
- **Switch.** At a turn start, inside `_context_cap_trim`'s existing holds
  (`reset_queued`, `interaction_pending`, `subagents_attached`, `busy`), call
  `_context_cap_discard`. The cold start's seed is a background-compaction note, the
  summary, the ledger snapshot, the tool pointers and the delta. No `session/load`: a
  load would bring back the whole KAS history the switch exists to drop.

### 4.4 Correctness

| Case | Rule |
|---|---|
| The delta is huge | The seed keeps the context cap's tail budget. If summary + delta is over it, drop this summary and start one more at the current row; if that is over too, today's path. |
| A turn is running at switch time | No switch. The check runs only at a turn start, and `discard_conversation(skip_if_busy=True)` refuses under the same lock as the pop. |
| The summary fails or times out | Drop it, arm a cooldown, log one line. Today's path. |
| KAS reaches its own point first | KAS summarizes mid-turn, as today. On `summarization_completed` for that session, Crew drops its summary: the history it covered is gone. |
| The session is replaced (reset, agent switch, a plain cap trim) | The record names the session id; another id drops it, as `_context_cap_damping_floor` does. |
| Gateway restart mid-summary | The task and the in-memory record die with the process. No switch; today's path. The call's credits are spent. |
| Re-injection | The switch is a fresh cold start, which carries the full session start. It must not call `mark_needs_reinjection`, and the fresh claim drops any persisted mark (`session_compaction_mark`). Test: the first turn after a switch has no `[REINJECTED AFTER COMPACTION` block, and neither does the second. |
| Pictures | A new session holds no sent picture, so its sent-image record starts empty (`docs/decisions/2026-11-05-a-picture-is-sent-once-only-where-crew-sees-the-compaction.md`). Inferred; phase 1 tests it. |
| Warm cache | The 2026-11-03 owner ruling says a warm cache is never trimmed (`rfc-conductor-context-cap.md`). Phase 1 switches on a warm cache only at the switch line, where KAS's own summary is close and will rewrite the cache anyway. That is a new decision; section 7, question 1. |

### 4.5 Cost

- **Today on KAS:** ~10–11 auxiliary credits and up to ~65 s of a stopped turn per summary
  (measured).
- **Proposed:** one background-model call per summary (cost not measured), plus the new
  session's first request writing a cache for a seed of up to ~150K tokens. KAS's own
  summary also leaves ~20% (≈200K tokens) that the next request re-caches, so the cache
  cost is of the same size (inferred). The call is wasted when its summary is dropped.
- **Quality:** KAS's summary reads tool I/O; a summary written from Crew's replay text
  does not. The `compaction.keep` shadow measurement (#12496) is where to compare.

## 5. Migration plan

**Phase 1 — switch with a summary, KAS, default off.** `session.background_compact`
(bool, default false). Start at a turn end, switch at a turn start, only for the chats
the context cap already covers (`WAKE_RESET_AGENTS`, the Bot's chat, and dispatched workers and a Bot's workers when
`session.worker_context_cap` is on). Files: `dashboard/chat_turn/context_cap.py`,
`dashboard/chat_turn/prompt_assembly.py`, `context.py` / `context_assembly/replay.py`,
the `session` config section, loader and schema.
*Exit criteria:* with the switch off, every existing context-cap and compaction test
passes unchanged; with it on, tests show (a) a summary starts at a turn end at the start
line, (b) the next turn start switches and the seed holds the summary and every row
written after the snapshot, (c) no switch while a turn runs, (d) the summary is dropped
on a session-id change, on `summarization_completed`, and on failure or timeout, (e) no
`[REINJECTED AFTER COMPACTION` block in the first two turns after a switch.

**Phase 2 — measure.** Log one line per start, switch and drop, with the summary call's
duration and credits from its usage row. *Exit criteria:* one week on an operator's host
gives counts of switches, drops by reason, and KAS summaries still reached, against this
RFC's baseline (10 per week, ~65 s, ~10–11 credits each).

**Phase 3 — rolling summary** for transcripts larger than the background model's window.
*Blocked on* phase 2 showing that one call does not fit often enough to matter.

**Later, each its own decision:** keeping the record across a restart, other backends
(each needs a proven Crew-owned switch first), a user-visible notice, per-chat settings.

## 6. Backward compatibility, security, alternatives

**Backward compatibility.** Off by default. With it off, no code path changes. No
persisted format changes in phase 1 (the record is in memory).

**Security.** The summary call is tool-free (`run_bg_oneliner` rejects every permission
request and SEL-logs it). It reads the same chat's own transcript and writes only into the
same chat's next seed, under the same harness and sign-in as the chats. A transcript can
carry text an attacker wrote (a fetched page, a tool output); the summary is fed back to
the same model that already read it, so it crosses no new trust boundary. The seed note
names the summary as Crew-written, so the model can tell it from a person's words, and
the summary goes through the same structural-marker neutralization as the rest of the
dashboard-prepended prefix (`_scrub_dashboard_prefix`), so quoted attacker text cannot
pose as a Crew marker.

**Alternatives considered.**

- *Keep KAS's own summary.* No new code; keeps the ~65 s stop.
- *Send KAS's compact verb earlier with an explicit threshold.* Exists today; it still
  holds the turn permit for the whole call, which is the stop this RFC removes.
- *Context cap with a longer tail and no summary.* No model call; loses everything before
  the tail.
- *Hook KAS's summary.* Not possible: KAS offers no hook.
- *Pluggable compaction methods* (#11377, open). Restart-and-replay at Crew's own
  threshold, which a KAS chat never reaches at the global setting.

## 7. Open questions

1. **Warm-cache switch.** May the switch run on a warm cache at the switch line, given
   that KAS's own summary is close? Phase 1 needs a yes, or it switches only on a cold
   cache. (Owner ruling needed.)
2. **Summary model.** The background role model (Haiku on the measured host) or the chat's
   own model? The first is cheaper; the second may summarize better.
3. **Chats in scope.** Only the context cap's chats in phase 1, or every KAS dashboard chat?
4. **Lines.** Are 60% and 72% right for a 1M window, and should they be shares or token
   counts like the context cap's lines?
