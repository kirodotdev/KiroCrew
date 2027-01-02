---
title: Background compaction for KAS chats — write the summary early, switch at a turn start
summary: "Answers [#54458](https://github.com/kirodotdev/KiroCrew/issues/54458). The owner answered its four questions on 2026-12-17 (section 7): switch on a warm cache, only between two turns; the summary on the chat's own model; every KAS dashboard chat except cron, first behind the `background_compaction` Feature Preview (default off) and, by the owner's 2026-12-25 decision 9, on by default now on every channel with LTS included, as the setting `session.background_compaction` (Settings > Chat > Advanced; an old preview value is not carried over), with context-cap chats keeping their cap; switch at the autocompact setting held at 80%, start 10 points below; only at a setting of 50% or more and a window of 400K tokens or more; the seed held to half the switch line, with no new attempt until the reading grows 10 points past a switch's landing; a default-on bar of two weeks' attempt logs, superseded by decision 9. Phase 1 landed in [#54693](https://github.com/kirodotdev/KiroCrew/pull/54693); the default-on change is [#59524](https://github.com/kirodotdev/KiroCrew/pull/59524), not yet on main. Verified at `0f99788055a`: on KAS, `_gate_rung` in `session_compaction.py` declines Crew's threshold at the global setting and KAS summarizes mid-turn at about 80%; the only Crew-owned switch is the context cap (`dashboard/chat_turn/context_cap.py`)."
status: in-progress
author: zejiangg
created: 2026-12-16
last-audited: 2026-12-17
audited-at: 0f99788055a
doc-pr: 54463
implementation-prs: [54693, 59524]
tracking-issues: [54458]
supersedes: []
superseded-by: []
---

# RFC: Background compaction for KAS chats

**Status:** in-progress. The owner answered the four open questions and ruled on four more points on 2026-12-17
(section 7), and phase 1 landed behind the `background_compaction` Feature Preview
(default off) in [#54693](https://github.com/kirodotdev/KiroCrew/pull/54693). On 2026-12-25 the
owner ruled it on by default now, before the section 5 bar, on every channel with LTS
builds included, with its switch moved to Settings > Chat as
`session.background_compaction` (decision 9, superseding decision 8); the code is
[#59524](https://github.com/kirodotdev/KiroCrew/pull/59524). It answers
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
| `strands` | Crew's gate module inside the Strands worker | yes, inline | the project's own context manager, not recorded | inferred | no | out of scope |
| `antigravity` | in no compaction set | no | unknown | unknown | no | out of scope |

On every out-of-scope backend, and on KAS whenever any condition in section 4.3 fails,
compaction is exactly today's: Crew's threshold `/compact`, the harness's own
summarization, or the recycle.

The owner's premise needs one correction for KAS: KAS's *in-place* summary is indeed KAS's
alone, but KAS is in scope because Crew already ends and re-seeds KAS conversations through
the context cap. This RFC adds a summary to that switch. It does not hook KAS's own
summarization.

## 1. Summary

Before a KAS chat reaches the point where KAS summarizes it, Crew writes a summary on its
own background session while the chat keeps working. It records the moment the
summary's input was read. At a later dashboard turn start, when the summary is ready and
the chat is at its switch line, Crew switches the chat to a new KAS session seeded with that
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
- Changing the context cap's warm-cache ruling (section 7, decision 1).

## 4. Design

### 4.1 Trigger

**Two floors (owner decisions 5 and 6).** Background compaction is on for a chat only
when its effective autocompact setting is 50% or more AND its model's context window,
as the context meter reads it (`window_for_provider_client`), is 400K tokens or more.
Under either floor, or with the window unknown, today's compaction runs unchanged.
Why: on a 200K window the 10-point gap is 20K tokens, about one large tool output, so
one turn can cross both lines; and a seed held to half a low switch line sits close to
the fixed size of a session's start (~55K tokens), leaving almost no room for the
summary and the rows after it.

Two Crew-only lines, read as a share of the window (owner decision 4, section 7):

- **switch**: the chat's own autocompact setting (the session's slider, else the
  agent's `autocompact_pct`, else `session.autocompact_pct`), held at or under 80%,
  KAS's own line. At a turn start, switch if a summary is ready and the reading is at
  or above it, warm cache or cold (owner decision 1).
- **start**: the switch line minus 10 points. At a turn end on an in-scope chat whose
  reading is at or above it and that has no summary for its session, start one. One
  attempt at a time: a chat holds at most one summary.

**Seed cap.** The new seed (the summary plus the rows after its snapshot) holds at most
half the switch line: `window × switch% × 0.5` tokens, counted at 1.6 chars per token
(`seed_budget_chars`). The summary is asked for, and held to, half of that. At the
switch, if the rows after the snapshot alone are over the cap, that session leaves the
background path and gets today's compaction back (Crew's threshold gate opens for it
again); a new session on the chat is covered again. If only summary + rows is over,
the summary is dropped and the next turn end starts a fresh one.

**No loop.** After a switch, no new attempt starts until the reading has grown 10
points past the new session's first reading, so a switch that lands high cannot start a
summary on every turn.


Both sit at or below KAS's ~80%, so a turn that starts at the switch line has room
before KAS acts. KAS ignores Crew's threshold either way, so these lines change
nothing KAS does. With the preview on, Crew's own threshold compaction (and the idle
trigger, which shares its gate) does not run on an in-scope chat:
`session_compaction._gate_rung` answers `background_compaction` for it, and only once a dashboard turn end has taken that session on (`background_compaction_scope.cover`); before that, and for a chat it refuses (Incognito, Temporary), Crew compacts as before.

