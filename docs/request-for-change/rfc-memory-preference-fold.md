---
title: Fold near-duplicate preferences out of the session-start preferences block
summary: "Accepted 2026-12-29 by maintainer bolichen97 in [the decision on #54875](https://github.com/kirodotdev/KiroCrew/pull/54875#issuecomment-8208515854). Nothing built on main; tracks [#54442](https://github.com/kirodotdev/KiroCrew/issues/54442). `get_preferences_context` (`src/kiro_crew/vector_memory_runtime/semantic.py`) still renders every eligible `pref.*` row with no fold."
status: accepted
author: dma9527
created: 2026-12-17
last-audited: 2026-12-29
audited-at: 746dedd509
doc-pr: 54875
implementation-prs: []
tracking-issues: [54442]
supersedes: []
superseded-by: []
---

# RFC: Fold near-duplicate preferences out of the session-start preferences block

- Status: accepted. Maintainer bolichen97 accepted the design as it reads at `d40ace081b`, with Q1 and Q2 as written under "Decided questions", in [the decision on #54875](https://github.com/kirodotdev/KiroCrew/pull/54875#issuecomment-8208515854). Nothing built yet; tracks [#54442](https://github.com/kirodotdev/KiroCrew/issues/54442).
- Extends [rfc-memory-injection.md](rfc-memory-injection.md): its P3 item identity and its render-time leader fold (D) cover the rule block, and this applies the same fold to the Preferences block, which that RFC records as unchanged.
- Related: [#52526](https://github.com/kirodotdev/KiroCrew/issues/52526) (task facts left out when many preferences rank above them), [#29298](https://github.com/kirodotdev/KiroCrew/issues/29298) (consolidation writes task decisions as `pref.*` facts), [rfc-memory-hygiene.md](rfc-memory-hygiene.md) (its sweep exempts `pref.*`).

## The problem

`get_preferences_context` (`vector_memory_runtime/semantic.py`) renders every eligible `pref.*` row. Over `_PREFS_STARTUP_CAP = 12_700` characters it orders the rows by lexical overlap with the request and keeps whole rows until the cap. Nothing groups rows that say the same thing. The rule block does group them: `memory_lesson_fold` leaves out near-duplicate rules under `memory.lesson_fold = enforce`, the default.

Paraphrases share most of their words, so when one copy matches the request its siblings rank right beside it and take the room another preference would have used.

Measured on one long-lived default store (a read-only copy, 2026-12-17, main `dc9e7448f8`):

| What | Value |
|---|---|
| Live `pref.*` rows | 803, all with a 1024-dim vector in the recorded space |
| Rendered size | 278,135 characters, 22 times the cap |
| Writers | 760 consolidation, 20 migration, 19 `user_explicit` |
| Rows the rule block's fold would leave out (`same_item`, cosine >= 0.95) | 68 |
| Same fold at cosine >= 0.90 | 238 |

Copies keep arriving. Counting each row created when an older live row was already the same item:

| Month (2026) | New `pref.*` rows | Copies at 0.95 | Copies at 0.90 |
|---|---|---|---|
| October | 187 | 13 | 50 |
| November | 506 | 61 | 203 |
| December, to the 17th | 71 | 6 | 19 |

The consolidation prompt tells the model to update a key that already covers a topic. It can do that only for rows its bounded semantic table shows, so it writes a new key for the others.

## The decision (proposed)

### Part 1: fold the preferences block at render

1. Before the cap is applied, `get_preferences_context` groups the eligible rows with `memory_item_identity.leader_fold`: one item per row, tier `preference`, no scope, the row's stored vector in the store's recorded embedding space, and `user_taught` set for `source = "user_explicit"`.
2. Visit order is the rule block's: user-taught rows first, then newest `updated_at` first. Each row is compared only with leaders already kept, so a chain of near pairs never joins two different preferences. A user-taught row is always a leader and is never folded.
3. Identity is `same_item` unchanged: equal normalized text, or stored vectors at cosine >= `SAME_ITEM_COSINE` (0.95). A row with no usable vector folds on equal text only.
4. An item's `text` is the row's rendered value when that value is at least 24 characters after `normalize_text`, the bar rfc-memory-hygiene.md uses for a non-trivial value. A shorter value is prefixed with its key (`pref.a: true`), so two short values such as `true` or `off` under different keys never match on text and can join only by vector.
5. A row folds into a leader only when every negation word and every number in the row also appears in the leader. Negation words are `not`, `never`, `no`, `don't`, `do not`, `doesn't`, `does not`, `can't`, `cannot`, `won't`, `without`, `avoid`, and the Chinese 不, 别, 禁止, 无, 勿, matched after `normalize_text` with the curly apostrophe read as `'`. Numbers include times (`09:00` and `17:00` are different numbers). Only calendar dates in the form `YYYY-MM-DD` are left out of the number check, because paraphrases of one preference often carry different "said on" dates. A copy that adds a negation or a number the leader lacks stays a leader, so folding never removes a negation or a number from the block. This guard is weaker than the rule block's, which requires the same NOT-clause on both rows: here the leader may carry a negation or a number the copy lacks. That is safe because the leader is the row that stays in the block.
6. Groups, not rows, are ranked: each group takes the best request relevance of any of its rows. The block shows the group's leader. When the leader does not fit the room left, the next row of the group in request order that carries every negation word and number of the leader is shown in its place. A user-taught leader is never replaced. A group with no row that fits is a budget omission and is counted as one.
7. Folded rows are left out of the block and are not counted as budget omissions. The block carries one more line when it folded anything: `[Folded N near-duplicate preferences; memory_recall shows all.]` That line is part of the header and counts inside the 12,700-character cap.
8. The injection receipt records a `preference_fold` stage with the mode, the policy version and each `(leader key, folded key)` pair, the same shape as `lesson_fold`. It also counts the pairs at cosine 0.90 to 0.95 that the fold leaves apart, counts only.
9. A new key `memory.preference_fold`, `off` or `enforce`, default `enforce`. `off` reads nothing and renders today's block byte for byte. Under `enforce` the fold runs on every render, also when the whole block fits the cap, so a block under the cap is no longer byte-identical to today's: it loses its folded rows and gains the fold line. Only `off` keeps today's bytes.

Render only. No row is written, retired or re-keyed. `memory_recall`, the consolidation table and the hygiene sweep read the store and see every row as today.

### Part 2: measure write-side copies, shadow only

When backfill gives a consolidation-written `pref.*` row its vector, log whether it is the same item as an older live `pref.*` row, under the Part 1 identity and guard. The record goes to the bounded stage log the injection receipts already keep (`stage-log.json`, `memory_kind_routing` caps): one counter entry per UTC day, kept `COUNTER_DAYS_KEPT` (400) days, and the key pairs as samples, at most `SAMPLES_PER_DAY` (150) a day, `SAMPLES_TOTAL` (2,000) and `SAMPLE_BYTES_CAP` (1 MB) in all, for `SHADOW_SAMPLE_WINDOW_SECS` (14 days) after the first one. Only keys are stored, never values. Nothing is merged or retired. A later revision of this RFC decides what a write-side merge does, using that data and the 0.90 to 0.95 band counts below.

## Prototype

The fold in Part 1 was built against `dc9e7448f8` (about 50 lines in `semantic.py`, reusing `leader_fold` and `store_space`) and run on the copy above at the production cap. Distinct preferences in the rendered block, counted as groups at cosine 0.90:

| Request | Today | Fold at 0.95 (proposed) | Fold at 0.90 (not proposed) |
|---|---|---|---|
| a status check | 31 | 34 | 42 |
| a code review request | 16 | 24 | 26 |
| a design document request | 26 | 26 | 23 |
| a chat message to a colleague | 20 | 24 | 39 |

- Cost: one render went from about 35 ms to about 55 ms on 803 rows.
- A hand check of six random folded pairs at each threshold found no pair that stated two different preferences. Six is a small sample; the code PR adds a labelled set.
- At 0.90 the design document request lost three rows: the kept leader is the newest copy, and it was longer than the copy it replaced. That, and no wider check of the band, is why 0.90 is not proposed.
- `test_memory_on_demand`, `test_context_memory_lessons`, `test_vector_memory_composition_contract`, `test_relevance_token_cache` and `test_memory_lesson_fold` (226 tests) pass with the fold on.

The table was measured with the value alone as `text`. A later hand check of 30 random folded pairs found 2 that stated different preferences, both short values (`"off"` under two keys, `true` under two keys); rule 4 keeps both apart. On the same store re-read on 2026-12-29 (840 rows), rules 4 and 5 together fold 51 rows; rule 5 turns down 36 candidate matches whose copy adds a negation word or a number. The code PR re-measures the table under the final rules.

## Why it is safe

- It is a two-way door. `memory.preference_fold = off` or a `git revert` restores today's block, and no stored data changes.
- The identity rule, the visit order and the leader-only comparison are the ones the rule block already ships with.
- The person's own preferences (`user_explicit`) always stay in the block's candidate set, and machine-written copies fold into them.
- A folded preference is still one `memory_recall` away, and the block says so.

## What does not change

- The 12,700-character cap, and the request ranking function (`order_by_request_relevance`), which rule 6 applies per group.
- The fact origin gate and preference kind routing (R0b, R0c in rfc-memory-injection.md).
- The consolidation table, the delete fence, and the hygiene sweep's `pref.*` exemption.

## Alternatives not taken

- **Raise the cap.** Every session pays for it, and part of the extra room still goes to copies.
- **Fold at 0.90 now.** It folds three times as many rows, but the band has not been checked for wrong merges, and one request lost rows in the prototype.
- **Merge copies at write time now.** It changes stored data. Part 2 collects the data to design it.
- **Sweep `pref.*` in the hygiene job.** rfc-memory-hygiene.md exempts `pref.*` on purpose, because those rows describe the person.

## Decided questions

- Q1. Part 1 has its own key, `memory.preference_fold`, so each block rolls back alone.
- Q2. Part 1 logs the 0.90 to 0.95 band as receipt counts only (rule 8).

## Build

One code PR after sign-off: the fold in `vector_memory_runtime/semantic.py`, the key in `config/memory_sections.py` and its row in `src/kiro_crew/docs/configuration.md`, a `PREFERENCE_FOLD` stage in `injection_receipts.py`, the Preferences rows in rfc-memory-injection.md's budget tables, the preferences block in `docs/system-specs/modules/memory-skills-hooks.md`, and `test/test_memory_preference_fold.py`. The tests cover at least: two short equal values under different keys stay apart (`pref.a: true`, `pref.b: true`); two equal values of 24 characters or more fold; a copy that adds a negation word or a number stays a leader, including a curly-apostrophe `don’t` and two rows that differ only in a time (`at 09:00`, `at 17:00`); two rows that differ only in a `YYYY-MM-DD` date fold; the fold runs and the fold line appears when the block fits the cap; a user-taught row is never folded and never replaced; a leader that does not fit is replaced by a fitting row of its group; and the fold line counts inside the cap. Part 2 is a second, shadow-only PR.
