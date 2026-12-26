---
title: Fold near-duplicate preferences out of the session-start preferences block
status: draft
author: dma9527
created: 2026-12-17
last-audited: 2026-12-17
audited-at: dc9e7448f8
doc-pr: 54875
implementation-prs: []
tracking-issues: [54442]
supersedes: []
superseded-by: []
---

# RFC: Fold near-duplicate preferences out of the session-start preferences block

- Status: draft. Asks for the maintainer design sign-off that [#54442](https://github.com/kirodotdev/KiroCrew/issues/54442) needs before code.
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
4. Folded rows are left out of the block. They are not budget omissions: the omission notice counts only kept rows. The block carries one more line when it folded anything: `[Folded N near-duplicate preferences; memory_recall shows all.]`
5. The injection receipt records a `preference_fold` stage with the mode, the policy version and each `(leader key, folded key)` pair, the same shape as `lesson_fold`.
6. A new key `memory.preference_fold`, `off` or `enforce`, default `enforce`. `off` reads nothing and renders today's block byte for byte.

Render only. No row is written, retired or re-keyed. `memory_recall`, the consolidation table and the hygiene sweep read the store and see every row as today.

### Part 2: measure write-side copies, shadow only

When backfill gives a consolidation-written `pref.*` row its vector, log whether it is the same item as an older live `pref.*` row: a count per day and the key pairs, kept for review. Nothing is merged or retired. A later revision of this RFC decides what a write-side merge does, using that data and the 0.90 to 0.95 band counts below.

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

## Why it is safe

- It is a two-way door. `memory.preference_fold = off` or a `git revert` restores today's block, and no stored data changes.
- The identity rule, the visit order and the leader-only comparison are the ones the rule block already ships with.
- The person's own preferences (`user_explicit`) always stay in the block's candidate set, and machine-written copies fold into them.
- A folded preference is still one `memory_recall` away, and the block says so.

## What does not change

- The 12,700-character cap and the request ranking.
- The fact origin gate and preference kind routing (R0b, R0c in rfc-memory-injection.md).
- The consolidation table, the delete fence, and the hygiene sweep's `pref.*` exemption.

## Alternatives not taken

- **Raise the cap.** Every session pays for it, and part of the extra room still goes to copies.
- **Fold at 0.90 now.** It folds three times as many rows, but the band has not been checked for wrong merges, and one request lost rows in the prototype.
- **Merge copies at write time now.** It changes stored data. Part 2 collects the data to design it.
- **Sweep `pref.*` in the hygiene job.** rfc-memory-hygiene.md exempts `pref.*` on purpose, because those rows describe the person.

## Open questions

- Q1. Should Part 1 have its own key, `memory.preference_fold`, or follow `memory.lesson_fold`? Proposed: its own key, so each block rolls back alone.
- Q2. Is a 0.90 to 0.95 band count worth logging in Part 1 too, so the threshold question has data from render as well as from write? Proposed: yes, as receipt counts only.

## Build

One code PR after sign-off: the fold in `vector_memory_runtime/semantic.py`, the key in `config/memory_sections.py`, a `PREFERENCE_FOLD` stage in `injection_receipts.py`, the Preferences rows in rfc-memory-injection.md's budget tables, the preferences block in `docs/system-specs/modules/memory-skills-hooks.md`, and `test/test_memory_preference_fold.py`. Part 2 is a second, shadow-only PR.
