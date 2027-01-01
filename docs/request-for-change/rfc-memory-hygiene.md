---
title: Keep semantic memory small enough for consolidation to dedupe against
summary: "Accepted 2026-12-15 by maintainer bolichen97 as a default-off experiment, in [the sign-off on #23591](https://github.com/kirodotdev/KiroCrew/pull/23591#issuecomment-7752265136). Part 1 is on main from [#24511](https://github.com/kirodotdev/KiroCrew/pull/24511) (`memory.kind_routing`). Part 2, the five-pool selection behind `memory.consolidation_selection` (default `newest`), is built in [#23591](https://github.com/kirodotdev/KiroCrew/pull/23591). Parts 3 and 4 (the daily sweep and fact restore) are not built. Verified at `36fa527291`: `_bounded_semantic_table` on main keeps the newest rows under `_SEMANTIC_PROMPT_CAP_PER_CONSOLIDATION`. Tracks [#16354](https://github.com/kirodotdev/KiroCrew/issues/16354)"
status: accepted
author: iamwhatever
created: 2026-10-22
last-audited: 2026-12-15
audited-at: 36fa527291
doc-pr: null
implementation-prs: [24511, 23591]
tracking-issues: [16354]
supersedes: []
superseded-by: []
---

# RFC: Keep semantic memory small enough for consolidation to dedupe against

