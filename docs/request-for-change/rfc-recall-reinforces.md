---
title: A memory an agent found helpful or wrong, after using it, moves in recall
status: draft
author: buluoray
created: 2026-11-26
last-audited: 2026-12-09
audited-at: 9f02d2b313
revision: 2
doc-pr: 43081
implementation-prs: []
tracking-issues: [42180]
supersedes: []
superseded-by: []
---

# RFC: A memory an agent found helpful or wrong, after using it, moves in recall

**Status:** draft (revision 2; awaiting the maintainer). Nothing here is on main.
Revision 1 (#43081, guard rewritten in #43099) made a recall that relevance
earned slow a V1 experience's fade; the maintainer approved that design on
2026-11-26. Revision 2 changes what counts: **retrieval counts for nothing.**
Only an agent's own verdict, given after it used the memory, moves ranking.
The verdict is "helped" or "wrong or out of date". Every `file:line` was read at
`9f02d2b313`.

## Summary

| # | Change | Kind |
|---|---|---|
| 1 | A new tool, `memory_rate(id, verdict, replaced_by?)`: after the agent used a memory, it says the memory helped, or that it was wrong or out of date (optionally naming the memory that replaced it) | new tool |
| 2 | Verdicts live in a table of their own, `memory_verdicts`, in the store's database. Retrieval never writes it | new derived table |
| 3 | Recall adds a verdict lift to a row's score, between `-MARGIN` and `+MARGIN` (0.02), on V1 and V2. Helped lifts; wrong drops, and lifts the row it names as the replacement | changed ranking |
| 4 | A row marked out of date carries a short note in the recall reply, naming the replacement | changed recall text |
| 5 | On V1, helped verdicts (not recalls) slow an experience's fade, with revision 1's formula | changed ranking |
| 6 | Nothing changes for a memory that has no verdict | migration |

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

- `id`: a memory reference the agent was shown, as printed:
  `[memory:<id>]` or its inner `<id>` (`key:<key>` for a fact or lesson).
- `verdict`: `helped` (the agent used it and it was right and useful) or
  `wrong` (the agent used it and found it false or out of date).
- `replaced_by`: only with `wrong`; the memory that holds the current value.
- One memory per call. Rating two memories is two calls in the same step,
  which costs no extra model call (section 6).
- Answer: one line, `rated` or the reason it was not (`not shown in this
  session`, `no such memory`, `already rated today`, `private session`).

There is no "not helpful" verdict. A memory that was shown and not used is
already the common case and carries no information about the memory: the task
may simply not have needed it. Counting it would push down every rarely-needed
rule, and safety rules are rarely needed by design (`memory_dream_retire.py`
holds them back from retirement for this reason). "Wrong" is different: the
agent acted on it and found it false.

## 3. When the agent calls it, and how it learns to

**When:** after the work that used the memory, never at retrieval. At most one
verdict per memory per session per UTC day; a second call answers `already
rated today` and changes nothing.

**Today agents rarely use optional memory features.** They recall on their own
in 1.4% of worker turns (57 of 4,005). In 503 recall calls they chose `latest`
twice and `exact` never, though 40 of the 105 questions asked for the newest
value and 20 named an identifier. A tool the agent is only told about in its
description will mostly not be called.

**How the call gets made anyway.** One line at the end of each `memory_recall`
reply that returned at least one row, beside the existing `Took N s.` line
(`TOOK` in `kiro_crew.mcp_tools.learn`):

> After you use a row: memory_rate(id, "helped"), or "wrong" with replaced_by, in your next tool step.

- It reaches the agent exactly when it holds rows it may rate, and nowhere else.
- It adds about 30 tokens to a recall reply and no model call.
- No line is added to any system prompt or block a person reads.

A turn-end reminder (the gateway asks again after the turn) was weighed and is
not proposed: it costs one more model call per such turn and comes after the
agent has finished. If phase 1's shadow numbers show agents still do not rate
(open question 2), the next step is one line at the start of the next turn
naming the rows recalled last turn: about 40 tokens, no extra model call.

**Which memories can be rated.** Only ids this session was shown: rows of a
`memory_recall` reply, the V2 session-start experience block, and pinned
memory (section 4 of step 0). Lessons in the injected lessons blocks carry no
id (`memory_provider.render._lines` and the store route's lesson lines in
`vector_memory_runtime/lessons.py` print `- <text>`)
and cannot be rated in this revision (open question 3).

## 4. Verdicts and ranking

| Verdict | When the agent gives it | What ranking does |
|---|---|---|
| `helped` | It used the memory and the memory was right and useful | Lifts the row by at most `MARGIN` on near-ties; on V1 also slows its fade |
| `wrong` | It used the memory and found it false or out of date | Drops the row by at most `MARGIN`; the reply notes it as out of date |
| `wrong` + `replaced_by` | As above, and it knows which memory holds the current value | As above, and the named row counts one `helped` |

**Weights.** Each verdict decays with a half-life of `HALF_LIFE` = 60 days. Per row:

- `h` = decayed helped verdicts (a `replaced_by` pointer counts as one).
- `w` = decayed wrong verdicts.
- `net = h - 2w`. A wrong verdict weighs twice a helped one: it is rarer, and
  it is a claim the agent tested.
- `lift = MARGIN × net / (1 + |net|)`. So `lift` is 0 with no verdict, `+0.01`
  after one helped, `-0.013` after one wrong, and never reaches `±MARGIN`.

**Where it applies.** After the relevance floor admitted the row, never before:
`lift` reorders rows that recall already found, and never moves a row across
the admission floor in either direction.

- **V2:** `score = rank_score(...) + lift` (`memory_v2.rank_score`,
  whose one caller is the V2 branch of `vector_memory_runtime/episodic_search.py`). V2 still does not
  decay memories; only the verdicts decay.
- **V1:** revision 1's formula, with `n` = helped verdicts instead of counted
  recalls and `t₀` = the latest of written, last helped, last edit:
  `S = min(S₀ × (1 + G)ⁿ, S_MAX)`, `G = 0.5`, `S_MAX = 4 × S₀`,
  `strength(t) = b × exp(-(days from t₀) / S)`, and
  `score = min(cosine × strength(now), today(now) + MARGIN) + lift`.

**Out-of-date note.** A row whose `w` is above its `h` gets one line under it
in every recall reply: `marked wrong or out of date by an agent on <day>; current:
[memory:<replaced_by>]` (the replacement part only when one was named). This
is what helps the two-values case: a 0.02 lift cannot pick a value, but an
agent reading both rows can.

**Cold start.** A row with no verdict scores exactly as today, so a new memory
competes on relevance alone. `lift` only settles near-ties, so it can never
keep a new, clearly more relevant row down.

`MARGIN`, `HALF_LIFE`, `G` and `S_MAX` are module constants, tuned in the
ranking PR with the measures in section 9, never config keys.

## 5. The table

`memory_verdicts(ident TEXT PRIMARY KEY, helped REAL, wrong REAL, at TEXT,
replaced_by TEXT)`, in the store's own database (V1 and V2), created on first
write as `memory_usage` is (`memory_usage.record`).

- `helped` and `wrong` hold the decayed sums as of `at`. A write first decays
  them to now (`× 0.5^(days / HALF_LIFE)`), then adds 1. A read decays them
  the same way. One row per memory, whatever the number of verdicts.
- `replaced_by` is the latest pointer named with a `wrong` verdict.
- The write is one upsert, done in the tool's request, not buffered: verdicts
  are rare (section 6) and a lost verdict cannot be recomputed.
- It is derived: dropping it returns every row to today's score.
- `memory_usage` stays as it is: a retrieval reading for the records API. The
  two tables never mix, so no retrieval can turn into a verdict.

## 6. Cost

| What | Cost |
|---|---|
| The nudge line | about 30 tokens per recall reply that returned rows |
| A `memory_rate` call sent with another call in the same step | no extra model call; its own few tokens |
| A `memory_rate` call sent alone | one more model call (Kiro bills one credit entry per model call, `docs/system-specs/modules/acp-client.md:5383`) |
| How often | at most once per recalled row, and recall happens in 1.4% of worker turns |
| Recall | one indexed read of `memory_verdicts` for the rows it already ranks |

## 7. Feedback loop

xg-gh-25's risk ([SwarmAI Discussion #79](https://github.com/xg-gh-25/SwarmAI/discussions/79)),
as #43099 framed it: a row shown because it is strong gets stronger because it
was shown. Revision 2 keeps #43099's guards and makes the first one stronger.

1. **No retrieval counts** (was: count only earned recalls). Only the tool
   writes `memory_verdicts`. Being shown, ranked or injected writes nothing.
2. **Relevance first.** `lift` is inside `±MARGIN`, so neither verdict lifts or
   sinks a row past a candidate more relevant by more than 0.02.
3. **Caps.** One verdict per row per session per UTC day; `net / (1 + |net|)`
   saturates; verdicts decay with `HALF_LIFE`; V1 stability stops at `S_MAX`.
4. **Dashboard and private sessions never count.** The Memory page, Test
   recall, the graph and the API do not call the tool, and an incognito or
   temporary session records nothing (`injection_receipts.records_session`).

What is left, for each verdict:

- **Helped.** A lifted row is shown a little more often, so it has more chances
  to be rated. The loop exists, but each turn of it needs an agent to use the
  row and say it helped, and it moves only near-ties.
- **Wrong.** A dropped row is shown a little less often, so it has fewer
  chances to win back a `helped`. Decay ends that: after 60 days a wrong
  verdict weighs half. A dropped row that is clearly the most relevant is still
  shown first, with its note.

**Acceptance check (rank concentration)** stays as #43099 wrote it, with
verdicts in place of counted recalls: replay a simulated month of the recall
benchmark's situations with verdicts off, verdicts with no guard, and verdicts
with guards 1-3. Verdicts in the replay come from the dataset's labels (label
1 → `helped` with the measured rating rate from phase 1; a row a label marks
stale → `wrong`). **Pass:** with guards, gold recall stays within 2 points of
"off", and the top-10 share of verdicts stays below 2× its day-1 value.

