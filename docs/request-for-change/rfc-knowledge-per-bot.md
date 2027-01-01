---
title: Knowledge sources for one bot, next to the Global library every bot reads
summary: "Accepted 2026-12-17 by maintainer bolichen97 in [the sign-off on #55012](https://github.com/kirodotdev/KiroCrew/pull/55012). Nothing built: [#53649](https://github.com/kirodotdev/KiroCrew/pull/53649) is open, not merged. A knowledge source is for Global (every bot) or one bot; the gateway reads the caller's bot from its session and every read path returns Global plus that bot's own. Answers [#53268](https://github.com/kirodotdev/KiroCrew/issues/53268). Verified at `c97315ecdd`."
status: accepted
author: the owner
created: 2026-12-15
last-audited: 2026-12-15
audited-at: c97315ecdd
doc-pr: 53351
implementation-prs: [53649]
tracking-issues: [53268]
supersedes: []
superseded-by: []
---

# RFC: Knowledge sources for one bot, next to the Global library every bot reads

**Status:** accepted 2026-12-17 by maintainer bolichen97 in
[the sign-off on #55012](https://github.com/kirodotdev/KiroCrew/pull/55012). It answers [#53268](https://github.com/kirodotdev/KiroCrew/issues/53268).
Every code reference was read at `c97315ecdd`. Its implementation,
[#53353](https://github.com/kirodotdev/KiroCrew/pull/53353), is built at the same time as this document; the measured numbers in
section 6 come from it.

## 1. Summary

Today the Knowledge library is one pile. Every bot, every chat and every app that
can search it finds every document in it. This RFC gives each source an
**audience**: **Global** (every bot, which is what every source is today and stays
after the upgrade) or **one bot**. The gateway still indexes every source once,
into the one store. At query time every read path a bot or an app reaches returns
only Global documents plus the calling bot's own. Who is calling is read from the
caller's own session, never from an argument the agent passes. A bot can add and
remove sources for itself; the owner manages every source on the Knowledge page,
which gets an audience picker.

## 2. Motivation

The owner asked (2026-12-15): give one bot a pile of documents to index that no
other bot sees, keep it apart on the Knowledge page, let the bot manage its own
pile, and let the gateway do the indexing.

What main has at `c97315ecdd`:

- One store, `workspace/knowledge/knowledge.db`, opened by the gateway
  (`dashboard/handlers/knowledge_lifecycle.py`, `setup_knowledge_routes`) and, for
  the search tools, by the in-sandbox MCP server (`mcp_tools/knowledge.py`,
  `local_knowledge_search`, `knowledge_list_sources`, `knowledge_dedup`).
- The only scope a search has is `source_id` and `namespace`, and the tool's own
  text says `namespace` "is a relevance filter, not a security boundary"
  (`mcp_tools/catalog/knowledge.py`). Both scope the seed legs only; the graph leg
  reaches across them on purpose (`retrieval.py`, `HybridRetriever.search`).
- `knowledge_add_document` writes every agent's document into one "Auto-added"
  source, `agent://` (`knowledge/agent_source.py`, `ensure_agent_source`).
- Memory is already per bot: each bot has its own store, and the gateway resolves
  it from the caller's session (`dashboard/handlers/_shared_member_scope.py`,
  `member_request_scope`).

So there is nowhere to put a document for one bot, and nothing that would keep it
there.

## 3. Goals

1. A source the owner gives one bot is found by that bot and by no other bot, on
   every read path: search (keyword, vector, graph), list sources, dedup, the
   page's own routes, and the Crew API search.
2. Every existing source keeps working for every bot, with no step by anyone.
3. A bot adds and removes sources for itself, and only for itself.
4. The owner manages every source, and the Knowledge page shows whom each source
   is for.
5. The gateway keeps indexing everything once: one store, one indexer, one vector
   cache.

## 4. Not goals

- **A boundary against a bot's own shell.** `knowledge.db` is readable (and
  writable) inside the agent sandbox today, like `memory_stores`
  (`sandbox_leaves.py`, `_CREW_READONLY_LEAVES`: "this ordinary sandbox rule is
  not a cross-member confidentiality boundary"). A bot that opens the file with
  `sqlite3` reads every row, as it can read another bot's memory store. This RFC
  closes every tool and API path. Hiding the file from the sandbox is the
  follow-up in section 10; this change makes it possible, because after it no
  knowledge tool needs the file inside the sandbox except the searching MCP server.
- The Sources and List page redesigns. They are on hold and build on this.
- A bot adding a folder or a web page for itself. The gateway would then read a
  path the bot names, outside the bot's sandbox. A bot adds documents it has
  already read (`knowledge_add_document`); the owner adds folders for it.
- Moving a source from one audience to another after it is added. The owner
  removes it and adds it again for the other audience.

## 5. Design

### 5.1 The audience column

`sources.audience TEXT`, added by `_migrate`
(`knowledge/store_parts/schema_migrations.py`). NULL is Global. Every existing row
reads NULL after the upgrade, so every existing source stays Global with no data
step. A value is the bot's **member id** (`ExecutionContext.member_id`), which a
rename does not change. A bot with no member id (an older bot whose memory is the
v1 kind) cannot have sources of its own; its sessions read Global.

A bundle export carries the column (it serializes `SELECT *`), and
`import_bundle` now writes it back, so a source for one bot never arrives Global.

### 5.2 Which items a reader may see

`knowledge/audience.py` holds the rule, in one place:

- A **reader** is the owner (every source), one bot (Global plus its own), or
  Global only (an app, a chat that is not a bot's, a caller the gateway cannot
  vouch for).
- `hidden_source_ids(db, reader)` lists the sources the reader may not read. It is
  empty for the owner, and empty on every library where no source is for one bot,
  so those searches add no filter at all.
- An item is hidden when **every** source that holds it is hidden. "Holds" is the
  store's own membership rule: ownership (`items.source_id`) or a location
  (`source_locations`). So a document the dedup sweep collapsed into another bot's
  copy stays visible to both bots it was given to, and a document that is also in a
  Global source stays visible to all. An item with no holder is Global, as before.

### 5.3 Search: every leg, then once more

`HybridRetriever.search(..., hidden_sources=...)` applies the rule to every leg:

- keyword: a `NOT <hidden>` condition in the FTS query, before its `LIMIT`;
- graph: the same condition in the per-item `HAVING EXISTS` check the leg already
  has for `status`, before its cap, so an entity reached through a hidden item
  ranks nothing;
- vector: the scored ids are filtered before the cut. The candidate query is not
  changed, so every reader shares the one cached matrix of the library
  (`_cached_matrix`); a per-reader query would make one cache entry per bot and
  evict the others (the cache holds two).

Then the returned rows are checked once more, read after the legs, so a write
between a leg and the end cannot leak. A row that stays visible through a readable
holder but is owned by a hidden source cites that readable holder, so its source
name, path and id are never the other bot's.

### 5.3b Dedup never crosses audiences

A dedup collapse hands the winner's text to every holder of the loser. Two
documents of different audiences are therefore never paired (`dedup.py`,
`_match_reason`), by the scheduled sweep, the per-ingest check, the CLI or the
tool: each audience keeps its own copy.

### 5.4 Who the reader is

`dashboard/handlers/knowledge_access.py`, `knowledge_reader(request)`:

| Caller | Reader |
|---|---|
| owner's dashboard | owner |
| an `X-Internal-Secret` caller (an agent's MCP tool) whose session the gateway can vouch for, and that session is a bot's | that bot |
| any other internal caller (a chat that is not a bot's, no session, a session the gateway cannot vouch for) | Global only |
| an app token | Global only |

The internal case is `member_request_scope`, the same proof memory recall uses:
the signed per-session record, never the `X-Session-Key` alone.

### 5.5 The agent tools

The search tools run in the MCP server, next to the store and the embedder they
already cache. They ask the gateway who the caller is, once per call, through a
new strict-internal route `GET /api/knowledge/agent-scope` (answer:
`{"member": <id or null>}`), and read the hidden sources at query time from the
same connection the search then reads. They do not ask at all while no source is
for one bot.

- `local_knowledge_search`: every leg filtered (5.3). A `source_id` of another
  bot's source answers exactly like an unknown id.
- `knowledge_list_sources`: lists Global sources and the caller's own, marks the
  latter `[this bot only]`, and sums the totals from the listed sources, so a
  hidden source's size is not told either.
- `knowledge_dedup`: pairs only documents of sources the caller may read.
- `knowledge_add_document`: a bot's document goes to its own Auto-added source,
  `agent://bot/<member id>`, with that bot as its audience. Any other chat adds to
  the Global `agent://` row, as before. A session the gateway cannot vouch for is
  refused (409 `member_identity_unavailable`): a read fails closed to Global, a
  write must not land there. The crash-residue sweep
  (`reclaim_agent_source_residue`) covers every Auto-added row.
- `knowledge_remove_source` (new): removes one source whose audience is the
  calling bot, through `POST /api/knowledge/agent-remove-source`. A Global source,
  another bot's (which reads as absent) and a remote knowledge base are refused.

When the gateway cannot answer cleanly (a timeout, a connection error, a non-2xx, a
body that is not JSON or names no member), `knowledge_list_sources` and
`knowledge_dedup` refuse and read nothing: the scope is asked before the store is
opened.

### 5.6 The page's routes and the Crew API

Decided (2026-12-15): apps keep working once a bot has its own source. Every
`/api/knowledge/*` page route keeps the owner gate it always had and refuses
nobody for a source being for one bot. Instead each route answers the caller's
own view (`knowledge_access.py`, `caller_hidden`): every source for the owner's
dashboard, **Global only for an app token**, Global plus its own bot's for an
agent's tool. Lists and counts (sources, items and their search, source counts,
namespaces, stats, entities, the graph, an entity's items, related items,
search-for-context, export) leave hidden documents out, and an entity known only
from hidden documents is left out with them. A route about one item or one source
(read, content, export, edit, delete, sync, pause, files, ingest-text, its job)
answers for a hidden one exactly as for an absent one. A visible item's detail
shows only the relations, entities and holders that come from readable
documents, and the graph shows only edges a readable document backs. An app or a
tool cannot name an audience, neither in `audience_bot` nor in a bundle, and a
bundle that names an item this caller may not read is refused, so an import
cannot attach a readable source to a bot's document.

`POST /v1/crew/knowledge/search` searches every source for the machine owner and
Global sources only for an app credential (`crew_api_knowledge.py`), and the Crew
API contract says so.

### 5.7 The owner on the Knowledge page

- An audience picker at the top: **All sources** (today's view, the default),
  **Global**, or one bot. It narrows the Sources list, the source rows of the List
  tab and the flat list (`?audience=` on `/items` and `/source-counts`).
- Each source card says whom it is for: "Global" or "For <bot>".
- The add panel has its own **Available to** choice (Global or one bot) that decides whom
  a new source (folder, web page, uploaded file) is for. It is set once when the
  panel opens, from the picker's own value (not from the loaded bot list, so it
  does not depend on when that list arrives), and after that only the person
  changes it: a failed upload that reopens the panel or a picker change keeps
  it. A name that is no bot is refused at save, and the panel shows why. The picker only filters and never decides alone. Changing a source's audience after it is added is not offered. Only the owner's dashboard may name
  an audience (`audience_bot`); an app or a tool is refused, so nobody else can put
  a document in front of one bot alone. A bundle whose source uri is held here by
  other readers is refused. A remote knowledge base is always
  Global, because it is searched live for every reader.
- A bot's Memory page has one line, "Knowledge for this bot: n", which opens the
  Knowledge page with that bot picked.

The picker shares the Memory page's select and type sizes; the cards keep the
source as their most prominent part, and no Memory-only cue (pin, copy, kind
colours) comes over.

## 6. Measurements

Measured with `test/perf/knowledge_audience_filter.py` on the implementation
branch: 25,000 chunks with 1024-dim vectors, FTS text and three entity mentions
each; half the chunks in one Global source, half split over the bots' sources.
`HybridRetriever.search`, all three legs, `limit=5`, readers interleaved round by
round. "no filter" is the search every reader ran before this change.

| Bots | no filter p50 / p95 (ms) | one bot p50 / p95 | Global only p50 / p95 | rows leaked | file size with / without column |
|---|---|---|---|---|---|
| 1 | 31.2 / 36.0 | 30.8 / 37.4 | 32.5 / 37.7 | 0 | 163,897,344 / 163,897,344 bytes |
| 5 | 32.3 / 35.6 | 32.8 / 34.5 | 32.8 / 37.1 | 0 | 163,897,344 / 163,897,344 bytes |
| 20 | 29.9 / 31.4 | 30.6 / 31.9 | 30.5 / 31.3 | 0 | 163,897,344 / 163,897,344 bytes |

Measured 2026-12-15 on a 1-socket Linux host at load 12 (30 rounds after 2 warm-up
rounds each). The filter costs at most 1.6 ms at p50 on a 30 ms search, at every
bot count. The hidden-source read itself takes under 0.1 ms. The vector leg checks
only its best candidates, a window at a time, so the cost does not grow with the
number of hidden chunks: the full hidden set of 12,500 chunks takes 22 ms to read,
which an earlier draft paid on every search (52 ms p50); this design does not.

The column adds nothing per chunk: it is on `sources`, one short text per source.

## 7. Leak test matrix

`test/test_knowledge_audience.py`. Library: one Global, one bot-A and one bot-B
source, one matching document each.

| Read path | Bot A | Bot B | not a bot | app | owner | Test |
|---|---|---|---|---|---|---|
| keyword leg | Global + A | Global + B | Global | Global | all | `test_each_search_leg_returns_only_what_the_reader_may_read[keyword-*]` |
| vector leg | Global + A | Global + B | Global | Global | all | `...[vector-*]` |
| graph leg (entity on all three docs) | Global + A | Global + B | Global | Global | all | `...[graph-*]` |
| `local_knowledge_search` (gateway names the bot) | Global + A | Global + B | Global | n/a | n/a | `test_local_knowledge_search_returns_only_what_the_gateway_reader_may_read` |
| same, gateway down | Global | Global | Global | n/a | n/a | same, `gateway down` |
| another bot's `source_id` | reads as absent | reads as absent | absent | n/a | n/a | `test_another_bots_source_id_reads_as_absent` |
| `knowledge_list_sources` | lists Global + A, totals of those | | | n/a | n/a | `test_knowledge_list_sources_lists_only_the_readers_sources` |
| `knowledge_dedup` | never names B's document | | | n/a | n/a | `test_knowledge_dedup_never_names_another_bots_document` |
| dedup sweep, a Global copy of B's text | not paired; B's items stay hidden from A | | | | | `test_dedup_never_pairs_documents_of_different_audiences` |
| a row also held by Global | visible, cites the Global source, not B's | | | | | `test_a_visible_row_cites_a_holder_the_reader_may_read` |
| every page route, app token | n/a | n/a | n/a | Global view; a bot's item or source reads as absent | all | `test_an_app_reads_the_global_view_of_every_page_route_and_never_a_bots` |
| a Global item's detail, app token | n/a | n/a | n/a | no relation, entity or holder from a bot's document | all | same test |
| `?source_id=<bot source>`, app token | n/a | n/a | n/a | empty page | all | same test |
| import naming a bot's item, app token | n/a | n/a | n/a | 400, nothing written | allowed | same test |
| graph and stats, app token | n/a | n/a | n/a | only entities and edges from readable documents | all | same test |
| every page route, owner | n/a | n/a | n/a | n/a | every source | `test_the_owner_still_reads_every_source_on_the_page` |
| Crew API search | n/a | n/a | n/a | Global | all | `test_the_crew_api_searches_global_only_for_an_app_credential` |
| `knowledge_remove_source` | own: removed; B's: 404; Global: 403 | | not a bot: 403 | | | `test_a_bot_removes_only_its_own_source` |
| remove a row with a remote registration | 403 | | | | | `test_a_bot_cannot_remove_a_source_with_a_remote_registration` |
| `knowledge_add_document` | A's own row | B's own row | Global row | | | `test_a_bots_added_documents_go_to_its_own_source` |
| add from a session the gateway cannot vouch for | 409, nothing written | | | | | `test_a_write_from_a_session_the_gateway_cannot_vouch_for_is_refused` |
| naming an audience (`audience_bot`) | 403 | 403 | 403 | 403 | allowed | `test_only_the_owner_picks_whom_a_source_is_for` |
| bundle export / import | audience kept | | | | | `test_a_bundle_keeps_each_sources_audience` |
| bundle uri held here by other readers | import refused, nothing written | | | | | `test_a_bundle_cannot_file_one_audiences_documents_under_another` |
| who the reader is | from the verified session only | | | | | `test_the_reader_comes_from_the_callers_identity`, `test_an_unverified_session_reads_global_only` |

48 tests, all green (the app case checks 14 page routes in one test). Four mutations
each turned tests red: dropping the dedup audience check (1 red), dropping the
citation re-point (1 red), dropping the keyword leg's condition (15 red), and
giving an app the owner's view (1 red).

## 8. Backward compatibility

- Every existing source is Global after the migration; every bot finds what it
  found before. A library where no source is for one bot runs exactly the old
  queries (no filter is added); the MCP tools still ask the gateway once, so a shared turn is refused there too.
- Apps that read the page's routes (`/api/knowledge` grants) keep working; once
  some source is for one bot (which the first `knowledge_add_document` from a bot
  also makes) they read the Global view.
- `knowledge_add_document` from a bot now lands in that bot's own source. Its
  documents from before stay in the Global row.

## 9. Security considerations

- The reader comes from the gateway's proof of the caller's session
  (`member_request_scope`), the same one memory recall uses. No tool argument names
  a bot.
- An unverified session, no session and an unmigrated library (no column means no
  source for one bot) read Global only. A gateway the tool cannot reach, or that
  answers badly, reads nothing: `knowledge_list_sources` and `knowledge_dedup` refuse.
- The page routes give every caller but the owner its own view; a hidden item or
  source reads as absent.
- Not closed here: a bot's shell reading `knowledge.db` directly (section 4).

## 10. Follow-ups

1. Hide `workspace/knowledge/` from the agent sandbox, once the searching MCP
   server reads it through the gateway or through a sealed view, so the boundary
   also holds against a bot's own shell.
2. Change a source's audience in place, if the owner asks for it.

## 11. Open questions

1. Should a chat that is not a bot's (the owner's own plain chat) read every
   source, as the owner does on the page? This RFC gives it Global only, so a
   document given to one bot is found by that bot alone.