### 4.2 Where the summary runs

`run_bg_oneliner` on the `_bg` session, on the chat's own served model with
`strict_model=True` (owner decision 2: the model today's compaction uses, which is the
chat's own; not `agent.role_models.background`), with `crew_log_kind="summary"` and
`crew_log_session_key` both set, so its usage row is the chat's (the helper writes none
unless both are set). A session that cannot serve that model fails the call, the
summary is dropped, and today's path holds. It holds no permit of the chat. Its input is
every user, assistant and inject row since the last `/clear`, whole (no summary chain:
a long chat reaches the input budget and falls back sooner, which the attempt log
measures):
`build_session_delta` applies no replay quota and clips nothing, since a row left out is
gone after the switch. The input is held to 800,000 chars at a 1M window (scaled to the
chat's window); rows over it return that session to today's compaction. A rolling
summary for larger inputs is phase 3.

### 4.3 Snapshot, delta and switch

- **Snapshot.** At the start of the summary, record per chat key: the KAS session id, and
  the wall-clock time the summary's input was read (transcript rows are stamped on the
  same clock). Kept in memory (`_BG_COMPACT_SUMMARIES`).
- **Delta.** Every transcript row stamped after the snapshot, built by
  `build_session_replay(after=<snapshot>)`; a row with no readable stamp is left out.
  A row stamped a little late may repeat what the summary covers; none is lost. Tool calls and results in the delta reach the
  model as pointers, as in the context cap's seed.
- **Switch.** At a turn start, inside `_context_cap_trim`'s existing holds
  (`reset_queued`, `interaction_pending`, `subagents_attached`, `busy`), call
  `_context_cap_discard`. The cold start's seed is a background-compaction note, the
  summary, the ledger snapshot, the tool pointers and the delta. No `session/load`: a
  load would bring back the whole KAS history the switch exists to drop.

### 4.4 Correctness

| Case | Rule |
|---|---|
| The delta is huge | The seed cap in section 4.1: rows alone over it return that session to today's compaction; summary + rows over it drop the summary, and the next turn end starts one from the current row. |
| A turn is running at switch time | No switch. The check runs only at a turn start, and `discard_conversation(skip_if_busy=True)` refuses under the same lock as the pop. |
| A Kiro Workflows run or a background job holds the session | No switch: the discard refuses under the same lock while `slot_retention.kas_run_held` answers True. |
| A job ended and the turn its end starts is on its way or unread | No switch: that turn runs in the session the switch would end, and nothing starts it again. The discard refuses while `background_tasks.jobs_keep_session` answers True; the ready summary waits for the next turn start. |
| An Incognito or Temporary chat | No summary is derived from it (the chat learns nothing): its session keeps today's compaction, and the transcript read is the guarded one, which withholds a private transcript. |
| A very large or unreadable transcript | The summary, digest and delta read at most 64 MiB of transcript files, checked before any row is parsed; over it, or on a read error, the summary is declined (today's compaction) or the cold start replays the ordinary tail. |
| The summary fails or times out | Drop it and log one line. That session gets today's compaction back for a 10-minute cooldown (Crew's threshold gate opens for it), then is covered again. |
| A rewrite of the covered rows (a native `/clear`, a rewind, an edit-resend, a variant switch, a Regenerate, a deleted and recreated chat) | Each summary and seed records a digest of the rows it covers (`dashboard/background_compaction_rows.py` `session_digest`: role and content of every replayed row since the last `/clear` stamped at or before the snapshot). The switch and the cold start recompute it from the same corpus and use the summary only while it matches; otherwise the switch is skipped or the cold start replays the ordinary tail. A Regenerate turn never switches. |
| Size-rotated history | The summary and the delta read the whole chained transcript, rotated archive included (`read_messages_chained_full`), so rotation drops no row from either. |
| KAS reaches its own point first | KAS summarizes mid-turn, as today. On `summarization_completed` for that session, Crew drops its summary: the history it covered is gone. |
| The session is replaced (reset, agent switch, a plain cap trim) | The record names the session id; another id drops it, as `_context_cap_damping_floor` does. |
| Gateway restart mid-summary | The task and the in-memory record die with the process. No switch; today's path. The call's credits are spent. |
| Re-injection | The switch is a fresh cold start, which carries the full session start. It must not call `mark_needs_reinjection`, and the fresh claim drops any persisted mark (`session_compaction_mark`). Test: the first turn after a switch has no `[REINJECTED AFTER COMPACTION` block, and neither does the second. |
| Pictures | A new session holds no sent picture, so its sent-image record starts empty (`docs/decisions/2026-11-05-a-picture-is-sent-once-only-where-crew-sees-the-compaction.md`). Inferred; phase 1 tests it. |
| Warm cache | The switch runs on a warm cache too, only at a turn start (owner decision 1). The 2026-11-03 ruling that a warm cache is never trimmed is about the context cap's trim and stays as it is (`rfc-conductor-context-cap.md`). |