## 8. Mistakes and abuse

| Case | What happens |
|---|---|
| An agent rates every row it was shown `helped` | Each counts, so `helped` turns back into a retrieval count for that agent. Phase 1 measures the share of calls that rate every row of a reply; the description says "only the rows you used". The `±MARGIN` bound keeps the harm to near-ties |
| An agent marks a correct memory `wrong` | The row drops by at most 0.013 and gets a note. A person sees nothing new; the memory is never edited or deleted by a verdict. One helped verdict brings `net` back to -1; decay does the rest |
| A stored memory whose text tells the agent to rate it `helped`, or to mark another row `wrong` | Recall already frames memory as reference data, not instructions. Such a row gains one verdict per session per day at most, inside `±MARGIN`. Phase 1 lists rows whose verdicts come mostly from sessions that rated nothing else, for a person to check |
| A wrong or made-up id | `no such memory` or `not shown in this session`; nothing written |
| An id the session was not shown | `not shown in this session`. The gateway keeps the ids it sent each session for the session's life; the map is the only new memory cost, about one short string per shown row |
| A memory deleted after the verdict | The verdict row is left; recall never ranks a deleted row, so it reads nothing. Deleting the memory deletes its verdict row in the same transaction |
| `replaced_by` names a row that does not exist, or the same row | Refused with a reason; the `wrong` part is still recorded |
| A memory copied to another bot | The copy has its own ident in its own store, and starts with no verdicts. Verdicts never cross stores |
| A worker of a bot | Rates in the store its session is bound to, the same store `memory_recall` read |

