---
title: Session search by meaning, routed so an exact identifier still wins
summary: "Accepted on [#24476](https://github.com/kirodotdev/KiroCrew/issues/24476). Phase 1 is on main as [#31794](https://github.com/kirodotdev/KiroCrew/pull/31794); verified at `99953f89aa`: `kirocrew bench session-recall` (`eval/bench/session_recall.py`) scores `search_sessions` on the synthetic `session_golden_v1.json` per query class. Phase 2 is on main as [#36002](https://github.com/kirodotdev/KiroCrew/pull/36002), behind `session.semantic_search` (default off): `history_chunks.py`, `history_vectors.py` and `history_vectors_index.py` build the chunk store in the index worker, and `history_vectors_fill.py` fills its vectors in the gateway. Phase 3 is on main, verified at `d88467ef9d`: the backend half, [#44678](https://github.com/kirodotdev/KiroCrew/pull/44678), adds the vector leg (`history_vectors_search.py`), which `search_sessions` asks after the keyword ranking and routes into its rows, each carrying `match`, and `kirocrew bench session-recall --meaning`; the dashboard half, [#48702](https://github.com/kirodotdev/KiroCrew/pull/48702), marks a meaning row with a \"Related\" chip (`RelatedLabel` in `chat-sidebar/searchHits.tsx`, `Result.badge` in the command palette and command bar) and shows \"Meaning search is still indexing some sessions.\" from `semantic: {complete: false}`. Phase 4, the default change, is not built. The document proposes a vector leg over transcript chunks and a per-query route (fuse with the keyword top hit held first when the query is at least 12 characters and occurs whole in it, else the vector ranking; open questions 2 and 5 decided on a fresh blind query set), off by default behind `session.semantic_search`. Tracking issue [#24476](https://github.com/kirodotdev/KiroCrew/issues/24476)."
status: partial
author: dma9527
created: 2026-10-26
last-audited: 2026-12-10
audited-at: d88467ef9d
doc-pr: 24478
implementation-prs: [31794, 36002, 44678, 48702]
tracking-issues: [24476]
supersedes: []
superseded-by: []
---

# RFC: Session search by meaning