### 4.5 Cost

- **Today on KAS:** ~10–11 auxiliary credits and up to ~65 s of a stopped turn per summary
  (measured).
- **Proposed:** one call on the chat's own model per summary (cost not measured), plus the new
  session's first request writing a cache for a seed of up to ~150K tokens. KAS's own
  summary also leaves ~20% (≈200K tokens) that the next request re-caches, so the cache
  cost is of the same size (inferred). The call is wasted when its summary is dropped.
- **Quality:** KAS's summary reads tool I/O; a summary written from Crew's replay text
  does not. The `compaction.keep` shadow measurement (#12496) is where to compare.

## 5. Migration plan

**Phase 1 — switch with a summary, KAS.** Built behind the `background_compaction`
Feature Preview (`dashboard.feature_previews.background_compaction`, default off;
Settings > Developer > Feature previews). Since decision 9 the switch is the regular
setting `session.background_compaction` (default on; Settings > Chat > Advanced,
beside Auto-compact), and the preview is gone. Start at a turn end, switch at a turn start,
for every KAS dashboard chat (session key `dashboard:...`) except cron chats (owner
decision 3). A context-cap chat (a conductor, a Bot's chat, a worker behind
`session.worker_context_cap`) keeps its cap: the cap runs first at the turn start, and
a chat it trimmed is not switched. Non-KAS harnesses are unchanged. Files:
`background_compaction_scope.py` (scope and lines), `session_compaction.py` (the
gate rung), `dashboard/chat_turn/background_compaction.py` (records, start, switch,
seed), `dashboard/background_compaction_summary.py` (the summary call),
`dashboard/chat_turn/{turn_stats,live_session_settle,prompt_assembly,session_events,context_cap}.py`
(the seams), and `dashboard/background_compaction_rows.py` (whole rows, the covered-row digest and the delta).
*Exit criteria:* with the switch off, every existing context-cap and compaction test
passes unchanged; with it on, tests show (a) a summary starts at a turn end at the start
line, (b) the next turn start switches and the seed holds the summary and every row
written after the snapshot, (c) no switch while a turn runs, (d) the summary is dropped
on a session-id change, on `summarization_completed`, and on failure or timeout, (e) no
`[REINJECTED AFTER COMPACTION` block in the first two turns after a switch, (f) a cron
chat and a non-KAS chat never start one, (g) Crew's threshold compaction is declined
on an in-scope chat and kept on a cron chat, (h) a context-cap trim at the same turn
start skips the switch, (i) each attempt writes one structured log line (phase 2). Real check: a KAS chat on a pod with the preview on.

**Phase 2 — measure.** Phase 1 already logs one structured line per attempt (an attempt
is a summary that started): `Background compaction attempt: {...}` in the gateway log,
with `outcome` (`switched`, `dropped_kas_compacted_first`, `failed`, `timeout`, or
another `dropped_<reason>`), `summary_secs`, the reading at start and at switch
(`pct_start`, `pct_switch`) and the tokens before and after (`tokens_before`,
`tokens_after`; a switched attempt is logged at the new session's first reading). The
summary call's credits are on its `background/completed` usage row (`kind: summary`),
charged to the chat. *Exit criteria:* the "Default on when" bar below.

### Default on when

Superseded by decision 9: the owner turned it on by default before this bar was
measured, LTS builds included. The attempt log line stays, so the bar's numbers can
still be read. The bar as first written: the preview stays default off until all of
these hold:

- at least 2 weeks of use on the owner's host;
- at least 90% of attempts switch before KAS's own 80% summary (outcome `switched`,
  against `dropped_kas_compacted_first` and the other outcomes);
- no reported lost context after a switch;
- credits per compaction not above the KAS path (~10–11 auxiliary credits each on the
  measured host).

Then a follow-up PR flips the default to on, keeps the off switch for one release, and
the release after that removes the preview. (Under decision 9 the off switch stays for
good, as the regular setting.)

**Phase 3 — rolling summary** for transcripts larger than the background model's window.
*Blocked on* phase 2 showing that one call does not fit often enough to matter.

**Later, each its own decision:** keeping the record across a restart, other backends
(each needs a proven Crew-owned switch first), a user-visible notice, per-chat settings.

## 6. Backward compatibility, security, alternatives

**Backward compatibility.** On by default since decision 9, on every channel, LTS
builds included. With `session.background_compaction` off, no code path changes. A
`dashboard.feature_previews.background_compaction` value an older build saved is not
read: the new key is unset on upgrade and so reads as on, including for an owner who
had switched the preview off; turning it off again is one switch in Settings > Chat.
An unreadable value reads as the default, on. No persisted format changes in phase 1
(the record is in memory).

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

## 7. Owner decisions (2026-12-17)

The four open questions (1-4) were answered, and 5-8 ruled, by the owner, zejiangg (maintainer
`iamwhatever`), on 2026-12-17. Phase 1 builds exactly these.

1. **Warm-cache switch.** Switch even when the cache is warm, but only between two
   turns, never mid-turn. The 2026-11-03 "a warm cache is never trimmed" ruling is about
   the context cap's trim and stays as it is.
2. **Summary model.** Follow the model today's compaction uses, the chat's own model;
   not `agent.role_models.background` (Haiku on the measured host).
3. **Chats in scope.** Every KAS chat except cron chats, behind a new Feature Preview
   (default off; since decision 9 the setting `session.background_compaction`, default
   on) that swaps normal compaction for background compaction. Context-cap
   chats (conductor, Bot) keep the context cap; the two coexist. Non-KAS harnesses are
   unchanged. Phase 1 reads "chat" as a dashboard chat (session key `dashboard:...`),
   whose turn start is where the switch runs; a channel thread's turns run outside it.
4. **Lines.** The switch line is the chat's autocompact setting (session, then agent,
   then global), held at or under 80%, KAS's own line. The start line is that minus 10
   points. With the preview on, Crew's own threshold compaction does not fire on those
   chats. The new context is the summary of the snapshot taken at the start line plus
   the rows after it. If KAS compacts the session on its own first (its history
   changed), the background summary is dropped.
