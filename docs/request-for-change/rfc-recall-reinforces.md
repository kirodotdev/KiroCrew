---
title: A memory an agent found helpful or wrong, after using it, moves in recall
summary: "Phase 1 (the `memory_rate` tool, the `memory_verdicts` table, the recall hint, the records API fields; no ranking change) is #54852. Before it: Verified at `9f02d2b313`: no tool lets an agent say a memory helped, and `memory_usage` (#45441) counts retrieval on V2 and ranks nothing (`memory_usage.py`). Revision 2 proposes `memory_rate(id, verdict, replaced_by?)`: after using a memory the agent marks it helped, or wrong or out of date; only those verdicts move ranking, by at most 2% of each scoring site's range, on V1 and V2, and retrieval counts for nothing; with no verdict every score stays as today, except that a V1 edit restarts the experience's fade. Revision 1 (counted recalls slow a V1 fade) was approved 2026-11-26 and is replaced by it. Tracks [#42180](https://github.com/kirodotdev/KiroCrew/issues/42180)"
status: accepted
author: buluoray
created: 2026-11-26
last-audited: 2026-12-09
audited-at: 9f02d2b313
revision: 2
doc-pr: 43081
implementation-prs: [54852]
tracking-issues: [42180, 43083]
supersedes: []
superseded-by: []
---

# RFC: A memory an agent found helpful or wrong, after using it, moves in recall