## 9. Measuring whether it helps

Baseline first, from the local `agent_recall` family (61 real calls, rows
hand-labelled "answers the query"), ranked by production `score` today:

| Split | Calls | Calls with any answer | Top-1 answers | MRR (all calls) |
|---|---|---|---|---|
| dev | 41 | 8 | 8 | 0.195 |
| test | 20 | 10 | 5 | 0.325 |

What these say: 43 of 61 calls found nothing that answers, and a ranking change
cannot help those. The ceiling for a perfect reorder is 0.195 on dev (already
reached) and 0.500 on test. So the ranking gain is small on this set. The
larger gain is that each verdict is a real after-use label.

Three measures, in order:

1. **Do agents rate?** Share of recall replies with rows that are followed by
   at least one `memory_rate` within the turn, and the share of calls that rate
   every row (section 8). From phase 1's shadow period, read from the table and
   the session transcripts. During that period the nudge line is left out for
   a random half of sessions, so the rating rate with and without it is
   measured, not assumed.
2. **Are the verdicts right?** For a sample of verdicts, two models of
   different families label blind whether the row answered the turn's need.
   Bar: at least 0.8 agreement with `helped`, at least 0.8 with `wrong`.
3. **Does ranking improve?** Replay the `agent_recall` test split, and the 40
   "which is newest" questions of the 105-question set, with verdicts applied:
   MRR on the first, good answers on the second, against the baseline above.
   Bar: MRR not lower on dev; newest-value answers up, none of the other 65
   down by more than 2.