- Status: partial. Accepted by a maintainer on
  [#24476](https://github.com/kirodotdev/KiroCrew/issues/24476). Phase 1, the
  session-recall bench, is on main as [#31794](https://github.com/kirodotdev/KiroCrew/pull/31794).
  Phase 2, the chunk store and its gateway vector fill behind `session.semantic_search`
  (off by default), is on main as [#36002](https://github.com/kirodotdev/KiroCrew/pull/36002);
  Phase 3 is on main in two halves. The backend half,
  [#44678](https://github.com/kirodotdev/KiroCrew/pull/44678): with the flag on,
  `search_sessions` embeds the query, scores the chunk vectors and routes the two
  rankings, each row carries `match` (`text` or `meaning`), and
  `kirocrew bench session-recall --meaning` scores the vector leg. The dashboard
  half, [#48702](https://github.com/kirodotdev/KiroCrew/pull/48702): a meaning row
  carries a "Related" chip and its passage without a highlight on every search
  surface, and the search lane and Older Sessions say "Meaning search is still
  indexing some sessions." while the index is incomplete (8.2, 8.3). Phase 4 is not
  built (section 10).
- Tracking issue: [#24476](https://github.com/kirodotdev/KiroCrew/issues/24476).
- Depends on [#23603](https://github.com/kirodotdev/KiroCrew/pull/23603) (configurable
  scan window and the `SearchRows` result type, for [#22233](https://github.com/kirodotdev/KiroCrew/issues/22233)).
- The design read the code at `f172b404`; symbols are cited by name as of that commit.
  `audited-at` above is the commit the status was last checked against.
- Numbers come from one operator's host: 614 to 638 session files, 363 distinct
  conversations after twinned copies are folded, mixed English and Chinese. They were
  taken between 2026-10-13 and 2026-10-26 with the shipped `qwen3-embedding-0.6b`
  model through the shipped `llama_cpp` provider.

## 1. Summary

Session search finds a conversation only when the query repeats characters the
conversation contains. This document proposes a second retrieval leg over embedded
transcript chunks, and a routing rule that decides per query which leg answers:

- When the query is at least 12 characters long and occurs whole in the keyword
  leg's top conversation, the query is an identifier. The result is reciprocal rank
  fusion of both legs with that conversation held first.
- Otherwise the result is the vector ranking.
- With the leg off, unavailable or empty, the result is today's keyword ranking, row
  for row.

On two known-answer query sets this takes first-row recall from 0.139 to 0.806 and
from 0.154 to 0.718, with literal queries no worse than today. Every search surface
gets the change through the one shared ranking, and each surface marks a row found by
meaning so a reader knows why a row whose text lacks the query surfaced.

## 2. Motivation

`_search_sessions` in `history_search.py` is the one ranking every transcript search
shares: the sidebar's Older Sessions search and the command palette (both through
`GET /api/sessions/search`), federated search (`api_instances_search_sessions`),
`search_chat_history`, and the channel session picker in `messaging/session_resume.py`.
It gates on AND over needles from `parse_search_query` and scores occurrence counts
from `count_needle`. A query that shares no term with the conversation it describes
returns nothing, or returns conversations that happen to contain every word.

Measured with the shipped `search_sessions` on 2026-10-26 (section 6 gives the sets):

| Query kind | Queries | Target first | Target in top 10 | Empty result |
|---|---|---|---|---|
| Paraphrase, English and Chinese | 57 | 0 | 5 | 9 |
| Literal identifier | 12 | 9 | 11 | 0 |
| Identifier plus description | 6 | 2 | 2 | 2 |

The figures are at a scan window of 2000, so they measure ranking, not the window
defect #22233 tracks. A person who remembers what a conversation was about, and not
which identifier it used, cannot find it, and an agent calling `search_chat_history`
reads the empty result as "never discussed".

## 3. Current behavior on main

### 3.1 Ranking

`_search_sessions` parses the query, shortlists candidates through the FTS5 index
(`SessionSearchIndex`, a candidate filter and text source, never a ranker), then
scores per needle per field with a title boost (`_TITLE_BOOST`), a phrase bonus
(`_PHRASE_BOOST`) and a recency multiplier bounded by `_RECENCY_MAX_BOOST` and
`_RECENCY_HALF_WEIGHT_DAYS`. Ties break by recency rank.

### 3.2 Snippets

`_extract_history_snippet` in `mcp_core_parts/history.py` returns a window of
`_SNIPPET_RADIUS` characters around the first hit of the best tier from
`snippet_needle_tiers`, which falls back to single words and lone characters, and
marks the hit with `<<<...>>>`. For a paraphrase that anchor is incidental: over the
57 paraphrase queries of section 6.1, run on their own target conversations, 56 got a
snippet and its anchor was most often `the` (7), `a` (6), `in` (3), `，` (3) or
`的` (2). The dashboard rows carry `snippet` only
when one was found. The palette (`sessionsProvider.ts`) shows the snippet as the
subtitle with `substringIndices` highlights, and falls back to the agent name.

### 3.3 Embedding stack

The local embedding model is already loaded for memory. `_try_embed` takes a
priority, and `embeddings_settings.py` defines `PRIORITY_INTERACTIVE` (a human is
blocked: "prompt build, search box"), `PRIORITY_NORMAL` and `PRIORITY_BULK`.
`HybridRetriever` in `knowledge/retrieval.py` fuses legs with `_rrf_fuse`, pins its
vector leg to an `embedder_signature` (an unpinned leg "scores every space against
every query and nothing goes red"), and breaks ties by `updated_at`. Every caller
embeds query text and stored text identically, with no instruction.

## 4. Goals and non-goals

Goals:

1. A conversation is found by describing it, in English or Chinese.
2. A query that repeats an exact identifier of at least 12 characters puts the
   conversation naming it first, as today. A shorter one takes the vector ranking
   (7.3); on set D that changed 1 of 36 identifier queries, a 10-character one that
   keyword search put 4th: routed, it fell from 38th to outside the vector leg's 50.
3. With the leg off or the model absent, every surface returns today's rows in
   today's order.
4. A row found by meaning says so on every surface.

Non-goals:

- Changing `_search_sessions` scoring for a fixed candidate set. A test pins it.
- Indexing the `meta` blob of transcript records (tool input and output), which
  dominates bytes on disk.
- A remote embedding service, or any change to memory recall ranking or its floors.
- A search mode switch in the UI (section 8.1 says why).

## 5. Who searches, and how

The design is checked against the two callers that actually search:

- **A person in the dashboard** types into Older Sessions or the palette. The query
  is debounced 250 ms (`useDebouncedSessionSearch`) and usually describes a subject.
  They open one row and judge it by title and subtitle.
- **An agent** calls `search_chat_history` to recover the exact words of a past
  thread, after memory recall did not answer. Its tool text tells it to "try a query,
  read the snippets, then re-search with different keywords". It reads the snippet
  to decide whether to call `get_chat_session`.

Both read the snippet as the reason a row surfaced, and both read an empty result as
an answer. Section 8 follows from those two facts.

## 6. Measurements

### 6.1 Query sets

Two known-answer sets over 363 conversations. Targets were drawn at random from
conversations with at least 4 chunks.

- Set A, 36 queries: 30 paraphrases (24 English, 6 Chinese) and 6 literal
  identifiers. Written by the author, and the set the routing rule was chosen on.
- Set B, 39 queries: 27 paraphrases (20 English, 7 Chinese), 6 literal, 6 identifier
  plus description. Written by an independent author who saw only the target
  passages, from targets drawn with a different seed excluding set A's. The routing
  rule was fixed before set B was scored.
- Set C, 80 queries: one 1-word and one 2-word query for each of set B's 40 target
  passages, written by an independent author who saw only the passages. Built to
  test the routing rule on short queries (section 6.6).

The sets are built from private transcripts and cannot ship. Section 10 ships the
harness and a synthetic fixture instead.

### 6.2 Recall

Vector leg: the first 8 chunks per conversation, 2279 chunks.

| Method | A R@1 | A MRR | B R@1 | B R@5 | B MRR |
|---|---|---|---|---|---|
| Keyword (today) | 0.139 | 0.161 | 0.154 | 0.282 | 0.204 |
| Vector, bare query | 0.556 | 0.628 | 0.667 | | 0.734 |
| Vector, instructed query | 0.722 | 0.765 | 0.692 | 0.872 | 0.772 |
| RRF of both, keyword top hit held first | 0.333 | 0.489 | 0.231 | 0.718 | 0.448 |
| Routed (section 7.3) | 0.806 | 0.853 | 0.718 | 0.949 | 0.804 |

On set B the router equals the vector leg on all 27 paraphrases and lifts the 6
literal queries from 0.500 to 0.667 at R@1 and from 0.500 to 1.000 at R@5.

### 6.3 Precision

Top-5 pools from three methods over set A's paraphrases were judged blind by two
judges who never saw which method produced a row. The known target was judged
relevant in 27 of 27 pools holding it. P@1: keyword 0/22 (8 queries returned
nothing), vector instructed 27/30, fused with protection 8/30.

### 6.4 Why fusing every query loses

For a natural language query the keyword leg admits many wrong conversations, up to
33 on set A with the target absent from all, and RRF gives them equal standing.
Holding the keyword top hit first then puts a wrong conversation in row one.

### 6.5 Cost

| Quantity | Value |
|---|---|
| Distinct chunks, 300 tokens, whole corpus | 51,005 (87,041 occurrences; 41% repeats from twinned files) |
| Tokens per 1200 characters | 297 Latin, 563 CJK (median) |
| Resident matrix, float32 by 1024 | 209 MB at 51,005 chunks |
| Exact scan, one dot product | 2 ms at 28,753 vectors |
| Query embedding, short query | 200 ms median, 337 ms max of 5 |
| Wait behind one in-flight bulk batch | about 1.3 s |
| First full index at duty 0.2 | 75 to 161 hours wall clock |

### 6.6 Short queries

The whole-query rule in 7.3 fires on most short queries, because a common word
appears somewhere in the keyword top conversation. On set C it fired on 39 of 40
1-word queries and 10 of 40 2-word queries; the keyword leg returned a median of 32
conversations, and its top conversation was the target in 8 of the 49 that fired.

| Set C | Fired | Vector R@1 | Routed R@1 | Vector R@5 | Routed R@5 |
|---|---|---|---|---|---|
| 1 word | 39 of 40 | 0.200 | 0.175 | 0.725 | 0.650 |
| 2 words | 10 of 40 | 0.425 | 0.375 | 0.775 | 0.750 |

Routing still beats keyword search on short queries (R@1 0.275 against 0.138
overall), but it falls below the vector leg alone, so 7.3 adds a length condition
(open question 5).

## 7. Design

### 7.1 Chunk store

`sessions/.index/session_vectors.db`, beside the FTS index and on its lifecycle:

| Table | Key | Columns |
|---|---|---|
| `chunk` | chunk id | text hash (unique), token count, vector (nullable), embedder signature, vector written at |
| `pending_text` | chunk id | the chunk's text, until its vector is written |
| `chunk_ref` | session key, ordinal | message index, char start, char end, chunk id |
| `session_state` | session key | file identity, chunker signature |

- A chunk never spans two messages, so every hit addresses one message.
- Chunks are cut at 300 tokens of the model's tokenizer, which caps every chunk at
  one model cost whatever the script.
- Identical text is stored once and referenced from every session holding it.
  Twinned files can diverge (measured: 35 of 227 pairs hold text only in the copy),
  so dedup is per chunk, and result rows collapse per conversation.
- Chunks are cut in the session index worker, which owns transcript parsing; the
  gateway, which owns the one loaded model, fills vectors at `PRIORITY_BULK`.
  Rows are written with a null vector and their text in `pending_text`, and the fill
  writes the vector and deletes the text in one transaction, so the pending count is
  real and the build resumes after a restart.
- A session is indexed once quiet for `_INDEX_QUIET_WINDOW_SECS`, the FTS rule.
- Incognito and temporary sessions are never indexed.

### 7.2 Vector leg

- One resident float32 matrix of the live signature's vectors, scored by one dot
  product. No ANN index at this size; the store stays the source of truth if one is
  added later.
- Rows whose signature differs from the live embedder are excluded, never scored.
- The query is embedded at `PRIORITY_INTERACTIVE` with an instruction prefix, through
  an explicit query role on the embed call. Stored text stays bare.
- Ties break by session modification time, newer first, as `HybridRetriever` does.
  The keyword leg's recency multiplier is not reused: on bounded cosines it turns the
  ranking into a freshness sort (a fresh unrelated session at p90 cosine 0.412 scores
  1.030, above a 30-day-old target at 0.510 scoring 0.893).

The instruction stays on this leg. It lowers every query-to-answer cosine, and memory
recall admits by fixed floors (`SHORT_COSINE_FLOOR` 0.62 in `memory_v2`). On the
shipped lesson bench the median gold cosine fell from 0.639 to 0.556 with it and the
share of gold pairs at or above 0.62 from 0.53 to 0.33.

### 7.3 Routing

Run the keyword leg first. If the query is at least `SEMANTIC_LITERAL_MIN_CHARS` (12)
characters long and its case-folded whole occurs in the keyword top conversation's
folded content, return `_rrf_fuse` of both legs with that conversation held first.
Otherwise return the vector rows first and the keyword rows the vector leg did not
return after them, with the keyword top conversation moved up to row two when it
would fall lower (`_KEYWORD_TOP_ROW`): a short identifier's only text match then
stays in a caller's first rows, while row one stays the vector ranking's. If the
vector leg is off, absent or empty, return the keyword ranking unchanged. While
coverage is below `SEMANTIC_MIN_COVERAGE`, section 8.3 orders a non-literal query's
rows instead. An incognito or temporary keyword row, which the keyword path also
returns, never decides the keyword top or the literal check; it follows the routed
rows in keyword order, in the slots it takes there.

The length condition is the rarity condition of open question 5: without it the rule
treats almost every 1-word query as literal (6.6). The trigger stays the whole query,
not an identifier token inside it (open question 2). Both were decided on set D
(section 14).

Pinned by tests:

1. Leg disabled or empty: rows identical to today's, same order.
2. Literal query: a query of at least `SEMANTIC_LITERAL_MIN_CHARS` characters that
   occurs whole in the keyword top conversation keeps that conversation as row one
   against a higher-scoring vector row.
3. Non-literal query: the vector ranking leads, and the keyword top conversation
   sits no lower than row two.
4. Partial index: below `SEMANTIC_MIN_COVERAGE`, a non-literal query returns every
   keyword row ahead of every meaning row.
5. Short query: a query under `SEMANTIC_LITERAL_MIN_CHARS` characters that occurs in
   the keyword top conversation is routed as non-literal: row one is the vector
   ranking's and that conversation is row two.
6. Private rows: an incognito or temporary keyword top moves no visible row.

### 7.4 Result rows

Each row gains `match`, one of `"text"` or `"meaning"`. A `"meaning"` row carries as
`snippet` the matched chunk, cut to `_SNIPPET_RADIUS` around its centre, redacted
like any snippet and without `<<<...>>>` markers. The keyword snippet extractor is
not called for it, since it would centre the row on a stopword (section 3.2). On the
literal route a row in both legs is `"text"`.

The vector leg contributes at most 10 conversations per query. The result rows pass
the same gates as keyword rows: app ownership (`_AppOwnedKeys`), redaction, and the
`keys` restriction, applied before rows collapse.

## 8. User experience

### 8.1 No mode switch

The router decides per query, so a person never chooses between "text" and
"meaning", and a literal query of at least 12 characters keeps today's first row. A switch would ask the
reader to predict which leg can answer, which is the decision the router already
makes better. The operator control is a config key, `session.semantic_search`.

### 8.2 Per surface

| Surface | Change | Checked against |
|---|---|---|
| Sidebar search lane | A `"meaning"` row's "Related" chip leads its passage on the row's one status line; no highlight, since the passage need not hold the query | `searchHits.tsx` (`SearchHitTail`, `RelatedLabel`) |
| Older Sessions (sidebar) | The row keeps its two lines: the chip sits on the agent line after the agent name, and the passage is in the chip's tooltip and its screen-reader text. A subtitle would add a third line to every meaning row | `HistoryPane.tsx`; `session-row-fixed-height` in `website/AUTOSDE.yaml`; backend order kept during search |
| Command palette | The chip beside the title; the passage is the subtitle, without a highlight | `sessionsProvider.ts` sets `Result.badge`, `CommandPalette.tsx` draws it. `sessionsProvider.ts` sorts title fuzzy matches above backend order. Measured: 0 of 57 paraphrase queries subsequence-match any of 638 titles, so the bias does not reorder meaning rows |
| Command bar, Search Sessions view | The chip leads the passage on the subtitle line | `commandBar/CommandBarOverlaySlot.tsx` |
| `search_chat_history` | Each line names its match kind; the snippet is the chunk. Tool text: describe the thread in your own words, or give its identifier; a "meaning" snippet need not contain your words | `mcp_tools/sessions.py`; today a meaning hit would print a snippet marked around a stopword (3.2) |
| Channel picker | Same rows; a meaning row's button starts `Related: ` | `messaging/session_resume.py` (`RELATED_MARKER`) |
| Federated search | Local meaning rows interleave by rank with peer rows; a peer row without `match` reads as `"text"`. The reply carries this machine's `semantic: {complete: false, scope: "local"}` while its own index is incomplete; a peer's value is not carried | `api_instances_search_sessions` interleaves by rank, so no scores are compared across sources |

### 8.3 Partial index

During the first build the leg answers from what is indexed. The result carries
`semantic: {complete}` on the `SearchRows` type #23603 adds: whether every visible
session in the scan window is embedded. It carries no count. Beside the scan note's
window size, a count of the window's visible sessions would show how many private
sessions the window holds. While `complete` is false, every surface that shows
#23603's scan note adds "Meaning search is still indexing some sessions." A reader
then knows a missing hit can still arrive.

The first build takes days (section 6.5), so the route also reads coverage. While the
share of the window's visible sessions that are embedded is below
`SEMANTIC_MIN_COVERAGE`, a non-literal query returns
the keyword rows first and the meaning rows after them, so a half-built index never
displaces a keyword result. At or above it, section 7.3 applies as written. The value
0.9 is a starting value; phase 3's harness run reports recall at
several coverage shares to set it.

### 8.4 Latency

The query embedding adds about 200 ms after the 250 ms debounce. During a bulk build
an interactive embed jumps the queue but waits for the batch in flight, about 1.3 s.
Query embeddings are memoised by text and signature, so refining a query re-embeds
only the new text, and the sidebar's debounce already drops intermediate keystrokes.

### 8.5 Known weak spots

- Identifier plus description: the keyword leg needs every word and often finds
  nothing, and the vector leg can miss the identifier. 1 of 6 such queries on set B
  failed both (target 22nd).
- Short common query: with the length condition a query under 12 characters takes the
  vector ranking, but on set C routed R@1 still stays below vector R@1 (0.275 against
  0.312), because 15 of its 80 queries reach 12 characters and fire, among them
  1-word names such as a 12-character project name (section 14). The 0.275 was
  measured again under the length rule; it equals the October whole-query figure by
  coincidence, since the whole-query rule now scores 0.237 on the grown store.
- A query whose answer is not in the corpus still gets up to 10 meaning rows. They
  are labelled, and no floor is set because no measurement supports one (open question 1).

## 9. Risks and rollback

| Risk | Mitigation |
|---|---|
| A second path reaches the ownership filter | Rows pass the same gates before collapse; a test returns a foreign app's session from the vector leg and asserts it is dropped |
| Foreign vectors after a model change | Signature pin; the leg answers from the re-embedded share and the coverage note says so |
| 209 MB resident | Matrix loads on first meaning query and is dropped after idle; off by default until phase 4 |
| Week-long first build | Pending rows are durable; coverage note; bulk priority never blocks a search |

Rollback: `session.semantic_search` off restores today's rows row for row (test 1 in
7.3). Deleting `session_vectors.db` removes the data. The query role is used only by
this leg, so it leaves with it.

## 10. Migration plan

| Phase | Ships | Default |
|---|---|---|
| 0 | #23603 (scan window key, `SearchRows`) | merged first |
| 1 | Recall harness under `src/kiro_crew/eval/bench/` with a synthetic fixture | no behaviour change |
| 2 | Chunk store, indexer, pending and coverage metrics | off |
| 3 | Query role on the embed call, vector leg, routing (including `SEMANTIC_MIN_COVERAGE`), `match`, snippets, labels, tool text, coverage note. Entry condition: open questions 2 and 5 are decided on the harness first, so the routing rule ships once (decided on set D, section 14) | off |
| 4 | Default on, after the harness and an operator-run private set measured on the full index show routed R@1 at or above vector R@1 and literal R@1 at or above keyword, and the operator set's index has reached `SEMANTIC_MIN_COVERAGE`, and the resource ceilings below hold | on |

Phase 4 changes a default, which is the decision this document asks to record.

Exit criteria, each a test or a harness run:

- Phase 1: the harness reports R@1, R@10 and MRR per query type for today's search
  on the synthetic fixture.
- Phase 2: with `session.semantic_search` off, the harness rows equal main's row for
  row; the fixture indexes to coverage 1.0, and a restart mid-build resumes with the
  pending count never rising; the deletion test in section 12 passes.
- Phase 3: a test asserts that an embed call without the query role sends the same
  text as on main; tests 1 to 5 in 7.3, the ownership test in section 9 and the
  count test in section 12 pass; on the fixture, routed R@1 is at or above vector
  R@1 and literal R@1 at or above keyword R@1; the harness reports resident memory
  and CPU at the measured chunk count, and routed against vector R@1 per query kind.
  Where routed R@1 is below vector R@1 on a set (set C today, 0.275 against 0.312),
  the phase 3 pull request lists the gap, and a maintainer accepts it there or the
  rule changes before phase 4.

Resource ceilings for phase 4, measured on the smallest host the project supports:

- Resident memory added by the leg, matrix included, stays under
  `SEMANTIC_MAX_RESIDENT_MB`, starting at 256. A host whose projected matrix exceeds
  it, or exceeds 5% of physical memory, keeps the default off and shows the coverage
  note's reason.
- The bulk build stays within its configured duty of one core, and an interactive
  search during the build stays within 8.4's wait.

Both values are starting values, and phase 3's harness run reports memory and CPU at
the measured chunk count so phase 4 can confirm or replace them.

## 11. Backward compatibility

- `match` is a new field on each row. A caller that ignores it reads today's shape.
- A federated peer row without `match` reads as `"text"`, so a peer on an older
  version merges as it does today (8.2).
- `session.semantic_search` is off until phase 4, and with it off the rows equal
  today's (test 1 in 7.3).
- `session_vectors.db` is a new file beside the FTS index. Nothing existing reads it,
  and deleting it removes the feature's data.
- The query role on the embed call is optional. Existing callers omit it and get the
  vectors they get today.

## 12. Security considerations

`session_vectors.db` holds transcript-derived data: text hashes, message offsets, the
vectors computed from the text, and a chunk's text until its vector is written. That
text is a subset of what the FTS index already keeps, and a vector can leak the text it
came from, so the store gets the FTS index's deletion and privacy contract.

- Restricted sessions: the indexer reads a session through the derivation guard
  (`_withhold_if_restricted`, which applies `is_incognito_transcript`), so incognito
  and temporary sessions are never chunked or embedded. A refused read drops any rows
  the session has.
- Delete: `delete_session` drops the session from this store in the same step as from
  `SessionSearchIndex`, under the same contract. The drop reports whether removal
  happened, and a store that exists on disk but cannot be opened blocks the delete.
- What a drop removes, in one transaction: the session's `chunk_ref` rows, then every
  `chunk` row, with its vector, that no remaining ref points at. A chunk another
  session still references stays, because that text is still in a live transcript.
- Bytes: the store opens with `PRAGMA secure_delete=ON`, and after a drop it
  checkpoints the WAL with TRUNCATE and reads the checkpoint's verdict, as
  `SessionSearchIndex.drop` does. The store has no FTS tables, so zeroed pages and a
  truncated WAL are the whole erasure.
- Resident matrix: every meaning row passes the same `_result_rows` gates as a
  keyword row, so a deleted, private or foreign session never ranks whatever the
  loaded matrix still holds, and the matrix is rebuilt once the store's revision
  moves. A session whose file is gone is dropped by the indexer, as the FTS indexer
  does.
- Counts: the coverage note follows the `SearchRows` contract from #23603 and reports
  no count. `semantic.complete` says whether every visible session in the scan window
  is embedded; incognito and temporary sessions are never judged, so a full window
  that holds private sessions gives the same value and note as one without them. A
  search scoped by `keys` alone, and a `title:` search, which skips the leg, report no
  semantic coverage. The bulk build's progress and pending counts in logs and status
  follow the same rule.
- Embedding runs on the local model, so no transcript text leaves the host.

Pinned by a test: seed a session with a unique chunk, delete it, then assert that no
`chunk_ref`, `chunk` or `pending_text` row remains for it, that neither the database
nor the WAL file contains its text or vector bytes, and that a meaning query no
longer returns it. A second
test pins the counts: a store holding N visible sessions plus any number of incognito
and temporary ones reports the same `semantic` counts, at every stage of the build, as
a store holding only the N visible sessions.

## 13. Alternatives considered

| Alternative | Why not |
|---|---|
| Fuse every query | Measured worse than the vector leg alone (6.4) |
| Store chunks as episodic memory | Different retention; on the measured host 51,005 chunks are five times the configured `episodic_max_count` of 10,000, so retirement would evict memory and sessions against each other |
| BM25 in FTS5 | `SessionSearchIndex` rejects it as a ranker: it cannot express per-field substring counts, so every result reorders |
| Remote embeddings | Transcripts leave the host |
| LLM query expansion | A model call per search, and still no match for a paraphrase sharing no term |
| A FAISS file | No row-level staleness, and `faiss` is optional and absent on some installs |
| A Crew app page | Cannot change the search box people already use |
| float16 or int8 vectors | Not chosen yet: recall at reduced precision is unmeasured. Halves or quarters the matrix (104 MB or 52 MB at 51,005 chunks), so it is the first lever if phase 3 measures the matrix above `SEMANTIC_MAX_RESIDENT_MB` |

## 14. Open questions

1. Floor for meaning rows. Needs a set of queries with no answer in the corpus;
   until then the cap of 10 and the label stand.
2. Identifier plus description. Decided: route on the whole query, not on an
   identifier token. On set D (below) the whole-query rule fired on none of 36 such
   queries, which took the vector ranking (R@1 0.583); routing on an identifier token
   fired on 27 and lowered R@1 to 0.472. `match` is a per-row field (`"text"` or
   `"meaning"`) and does not depend on which rule picked the route.
3. Chunks beyond the first 8 per conversation were not measured; the design indexes
   all of them. Phase 4 measures recall on the full index before the default changes.
4. Should the bulk build run at full duty while the gateway is idle, shortening the
   75 to 161 hours?
5. Rarity condition for the literal branch. Decided: the query must be at least 12
   characters long (`SEMANTIC_LITERAL_MIN_CHARS`). Three candidates were tuned on
   sets A to C (keyword hit cap 5, a 1% share of scanned conversations, minimum length
   12), then scored once on set D. All three lift R@1 from 0.396 to 0.422. The cap
   and the share lower R@5 from 0.703 to 0.667; the length rule lowers it to 0.693,
   within the 0.025 the rule allowed, so it is adopted. The margin is 5 queries, and
   12 was the largest length tried, so the rule may sit on a slope. Phase 3 keeps
   `SEMANTIC_LITERAL_MIN_CHARS` a named constant, and before phase 4 turns the leg on
   by default, 12 is scored again against a wider grid (12, 16, 20) on the next fresh
   query set. Under the rule, literal identifiers keep keyword R@1: 0.583 on set D's
   36 identifier queries, the same as keyword search, and 0.667 on sets A and B.

Set D, used for questions 2 and 5: 40 targets drawn from the indexed conversations
that set A and set B did not use, 192 queries (40 paraphrase, 36 identifier, 36
identifier plus description, 80 of one or two words) written blind from one passage
each by a writer who saw no results. The candidates, grids and decision thresholds
were written down before set D existed. The keyword leg ran on main at `99953f89`
over 796 session files; the vector leg used the same index and model as sets A to C,
and reproduced their vector R@1 exactly.