**Status:** accepted (revision 2, accepted by the memory area's owner on 2026-12-18). Phase 1 is built in #54852.
Revision 1 (#43081, guard rewritten in #43099) made a recall that relevance
earned slow a V1 experience's fade; the maintainer approved that design on
2026-11-26. Revision 2 changes what counts: **retrieval counts for nothing.**
An agent's own verdict, given after it used the memory, is the only use
signal that moves ranking; on V1 an edit also restarts the fade, as in
revision 1.
The verdict is "helped" or "wrong or out of date". Code was read at
`9f02d2b313`.

## Summary

| # | Change | Kind |
|---|---|---|
| 1 | A new tool, `memory_rate(id, verdict, replaced_by?)`: after the agent used a memory, it says the memory helped, or that it was wrong or out of date (optionally naming the memory that replaced it) | new tool |
| 2 | Verdicts live in a table of their own, `memory_verdicts`, in the store's database. Retrieval never writes it. An edit to the memory clears its verdicts | new derived table |
| 3 | Recall adds a verdict lift to a row's score, at most 2% of that scoring site's range up or down, on V1 and V2. Helped lifts; wrong drops, and lifts the row it names as the replacement | changed ranking |
| 4 | A row whose latest verdict is `wrong` carries a short note in the recall reply, naming the replacement | changed recall text |
| 5 | On V1, helped verdicts (not recalls) slow an experience's fade, with revision 1's formula | changed ranking |
| 6 | On V1, an edit restarts the experience's fade from the edit day, with or without a verdict (revision 1's edit rule, kept) | changed ranking |
| 7 | A memory with no verdict scores as today, except a V1 experience edited since it was written (row 6) | migration |

## 1. Problem

Ranking cannot tell a memory that helped from one that was only returned.
`memory_usage` (#45441) counts retrieval: "the times recall returned the row"
(the `kiro_crew.memory_usage` module docstring), and nothing ranks by it
(same docstring: "it enters no score, decay or eviction").
Revision 1 would have ranked V1 rows by such counts, guarded so a row shown
because it is strong does not get stronger for being shown. A retrieval count
stays a count of what ranking already chose, however it is guarded.

Two measured weak spots point at the same missing signal:

- In 61 real `memory_recall` calls, 19% of the returned rows answered the
  question (local dataset, family `agent_recall`).
- All 14 wrong answers in the 105-question run were "which is newest"
  questions, 12 of them "this PR had several heads; which head merged?". Two
  rows held two values for one fact, and nothing said which was current.

Only the agent that used a memory knows whether it helped, or whether it found
it false. Defining "the same fact" in code is hard and is not attempted here:
the agent that hit the conflict says so.

## 2. The tool

```
memory_rate(id: str, verdict: "helped" | "wrong", replaced_by?: str)
```

- `id`: a memory in the store this session's `memory_recall` reads, in any
  form the agent is shown: `[memory:<id>]`, `<id>`, `key:<key>`, or a pinned
  label `<kind> <key>` (`pinned_memory._label`). A recall line shows each Crew
  row as `[memory:<id>@<version>]`: four hex characters of a hash of the value
  that line shows (a fact's stored value, an episode's text). An id whose version
  differs from the memory's value at rating time answers
  `changed since you read it` and writes nothing, so a verdict on a value is not
  stored against an edited value (a changed value keeps its version once in
  65,536 edits). An id without a version is rated as is.
- `verdict`: `helped` (the agent used it and it was right and useful) or
  `wrong` (the agent used it and found it false or out of date).
- `replaced_by`: only with `wrong`; a memory in the same store that holds the
  current value.
- One memory per call. Rating two memories is two calls in the same step,
  which costs no extra model call (section 6).
- Answer: one line: `rated`, `changed to wrong`, or why nothing was written
  (`no such memory`, `already rated today`, `changed since you read it`, or a
  refusal below).

**A rating is a memory write.** `memory_rate` is refused, with the same
refusal the other memory write tools give, in three cases: where
`capabilities.memory_writes` is off (the governance gate `learn_add` and
`pinned_memory` pass through, `_vet_memory_writes_governance`), where the
config stops memory writes (`memory_writes_off_key`), and in an incognito or
temporary session. Nothing is stored and ranking does not move. `learn_remove`
stays as it is today; it is out of scope here.

The tool does not check that this session was shown the id. The gateway does
not keep a per-session record of the ids it rendered on every path (the
session-start blocks only touch `last_accessed_at`), such a record would be
lost on a restart, and a redacted id can differ from the stored one. The
per-row daily cap (section 3) bounds what a stray rating can do instead.

There is no "not helpful" verdict. A memory that was shown and not used is
already the common case and carries no information about the memory: the task
may simply not have needed it. Counting it would push down every rarely-needed
rule, and safety rules are rarely needed by design (`memory_dream_retire.py`
holds them back from retirement for this reason). "Wrong" is different: the
agent acted on it and found it false.

## 3. When the agent calls it, and how it learns to

**When:** after the work that used the memory, never at retrieval.

**Cap: one verdict per memory per UTC day, across all sessions of the store.**
A cron that starts a fresh session every wake, or a conductor's sixteen
workers, still add one verdict a day to a row. A second call the same day
answers `already rated today`, with one exception: a `wrong` after that day's
`helped` replaces it (`changed to wrong`), so an agent can correct itself. The
cap is kept in the table (section 5), so a restart does not reset it.

**Today agents rarely use optional memory features.** They recall on their own
in 1.4% of worker turns (57 of 4,005). In 503 recall calls they chose `latest`
twice and `exact` never, though 40 of the 105 questions asked for the newest
value and 20 named an identifier. A tool the agent is only told about in its
description will mostly not be called.

**How the call gets made anyway.** A one-sentence hint in each `memory_recall`
reply that holds at least one row of a Crew store:

> After you use a row: memory_rate(id, "helped"), or "wrong" with replaced_by, in your next tool step.

- In `mode` auto the reply is one JSON value, so the hint is a field of it,
  `rate_hint`, counted against the reply's size like `took_seconds`. In the
  other modes it is a line beside `Took N s.` (`TOOK` in
  `kiro_crew.mcp_tools.learn`).
- It is left out when the reply holds only rows that cannot be rated: notebook
  rows (`markdown:<path>`) and rows from a provider that replaces Crew memory
  (`memory_provider.render.recall_rows`).
- It adds about 30 tokens to such a reply and no model call. No line is added
  to any system prompt or block a person reads.

A turn-end reminder (the gateway asks again after the turn) was weighed and is
not proposed: it costs one more model call per such turn and comes after the
agent has finished. If phase 1's numbers show agents still do not rate
(section 13), the next step is one line at the start of the next turn
naming the rows recalled last turn: about 40 tokens, no extra model call.

**Which memories carry an id the agent can pass.** Rows of a `memory_recall`
reply (facts and episodes in every mode; lessons in the modes other than
auto), the V2 session-start experience block, and pinned memory, lessons
included. Lessons in the injected lessons blocks, and in the auto-mode
`lessons_context`, carry no id (`memory_provider.render._lines` and the store
route's lesson lines in `vector_memory_runtime/lessons.py` print `- <text>`),
and stay so in this revision (section 13).

## 4. Verdicts and ranking

| Verdict | When the agent gives it | What ranking does |
|---|---|---|
| `helped` | It used the memory and the memory was right and useful | Lifts the row on near-ties; on V1 it slows the row's fade instead |
| `wrong` | It used the memory and found it false or out of date | Drops the row on near-ties; the reply notes it as wrong or out of date |
| `wrong` + `replaced_by` | As above, and it knows which memory holds the current value | As above, and the named row counts one `helped` |

**Verdicts belong to one version of the memory.** Each verdict row records the
memory's last-edit stamp (`rev`). When the memory is edited, its verdicts no
longer apply: they read as none, and the next verdict starts from zero. So a
fact rated `wrong` and then rewritten with the right value does not inherit
the `wrong`.

**Weights.** Each verdict decays with a half-life of `HALF_LIFE` = 60 days. Per
row, counting only verdicts on its current version:

- `h` = decayed helped verdicts (a `replaced_by` pointer counts as one).
- `w` = decayed wrong verdicts.
- `net = h - 2w`. A wrong verdict weighs twice a helped one: it is rarer, and
  it is a claim the agent tested.
- `f = net / (1 + |net|)`, between -1 and 1: 0 with no verdict, 0.5 after one
  helped, -0.67 after one wrong.

**Where it applies.** After the relevance floor admitted the row, never before:
the verdict never moves a row across the admission floor. It does change which
of several near-tie rows make the reply's row limit and size budget.

Each scoring site adds `f × MARGIN_site`, with `MARGIN_site` = 2% of that
site's score range:

| Store | Kind | Scoring site | Score range | `MARGIN_site` |
|---|---|---|---|---|
| V2 | episodes | `memory_v2.rank_score`, called by `search_episodic_v2` | about 0-1 | 0.02 |
| V2 | facts, preferences, lessons | `cosine + weighted_coverage` in `vector_memory_runtime/semantic.py`'s search | 0-2 | 0.04 |
| V1 | experiences | `episodic_search.recall_score`, see below | 0-1 | 0.02 |

**V1.** On V1 a `helped` works through one channel only, the fade, so a verdict
never adds twice. With `importance` and the tag `rate` as today:

- `b = 0.7 + 0.3 × importance`, `S₀ = 1 / rate` days (a rate of 0: never fades).
- `today = recall_score(cosine, importance, rate, days since written)`
  `= cosine × b × exp(-days since written / S₀)`, the production score.
- `n` = `helped_n` from the table (section 5): helped verdicts on the current
  version, counted before any fade; 0 with no table row.
  `S = min(S₀ × (1 + G)ⁿ, S_MAX)`, `G = 0.5`, `S_MAX = 4 × S₀`.
- `t₀` = the latest of written, `last_helped_at` from the table, and the last
  edit (`memory_record_meta.updated_at` at revision > 1).
- `strength = cosine × b × exp(-days since t₀ / S)`.
- `score = min(strength, today + MARGIN_site) - MARGIN_site × max(0, -f)`.

**V1 edit reset.** An edit restarts the fade from the edit day, whether or not
the memory has a verdict: with no verdict, `n = 0` and `t₀` = the edit day, so
an edited experience scores up to `MARGIN_site` above today's score. This is
revision 1's edit rule, kept as its own change (summary row 6). It applies to
edits made before ship too (section 14). A V1 experience with no verdict and no
edit since it was written has `n = 0` and `t₀` = written, so it scores exactly
as today.

A V1 score fades toward 0, so a fixed 0.02 weighs more on old rows; phase 3
measures that and tunes `MARGIN_site` for V1.

**Out-of-date note.** A row whose latest verdict on its current version is
`wrong` gets one line under it in every recall reply:
`marked wrong or out of date by an agent on <day>; current: [memory:<id>]`.
The `current:` part appears only when `replaced_by` names a memory that is
still in the store. A later `helped` on the same version, or any edit, removes
the note. This is what helps the two-values case: a small lift cannot pick a
value, but an agent reading both rows can. Two rows that each point at the
other (A wrong, current B; later B wrong, current A) each show the note; the
next verdict on either settles it.

**Cold start.** A row with no verdict scores as today (on V1, unless it was
edited: the edit reset above), so a new memory
competes on relevance alone. The lift only settles near-ties, so it never keeps
a new row down that is more relevant by more than `MARGIN_site`.

`MARGIN`, `HALF_LIFE`, `G` and `S_MAX` are module constants, tuned with the
measures in section 9, never config keys.

## 5. The table

`memory_verdicts(ident TEXT PRIMARY KEY, rev TEXT, helped REAL, wrong REAL,
at TEXT, helped_n INTEGER, last_helped_at TEXT, prev_helped_at TEXT,
last_verdict TEXT, last_day TEXT, replaced_by TEXT)`, in the store's own database (V1 and V2),
created on first write as `memory_usage` is (`memory_usage.record`).

| Column | Holds | Read by |
|---|---|---|
| `rev` | the memory's last-edit stamp when the row was written | every reader: a row whose `rev` is not current reads as no verdict |
| `helped`, `wrong`, `at` | the decayed sums as of `at` | `f` on V1 and V2 (section 4) |
| `helped_n` | helped verdicts on the current version, counted before any fade (a `replaced_by` pointer counts one) | V1 stability `n` (section 4); records API |
| `last_helped_at` | time of the latest helped verdict on the current version | V1 `t₀` (section 4); records API |
| `prev_helped_at` | the `last_helped_at` before the latest helped | the same-day `helped`→`wrong` change only |
| `last_verdict`, `last_day` | the latest verdict and its UTC day | the note (section 4), the daily cap (section 3); records API |
| `replaced_by` | the pointer named with the latest `wrong` | the note's `current:`; records API |

- A later `wrong` changes `last_verdict` but never `helped_n` or
  `last_helped_at`, so V1 keeps the helped count and day it needs.
- The one exception is a `wrong` that replaces the same day's `helped`
  (section 3): it takes that `helped` back. `helped_n` drops by one and
  `last_helped_at` returns to `prev_helped_at`, the column that each helped
  write fills with the `last_helped_at` it replaces. One level is enough,
  because a row takes at most one verdict a day.
- A write runs in one `BEGIN IMMEDIATE` transaction, so two processes cannot
  lose each other's update: read the row; if `rev` is not the memory's current
  last-edit stamp, start from zero; apply the daily cap; decay both sums to now
  in Python (`× 0.5^(days / HALF_LIFE)`, days clamped at 0 so a clock jump
  never grows them); add the verdict to its sum; for a `helped`, also add one
  to `helped_n` and move `last_helped_at` to `prev_helped_at` before setting it
  to now; write. A `replaced_by` writes one `helped` to the named row, the same
  way, in the same transaction.
- A read decays the sums the same way.
- The write happens in the tool's request, not buffered: verdicts are rare
  (section 6) and a lost verdict cannot be recomputed.
- A deleted memory's verdict row is left in place and ignored: recall never
  ranks a deleted row, and the note drops a `current:` that is gone. No delete
  path changes (as with `memory_usage` today).
- It is derived: dropping it returns every row to its no-verdict score (today's,
  or on V1 the edit reset's).
- `memory_usage` stays as it is: a retrieval reading for the records API. The
  two tables never mix, so no retrieval can turn into a verdict.

## 6. Cost

| What | Cost |
|---|---|
| The hint | about 30 tokens per recall reply that holds a Crew store row |
| A `memory_rate` call sent with another call in the same step | no extra model call; its own few tokens |
| A `memory_rate` call sent alone | one more model call (Kiro bills one credit entry per model call, `docs/system-specs/modules/acp-client.md`, per-call context readings) |
| How often | at most once per recalled row, and recall happens in 1.4% of worker turns |
| Recall | one indexed read of `memory_verdicts` for the rows it already ranks |
| Phase 1's split (section 9) | none stored: a session's half is a hash of its key |

## 7. Feedback loop

xg-gh-25's risk ([SwarmAI Discussion #79](https://github.com/xg-gh-25/SwarmAI/discussions/79)),
as #43099 framed it: a row shown because it is strong gets stronger because it
was shown. Revision 2 keeps #43099's guards and makes the first one stronger.

1. **No retrieval counts** (was: count only earned recalls). Only the tool
   writes `memory_verdicts`. Being shown, ranked or injected writes nothing.
2. **Relevance first.** The lift stays under `MARGIN_site`, so neither verdict
   lifts or sinks a row past a candidate more relevant by more than that.
3. **Caps.** One verdict per row per UTC day, whatever the number of sessions;
   `f` saturates; verdicts decay with `HALF_LIFE` and reset on an edit; V1
   stability stops at `S_MAX`.
4. **Dashboard and private sessions never count.** The Memory page, Test
   recall, the graph and the API do not call the tool, and an incognito or
   temporary session records nothing (`injection_receipts.records_session`).

What is left, for each verdict:

- **Helped.** A lifted row is shown a little more often, so it has more chances
  to be rated. The loop exists, but each turn of it needs an agent to use the
  row and say it helped, at most once a day, and it moves only near-ties.
- **Wrong.** The note can make agents skip a row, so it earns no `helped` to
  clear it, and decay does not clear it either: the note follows the latest
  verdict, not the sums. What clears it: an edit of the memory, a later
  `helped`, or a person. The note carries its day, so a reader can weigh an old
  one. Phase 1 measures how many notes are wrong (section 9, measure 2) before
  phase 2 shows any.

**Acceptance check (rank concentration)** stays as #43099 wrote it, with
verdicts in place of counted recalls: replay a simulated month of the recall
benchmark's situations with verdicts off, verdicts with no guard, and verdicts
with guards 1-3. The replay draws verdicts at the rates and the
helped/wrong mix phase 1 measured, never from the labels it is scored on.
**Pass:** with guards, gold recall stays within 2 points of "off", and the
top-10 share of verdicts stays below 2× its day-1 value.

## 8. Mistakes and abuse

| Case | What happens |
|---|---|
| An agent rates every row it was shown `helped` | Each row still gains at most one verdict a day. Phase 1 measures the share of calls that rate every row of a reply; the description says "only the rows you used". The lift bound keeps the harm to near-ties |
| An agent marks a correct memory `wrong` | The row drops on near-ties and gets a dated note. The memory is never edited or deleted by a verdict. A later `helped` or an edit clears the note |
| A memory used a lot, then out of date | Its many `helped` keep `net` up, but the note follows the latest verdict, so the first `wrong` shows the note at once |
| A wrong or made-up id | `no such memory`; nothing written |
| An agent rates `helped`, then finds the memory wrong the same day | The `wrong` replaces the `helped` (`changed to wrong`) |
| A memory deleted after the verdict | The verdict row is ignored (section 5) |
| `replaced_by` names a row that does not exist, or the same row | Refused with a reason; the `wrong` part is still recorded |
| A memory copied to another bot | Verdicts live in each store's own database and never cross. The copy starts with none |
| A worker of a bot | Rates in the store its session's `memory_recall` reads |

## 9. Measuring whether it helps

Baseline first, from the local `agent_recall` family (61 real calls, rows
hand-labelled "answers the query"), ranked by production `score` today:

| Split | Calls | Calls with any answer | Top-1 answers | MRR (all calls) |
|---|---|---|---|---|
| dev | 41 | 8 | 8 | 0.195 |
| test | 20 | 10 | 5 | 0.325 |

What these say: 43 of 61 calls found nothing that answers, and a ranking change
cannot help those. The ceiling for a perfect reorder is 0.195 on dev (already
reached) and 0.500 on test. So the ranking gain on this set is small, and it
is not the bar (below). The larger gain is that each verdict is a real
after-use label.

Three measures, in order:

1. **Do agents rate?** Share of recall replies with Crew rows that are followed
   by at least one `memory_rate` in the same turn, and the share of calls that
   rate every row (section 8). From phase 1's 7 days, read from the table and
   the session transcripts. The hint is left out for half of the sessions, by
   a hash of the session key, so its effect is measured, not assumed.
2. **Are the verdicts right?** Precision of `helped` and of `wrong`, each on
   its own sample: every `wrong` up to 50, and 50 `helped` drawn at random. Two
   models of different families label blind, from the turn's transcript,
   whether the agent used the memory and the memory was correct. Report each
   class's base rate beside its precision. Bar: at least 0.8 for each.
3. **Does ranking improve?** Use the verdicts from the first half of phase 1
   only. Score on recall calls from the second half that were not rated,
   labelled blind the way `agent_recall` was, and on the 40 "which is newest"
   questions of the 105-question set. The bar is set before the run: MRR +0.05
   on the held-out calls, and at least 4 more good answers on the 40, with no
   more than 2 fewer on the other 65.

## 10. What a person sees

Nothing new on the Memory page. The records API carries `helped`, `wrong`,
`helped_n`, `last_helped_at`, `last_verdict`, `last_day` and `replaced_by` beside the existing `last_used` and `uses`
(`member_memory_records._last_used`), for a later page change if a person
would use it by hand.

## 11. Phases

Each phase is one PR against main and can merge by itself once the phase
before it is on main. No stacked PRs.

| Phase | Change | Exit criteria |
|---|---|---|
| P1 | `memory_rate` tool, the `memory_verdicts` table with the daily cap and the version reset, the hint (with the half split), the records API fields. No ranking change | Tests: a rating writes one row; a second the same day writes nothing, from another session too; `helped` then `wrong` the same day changes to `wrong`, drops `helped_n` by one and restores `last_helped_at` from `prev_helped_at`; a later-day `wrong` leaves `helped_n` and `last_helped_at` as they were; a `replaced_by` adds one to the named row's `helped_n`; an edit resets the row; a made-up id writes nothing; one refusal test each for `capabilities.memory_writes` off, memory writes off in config, an incognito session and a temporary session, each giving the other write tools' refusal, writing nothing and leaving recall scores unchanged; two processes rating at once keep both; recall scores are unchanged with any table content. Measures 1 and 2 of section 9 collected for 7 days |
| P2 | V2: the lift at both scoring sites, and the note | With an empty table every recall-ranking test passes unchanged. The lift stays under `MARGIN_site` for any table content. Measure 3 and the rank-concentration check pass |
| P3 | V1: the edit reset, the stability read from `helped_n` and `last_helped_at`, the `wrong` drop and the note, as section 4 states them | With an empty table, every V1 recall-ranking test on rows never edited passes unchanged. New tests: an edited row with no verdict starts its fade at the edit and scores at most `MARGIN_site` above today; `n` and `t₀` come from `helped_n` and `last_helped_at` and survive a later `wrong`. The lift and drop stay under `MARGIN_site`. Measure 3 and the rank-concentration check pass on V1 |

## 12. Not a goal

- Defining in code when two memories state "the same fact".
- A "not helpful" verdict.
- A verdict editing, retiring or deleting a memory. Dreaming may read verdicts
  later; that is its own change.
- Rating lessons from the injected blocks (section 13).
- Settings for any constant.

## 13. Decided

The maintainer settled these on 2026-12-09:

1. **A `replaced_by` pointer counts as one full `helped`** for the named row:
   the agent tested the old value against the new one.
2. **The next-turn line is decided on phase 1's numbers.** It is added when
   fewer than one in five recall replies with Crew rows is followed by a
   verdict.
3. **Injected lessons get no id now.** An id on every lesson line costs about
   20 characters per line on every turn, and lessons already have re-teach and
   pinning signals.

## 14. Open questions

1. Should the V1 edit reset count edits made before ship (revision 1's
   question)? Recommend yes, as revision 1 wrote it: at ship, every V1
   experience edited before ship gets its fresh start, by at most
   `MARGIN_site`. With no, only edits after ship restart the fade, and every V1
   score is exactly today's at ship.

## 15. Results

Phase 1 (#54852), measured before it merged.

**Live run (2026-12-17, a real gateway with the phase 1 build).** An agent called `memory_rate` on a recalled memory and got `rated`; a second call on the same memory the same day got `already rated today`.

**Cost of one rating, beside the lessons route** (in-process test client against the real handlers, one V2 store, 5 rounds per width, 2026-12-17):

| Route | 1 caller p50/p95 | 5 at once p50/p95 | 20 at once p50/p95 | Timeouts |
|---|---|---|---|---|
| `POST /api/memory/rate` | 2.5 / 3.0 ms | 8.2 / 11.6 ms | 28.3 / 112.9 ms | 0 |
| `POST /api/lessons` | 7.3 / 7.5 ms | 23.9 / 121.0 ms | 122.7 / 161.2 ms | 0 |

At 20 callers the rating route's p95 is 0.70x the lessons route's. The store write alone is 0.1 ms, 3.7 ms p95 at 20.

Measures 1 and 2 of section 9 start when phase 1 is on a gateway with real use.