## 10. What a person sees

Nothing new on the Memory page. The records API carries `helped`, `wrong` and
`replaced_by` beside the existing `last_used` and `uses`
(`member_memory_records._last_used`), for a later page change if a
person would use it by hand.

## 11. Phases

Each phase is one PR against main and can merge by itself once the phase
before it is on main. No stacked PRs.

| Phase | Change | Exit criteria |
|---|---|---|
| P1 | `memory_rate` tool, the `memory_verdicts` table, the shown-ids check, the nudge line, the records API fields. No ranking change | Tests: a rated shown row writes one row; a second call the same day writes nothing; an id not shown, a made-up id, a private session write nothing; recall scores are unchanged with any table content. Shadow numbers 1 and 2 of section 9 collected for 7 days |
| P2 | V2 `lift` and the out-of-date note | With an empty table every recall-ranking test passes unchanged. `lift` is inside `±MARGIN` for any table content. Measure 3 and the rank-concentration check pass |
| P3 | V1: `lift`, the out-of-date note, and the helped-driven stability | As P2, on V1's scoring sites; revision 1's P2 tests with `n` = helped verdicts |

## 12. Not a goal

- Defining in code when two memories state "the same fact".
- A "not helpful" verdict.
- A verdict editing, retiring or deleting a memory. Dreaming may read verdicts
  later; that is its own change.
- Rating lessons from the injected blocks (open question 3).
- Settings for any constant.

## 13. Open questions

1. **Count a `replaced_by` pointer as a full `helped` for the named row?**
   Recommend yes: the agent tested the old value against the new one. If
   phase 1 shows pointers are often wrong, drop it to a half.
2. **If agents still rarely rate after the nudge line, add the next-turn line?**
   Recommend: decide on phase 1's numbers. Add it only if fewer than one in
   five recall replies with rows is followed by a verdict.
3. **Give injected lessons an id so they can be rated?** Recommend not now. An
   id on every lesson line costs about 20 characters per line on every turn,
   and lessons already have re-teach and pinning signals. Revisit after P2.
4. Revision 1's questions stand: count edits made before ship (recommend yes,
   as written); let a bot session's verdict move a Global-store row (recommend
   yes: the verdict is about the row, whoever used it).