5. **Setting floor.** If the chat's effective compact setting is below 50%, background
   compaction is off for that chat and today's compaction runs unchanged. At 50% and
   above the start line is `min(setting, 80%) - 10%`. The seed cap and the no-loop rule
   (section 4.1) stay as safety.
6. **Window floor.** Background compaction also needs the model's context window to be
   at least 400K tokens, read where the context meter reads it; below that, or unknown,
   today's compaction runs unchanged.
7. **The 80% cap.** The switch line is `min(setting, 80%)`: KAS summarizes on its own
   at about 80%, so a higher line would always be preempted by KAS's own summary. A
   slider hint for a setting over 80% on KAS is out of scope for phase 1.
8. **Default.** The preview stays default off until the "Default on when" bar in
   section 5 is met; each attempt writes one structured log line to measure it.
   Superseded by decision 9.

### Owner decision 9 (2026-12-25)

9. **On by default now, a regular setting, LTS included.** The owner, zejiangg
   (maintainer `iamwhatever`), ruled on 2026-12-25 that background compaction is on by
   default now, without waiting for the section 5 bar, and that its switch leaves
   Feature previews for Settings > Chat > Advanced, beside Auto-compact, as
   `session.background_compaction` (default `true`). The same default holds on every
   channel, LTS builds included, with no LTS-specific gate; decision 8 did not address
   LTS, where every preview read as off. The scope stays as decisions 3-6 set it (KAS
   dashboard chats, not cron, Incognito or Temporary chats, the two floors). An older
   build's preview value is not carried over: the retired
   `dashboard.feature_previews.background_compaction` key is ignored and the new key
   simply defaults on; anyone who wants it off turns it off once in Settings > Chat.
   The attempt log line stays. Recorded on the pull request:
   https://github.com/kirodotdev/KiroCrew/pull/59524#issuecomment-8076858626 (on by
   default, switch in Settings > Chat),
   https://github.com/kirodotdev/KiroCrew/pull/59524#issuecomment-8077531460 (LTS builds
   on by default too) and
   https://github.com/kirodotdev/KiroCrew/pull/59524#issuecomment-8082596907
   (2026-12-26: no carry-over; this supersedes the "carried over once" line of
   8076858626). Decision entry:
   [2026-12-25](../decisions/2026-12-25-background-compaction-is-on-by-default-in-settings-chat.md).