- Status: accepted. Maintainer bolichen97 accepted part 2 on 2026-12-15 as a default-off experiment, in [the design sign-off on #23591](https://github.com/kirodotdev/KiroCrew/pull/23591#issuecomment-7752265136): the default `memory.consolidation_selection: newest` stays byte for byte as main, and only an owner who opts in to `relevance` gets the five-pool selection that part 2 now describes, and the deletes it can reach. Part 2 is built in [#23591](https://github.com/kirodotdev/KiroCrew/pull/23591) and takes effect when it merges. Part 1, as amended on 2026-10-26, is on main from [#24511](https://github.com/kirodotdev/KiroCrew/pull/24511): `memory.kind_routing` and the `SemanticRejectCode.WORK_STATE` refusal; since 2026-11-20 `memory.kind_routing` defaults to `enforce` by the owner's decision on early shadow data, with `off` as the rollback; its `shadow` mode has since been removed (a stored `shadow` reads as `enforce`). Parts 3 and 4 are not built: no daily sweep or fact restore exists. Code references were read at `36fa527291`.
- Author: iamwhatever
- Created: 2026-10-22
- Tracks [#16354](https://github.com/kirodotdev/KiroCrew/issues/16354) and answers its "Direction to decide".
- Related: [#15659](https://github.com/kirodotdev/KiroCrew/pull/15659) (the 64 KiB cap and the delete fence), [#15537](https://github.com/kirodotdev/KiroCrew/issues/15537) (the report), [#15117](https://github.com/kirodotdev/KiroCrew/issues/15117) (fact revival), [#20448](https://github.com/kirodotdev/KiroCrew/issues/20448) (empty nightly summaries), [#20445](https://github.com/kirodotdev/KiroCrew/issues/20445) / [#20446](https://github.com/kirodotdev/KiroCrew/issues/20446) / [#20447](https://github.com/kirodotdev/KiroCrew/issues/20447) (lesson budget, receipts, lifecycle), [#9163](https://github.com/kirodotdev/KiroCrew/issues/9163) (authority order at lesson-dedup deletes), [#19830](https://github.com/kirodotdev/KiroCrew/issues/19830) (user-facing memory cleanup).
- Complements [rfc-consolidation-fresh-conversation.md](rfc-consolidation-fresh-conversation.md).

## Problem

Semantic memory only grows. Consolidation writes facts, and nothing removes them.
Once the store is past the prompt cap, the model cannot see most rows, so it cannot
update them and mints new keys instead.

The numbers below are from one developer host. Store counts are from
2026-10-20 unless marked 2026-10-22.

| Measure | Value |
|---|---|
| Live semantic rows | 9,953 (`project.*` 9,309, lessons 554, `pref.*` 48, `user.*` 42) |
| Live semantic rows, 2026-10-22 | 10,759 |
| `project.*` rows ever written / ever deleted | 9,422 / 113 |
| Semantic creates, 2026-09-11..10-02 (cap absent, most jobs failed) | 143 in total |
| Semantic creates, 2026-10-04..10-19 (after #15659) | 8,523 in total, 154-939 a day; 120 deletes |
| Rows the 64 KiB table shows | newest 361 of 9,953 (3.6%); 13 of 554 lessons |
| `project.*` rows that look like one-off work state (key or value heuristic) | about 65% |
| Rows repeating another row's exact value | 1,074 (827 of them short values like `true`, `0`, `6`) |

How it happens, at `e844065dea`:

1. `_bounded_semantic_table` (`history_consolidation_memory.py`) fits the table
   into `_SEMANTIC_PROMPT_CAP_PER_CONSOLIDATION = 65_536` characters by keeping
   the newest `updated_at` rows.
2. The prompt (`history_consolidation_pass.py`) says "If a key already covers the
   same topic, UPDATE that key ... Do NOT create near-duplicate keys". The model can
   only do that for the 3.6% it sees.
3. A new key gets a fresh `updated_at`, so it stays visible and pushes older rows
   further down.
4. `_withhold_unseen_deletes` refuses a delete of a key the model never saw. That
   fence is correct and stays. It also means consolidation can remove neither copy
   once both are below the cut.
5. No scheduled sweep exists for semantic memory. `knowledge/dedup.py` is the
   Knowledge Base's document sweep only.
6. Nothing screens one-off work state at write time.
   `contains_volatile_lesson_fact` screens lessons for model identity and model
   pins, nothing else.

Most of what piles up is work state, not knowledge. A typical row looks like
`project.x.pr1234_status = "merged"`. It is true for a day and useless after.

Lessons are in better shape. `write_lesson` (`vector_memory_runtime/lesson_write.py`)
dedups at write time against every lesson in the scope, not just the visible ones:
substring containment, shared keywords of at least 50% of the larger set, or cosine
above 0.85. It is scope-local (`lesson_rows_in_scope`) and follows
`tier_permissions`. On 2026-10-22 the only exact-text duplicate is one global copy
plus one repo-scoped copy of the same rule. On 2026-10-20, 23 same-scope pairs had
keyword Jaccard of at least 0.25, and 14 of them fell below both the keyword-overlap
and the cosine threshold.

## How this fits the fresh-conversation RFC

[rfc-consolidation-fresh-conversation.md](rfc-consolidation-fresh-conversation.md)
stops jobs stacking inside one conversation. By its own numbers a job is about
80 KB, about 65 KB of it the semantic table. That is the 64 KiB cap, filled. It
leaves "fewer jobs" (its option E) as a follow-up.

This RFC does not change how many jobs run or how a conversation is reset. It
changes what a job writes (fewer one-off rows) and which rows fill the table
(the ones that matter to this span). Once the store fits under the cap again,
each job also carries less. Fewer jobs stays with #20448 and option E.

## Proposal

Four parts. Each ships behind its own flag and can land alone.

### 1. Screen one-off work state at write time

Before a consolidation semantic write, refuse a `project.*` item when both hold:

- the key names a work item: a PR, issue or CR number, a round, cycle or wave
  counter, or a SHA;
- the value is a bare state: a boolean, a number, a status word (`merged`,
  `open`, `green`, `pending`, ...), a SHA or a path.

The refusal uses a new `SemanticRejectCode` added to `_AUDITABLE_REJECT_CODES`,
so `log_reject_event` records it in `memory_events` like every other audited
reject. The prompt gains one line: events go in `episodic`, not in `semantic`.

It never applies to `source="user_explicit"`, to `pref.*` or `user.*`, or to
lessons. It runs on both write paths (`_write_structured_memory` and the member
store's `apply_consolidation`), placed next to `_withhold_unseen_deletes` so the
two cannot drift.

On 2026-10-22 this narrow rule matches 596 of 10,091 live `project.*` rows (6%).
The key test alone matches 4,812 (48%). The wider set is left to the sweep's
aged rule, because a work-item key can hold a durable decision.

**Amendment, 2026-10-26: the class comes from the model.** A hand-graded
sample of 300 live `project.*` rows found 65.3% one-off work state. The narrow
rule above was 100% precise there but caught only 16% of it; a key-or-value
rule caught 79% but flagged half the durable facts. So the screen does not use a
regex. The prompt asks for a `kind` on each semantic item (`fact`, `event` or
`state`), and `memory.kind_routing` routes by it with the same exemptions and on
the same two write paths. It answers question 1 below with "refuse" for now: a
`state` item is refused under a new audited `SemanticRejectCode`, and an `event`
is still written as a fact. Rewriting an `event` as a dated episodic record is
deferred. It shipped `off` by default, with `shadow`
(write as today, log what routing would do, inside fixed caps) and `enforce` opt-in.
Since 2026-11-20 the default is `enforce`, and the consolidation prompt asks no `kind`
under any mode: `enforce` asks the separate label call `shadow` measured (rules version 4)
before the writes, so it drops what the shadow log counted. Once `enforce` became the
default, `shadow` was removed: the setting takes `off` or `enforce`, and a stored
`shadow` reads as `enforce`. The spec's Consolidation Integration section holds the detail.

### 2. Pick the table by relevance (the hybrid in #16354)

Answer to #16354: **hybrid**, behind a setting. As first proposed, the same 64 KiB
budget held two slices: about three quarters rows nearest the span, a quarter the
newest. The design accepted on 2026-12-15 and built in #23591 differs: it fills the
budget from five pools, because two slices still leave two kinds of row unshown for
good. Old rows nothing in the span matches are never shown, so they can never be
deleted. A lesson can only be deleted once it is shown, and lessons compete with
facts on recency.

`memory.consolidation_selection` picks the cut of an over-cap table:

- `newest` (the default) is the newest-first cut that main has today, word for word
  (`_newest_semantic_table`). No row is scored and nothing new is stored.
- `relevance` (opt-in) fills the block from five pools, in order. Each row is taken
  once and priced at what it adds to the rendered block
  (`history_consolidation_selection._bounded_semantic_table`):
  1. **Rotation**, up to 8 KiB (`_SEMANTIC_ROTATION_CHARS_PER_CONSOLIDATION`): the
     rows after the last key the previous pass's slice reached, in key order and
     wrapping. Its first row only has to fit the block, so every slice reaches at
     least one row past the cursor. This is the pool that makes every row
     deletable in turn.
  2. **Lessons**, up to 8 KiB (`_SEMANTIC_LESSON_CHARS_PER_CONSOLIDATION`):
     `lesson.*` rows, newest first. Not ranked by relevance: `write_lesson` already
     dedups a new lesson against its whole scope.
  3. **Recency**, up to 8 KiB (`_SEMANTIC_RECENCY_CHARS_PER_CONSOLIDATION`): the
     newest facts, including rows whose vector is still deferred.
  4. **Relevance**, the rest: facts that score above zero against the span's user
     rows, best first.
  5. **Backfill**: whatever still fits, newest first, lessons last.

  The three allowances cap their pools and reserve nothing. A row wider than the
  room is passed over, never cut.

Relevance is `score_consolidation_rows`
(`vector_memory_runtime/consolidation_relevance.py`). It is the V1 chat path's row
score (`text_scoring._semantic_row_score`): key words count 3, value words 1, blended
with the cosine of one `PRIORITY_BULK` embed of the span against the stored row
vectors. A span is many messages, so a word that more than a tenth of the rows hold
does not count. The embed has a 20 s deadline and the scan stops waiting 10 s later.
Any failure falls back to rotation and recency, so a pass never raises on it.

The rotation's position is one `memory_meta` key,
`consolidation.semantic_rotation_after`. It moves by compare-and-set only after the
model's answer is applied, under the same write hold as the pass's other writes. Two
passes can show a slice twice but never skip one.

What stays the same:

- The visible set is exactly the rows rendered. `_withhold_unseen_deletes`
  reads that set and is unchanged.
- The omission notice still tells the model the table is partial. Under
  `relevance` it says relevance chose the rows only when some row scored above zero.
- Rows render in key order, whole or not at all, as now.
- A store under the cap renders whole and byte-identical to today, under either
  setting, and costs no embed.

The spec section on the bounded table in
`docs/system-specs/modules/memory-skills-hooks.md` describes the built design.

### 3. A deterministic daily sweep, no LLM

Once a day, outside the consolidation queue, per store. Every fact rule reads
`project.*` rows only; `pref.*` and `user.*` are never swept, the same exemption
as part 1.

| Rule | What it retires |
|---|---|
| Same value in one family | rows in one `project.<name>.*` family with the same non-trivial value (24+ characters); the newest survives |
| Same stem | keys that differ only by a `_v2`, `_final`, `_new` or SHA suffix; the newest survives |
| Cross-scope identical lessons | a repo-scoped lesson whose rule equals a global one; proposed only (see below) |
| Aged work state | rows that match the part 1 screen and were not updated for N days (default 14) |

On 2026-10-22 the first three rules match 261 extra copies, 161 stem groups
(329 rows) and 1 lesson. The aged rule matches 220 rows. The 261 is far below the
1,074 in the Problem table because that count spans the whole store and every
value length, while this rule stays inside one family and skips values under 24
characters.

How it retires:

- **Supersede, never hard-delete.** It uses `delete_semantic` with
  `superseded_by` and `supersede_reason`, the path lesson dedup already uses.
  That stamps the record `superseded` and writes `memory_revisions` and
  `memory_events`. It passes `expect_value_json`, so a row that changed since the
  sweep read it is left alone.
- **Bounded.** At most a fixed number of rows per run (default 200).
- **Dry-run first.** The first runs only write a report: counts per rule and the
  keys they would retire. Applying is a separate setting.
- **Never retires `user_explicit` rows or user-saved lessons.** For those it
  writes an owner proposal instead, which the owner accepts or ignores.
- **Member (V2) stores keep owner review.** There a consolidation delete already
  becomes an owner proposal (`apply_consolidation` calls `propose_conflict`), so
  the sweep only proposes on a V2 store and never tombstones directly.
- Lessons are proposed, never retired, until #9163 settles authority order at
  lesson-dedup deletes.

"Not recalled for N days" would be a better aged rule than "not updated". Facts
have no recall stamp today: `last_accessed_at` is written only for episodic rows,
and the `semantic_memory` view does not expose it. Adding a
debounced stamp for facts, the way episodic does it, is the prerequisite for that
rule. Until then the aged rule reads `updated_at`.

### 4. Undo

- **See and restore one by one.** `/api/memory/retired` and
  `/api/memory/retired/restore` list and restore episodes only today. Extend both
  to facts the sweep superseded. Restore clears the tombstone in place, like the
  episode restore, so the row keeps its key, revision history and vector.
- **Revival stays a proposal.** At `e844065dea`, `_write_semantic` turns a
  non-user write to a tombstoned key into an owner proposal, not a silent revival
  (the #15117 class). The sweep keeps that path. Each such proposal for a
  sweep-retired key is counted, so a rule that retires live facts shows up.

## Cost

- Part 1: a regex check per semantic item. Nothing measurable.
- Part 2: one local embed of the span per job, plus the existing scorer over the
  rows. The table stays at or below 64 KiB.
- Part 3: one indexed scan per store per day, no model call.
- Consolidation today on this host: about 10-38 credits a day since 2026-10-03,
  under 1% of all usage, on a small model. A smaller store lowers it; nothing here
  raises it.

## Alternatives considered

| Option | What it is | Assessment |
|---|---|---|
| A | Screen + hybrid table + deterministic sweep (this RFC) | Chosen. Stops most of the growth at the source and lets the model dedupe against the rows that matter. |
| B | Raise the cap | Rejected. In September the prompt carried the whole table (about 560-640K characters) and most jobs failed. |
| C | An LLM cleanup pass | Rejected for now. It costs a model call over the whole store, and its deletes need the same fences anyway. |
| D | TTL only | Rejected. Age alone retires durable facts, and leaves duplicates that are new. |
| E | Do nothing | Rejected. The store gained 154-939 rows a day on this host, and the share the table can show keeps falling. |
| F | Recency-only, and say so in the spec | Rejected as the answer to #16354. It cannot surface the originals new rows duplicate. |

## Safety and undo

No existing fence gets weaker:

| Fence | Status |
|---|---|
| `_withhold_unseen_deletes` | Unchanged. It reads the rendered set, which part 2 still defines exactly. |
| `user_explicit` precedence in `_write_semantic` | Unchanged. Part 1 skips user writes; part 3 only proposes for user rows. |
| Scope-local lesson dedup (`lesson_rows_in_scope`) | Unchanged. Part 3 only proposes cross-scope matches. |
| `tier_permissions` | Unchanged. Part 3 retires no lessons. |
| Tombstone revival becomes a proposal | Unchanged, and now counted. |
| Owner review of automated deletes on member (V2) stores | Unchanged. The sweep only proposes there. |

Every retirement is a supersede with a revision and an event, restorable one row at
a time. Turning a flag off stops new retirements and leaves earlier ones restorable.

## Rollout

1. Part 1 behind a flag, on by default for new installs after one release of
   report-only logging.
2. Part 2 behind `memory.consolidation_selection`, default `newest`. Compare
   duplicate creates per job with it on and off before the default changes.
3. Part 3 in dry-run for at least a week. Read the reports, then enable apply with
   the per-run bound.
4. Part 4's fact restore lands before part 3 can apply.

## Measures

Read daily, per store:

- Live rows per family, and the one-off share.
- Duplicate groups (same value in one family, same stem).
- Share of rows the table can show, and table bytes per job.
- Rows created per day, and the 14-day rebound after a sweep.
- Revival proposals for sweep-retired keys.
- Consolidation credits per job.

## Questions for reviewers

1. Should a screened write be refused, or rewritten as an episodic event? Refusal
   is simpler; rewriting keeps the event.
2. Is 3/4 relevance and 1/4 recency a sound default split? Answered on
   2026-12-15: the accepted design uses the five pools in part 2 instead.
3. Should the aged rule wait for a fact recall stamp, or ship on `updated_at`?
4. Once the store fits under the cap, should the table budget drop below 64 KiB?
5. Should the sweep report surface in the dashboard as the start of #19830's
   user-facing cleanup?
