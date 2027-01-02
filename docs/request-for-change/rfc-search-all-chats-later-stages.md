---
title: Search all chats, later stages -- message links, matches by meaning, tool output
summary: "Accepted by maintainer bolichen97 in his [review of #42015](https://github.com/kirodotdev/KiroCrew/pull/42015#pullrequestreview-6063857145) on 2026-11-25, as written. Stage A (copy a link to a hit, `components/globalChatSearch/`) is built; stages B and C are not. Answers [#38023](https://github.com/kirodotdev/KiroCrew/issues/38023). Verified at `50fe0f6cf2`: Search all chats (`components/globalChatSearch/`, `GET /api/sessions/search/messages` in `dashboard/handlers/sessions_parts/message_search.py`) lists `user` and `assistant` hits with `{index, role, ts?, mid?, snippet}` and offered no link to a hit, message search has no meaning leg (`search_sessions` gained one behind the default-off `session.semantic_search` in [#44678](https://github.com/kirodotdev/KiroCrew/pull/44678), rfc-session-semantic-search phase 3's backend half, so stage B's entry condition is met), and `tool` rows rank a chat but are never listed. Proposes, each stage on its own: (A) a Copy link action on a hit through `copySessionLink`, frontend only; (B) meaning hits marked `match`, mapped from the chunk's `message_index`, once that phase ships; (C) listing `tool` rows behind a default-off `session.search_tool_output`, adding no index text. Attachment text is a non-goal."
status: partial
author: RohanK6
created: 2026-11-24
last-audited: 2026-12-06
audited-at: 67dc3dd01e
doc-pr: 42015
implementation-prs: [47299]
tracking-issues: [38023]
supersedes: []
superseded-by: []
---

# RFC: Search all chats, later stages

**Status:** accepted on 2026-11-25 by maintainer bolichen97's sign-off on
[#42015](https://github.com/kirodotdev/KiroCrew/pull/42015#pullrequestreview-6063857145)
("Bolin accepts this RFC as written"). Stage A (copy a link to a hit) is
built ([#47299](https://github.com/kirodotdev/KiroCrew/pull/47299)); stages B
and C are not. Stage C as accepted rested on a wrong reading of what a `tool`
row holds; [§5](#stage-c-tool-output-default-off) now states the code fact and
the two ways Stage C can go, and [§12](#12-open-questions) asks which one, and
whether Stage B may start now.
On 2026-11-16 KiroCrewCaptain wrote on
[#38023](https://github.com/kirodotdev/KiroCrew/issues/38023) that the deferred
stages are not on the current plan and that a design goes through this
request-for-change process. That decision is now recorded in
[§13](#13-decision); only stage A is built. Every main-side
reference was read at `50fe0f6cf2`.

Credit: stages 1 and 2 of Search all chats shipped in
[#38024](https://github.com/kirodotdev/KiroCrew/pull/38024) (part of
[#38022](https://github.com/kirodotdev/KiroCrew/issues/38022)); the later stages
were parked in #38023. The cost review of archive search on
[#38222](https://github.com/kirodotdev/KiroCrew/issues/38222) (CrysisDeu,
2026-11-17) and the open fix for it,
[#39672](https://github.com/kirodotdev/KiroCrew/pull/39672), set the cost rules
§7 applies to every stage that adds text to the search index.

## 1. Summary

Search all chats (⌘⇧F / Ctrl+Shift+F) finds the messages that match across
every chat and jumps to the one the person picks. Three things it did not do
when this document was written, in the order this document proposes them:

- **Stage A, message links (the concrete first stage):** copy a link to a hit
  from the result list, the same link a chat message's "Copy link to message"
  gives. Frontend only; no new route, no new index text.
- **Stage B, matches by meaning:** list the messages of a chat that matched by
  meaning, once session search has its meaning leg. Blocked on
  [rfc-session-semantic-search.md](rfc-session-semantic-search.md) phase 3.
- **Stage C, tool output:** let a search match what a tool returned (`tool`
  rows), behind its own default-off setting, under the cost rules of §7.
  Attachment text stays out (§4).

Each stage can be accepted, changed or dropped without the others.

## 2. What main has today

| Piece | Where | What it does |
|---|---|---|
| The dialog | `website/src/components/globalChatSearch/GlobalChatSearchDialog.tsx` | Lists hits grouped by chat, filters by Bot, speaker and date, and on Enter or click resumes the chat (`resumeFromHistory`) and files a `pendingMessageJump` with the hit's `ts` and `mid`. |
| The route | `GET /api/sessions/search/messages` (`dashboard/handlers/sessions_parts/message_search.py`) | Ranks chats with `search_sessions`, then reads each ranked chat's paging corpus (`read_messages_chained_full`) and lists the `user` and `assistant` messages whose string `content` matches (`message_hits`). Each hit is `{index, role, ts?, mid?, snippet}`; at most `MAX_HITS_PER_SESSION` (5) excerpts per chat and `MAX_SESSIONS` (50) chats. |
| Message links | `website/src/utils/shareUrl.ts` (`buildShareableUrl`, `copySessionLink`) | Builds `/chat/<slug>?sid=<key>&msg=<ts>[&mid=<mid>]`. Used by a message's "Copy link to message" (`AssistantMessage.tsx`, `UserMessage.tsx`, without `mid`) and by the pinned messages panel (`PinnedMessagesPanel.tsx`, with `mid`). `resolveMsgIndex` prefers `mid` and falls back to `ts`. |
| A link to a closed chat | `pages/chat/useChatPageSessionController.ts` (`sidClosed`, `resumeSidClosed`) | A `?sid=` naming a chat that is not open shows a notice with a Resume action instead of opening it. |
| Search by meaning | [rfc-session-semantic-search.md](rfc-session-semantic-search.md), status `partial` | Phase 2 (the chunk store, behind `session.semantic_search`, default off) is on main. Phase 3's backend half, the vector leg `search_sessions` reads (`history_vectors_search.py`), is on main as [#44678](https://github.com/kirodotdev/KiroCrew/pull/44678): with the flag on, each session row carries `match` (`text` or `meaning`). A chunk records `message_index`, its message's position among the texts `_iter_message_texts` yields. |
| Searchable text | `SessionCatalogProjection._iter_message_texts` (`history_search.py`) | The non-empty string `content` of every row except the metadata header and a host-sandbox refusal row. The fold, the snippet and the SQLite index row (`history_index.py`) read it all; the chunk store reads only its `user` and `assistant` rows (`history_vectors_index.CHUNK_ROLES`). `message_hits` then keeps `user` and `assistant` rows only, so a `tool` row's text can rank a chat but is never listed as a hit. |
| Tool rows | `tool_row_prefix.tool_row`, `dashboard/chat_turn/tool_results.py` | A `tool` row's `content` is its label, `"Tool: <title>"` (or `"Approved: ..."`, `"Refused: ..."`), written by `tool_row(kind, body)`. What the tool returned is in the row's `meta.output`, set by `_on_tool_result` (`_meta["output"] = _out`) after `chat_utils._redact_tool_field`, which redacts it and caps it at `_MAX_TOOL_FIELD` (1,000,000 bytes). The row, `meta` included, is saved with the transcript (`_persist_tool_result_rows`). `_iter_message_texts` reads `content` only, so no search reads `meta.output` today. |
| Attachments | a user row's `meta.files` | The names of the files a turn attached. Their contents are not in the transcript. |

## 3. Goals

- Copy a link to one hit without opening the chat first.
- List hits that matched by meaning, marked as such, once the meaning leg exists.
- Let a person who wants it find a message by what a tool returned, without
  making search slower or larger for anyone who does not.
- Keep every cost rule the #38222 review set (§7).

## 4. Non-goals

- Extracting text from attached files (PDFs, images, documents). That is an
  indexing pipeline of its own, with its own storage and privacy review.
- Changing how `search_sessions` ranks chats, or its query syntax.
- Building the meaning leg itself. Stage B only reads what
  [rfc-session-semantic-search.md](rfc-session-semantic-search.md) phase 3 builds.
- Searching archive segments of reasons other than `rotate`; #39672 keeps them
  out on purpose.

## 5. Design

### Stage A: copy a link to a hit (concrete first stage)

- **Where:** each hit row in the dialog gets a "Copy link" action (an icon
  button, and the same item in the row's keyboard context: a shortcut is open
  question 1). It calls `copySessionLink(result.key, result.title, hit.ts, mode,
  hit.mid)`, the same function the pinned messages panel calls, so the link has
  the same shape and resolves through `resolveMsgIndex` the same way.
- **When it is offered:** only for a hit that carries `ts`. A hit with no `ts`
  has nothing the deep link can resolve, so it gets no action, as a message
  without `ts` gets none today.
- **What the link opens:** an open chat jumps to the message. A chat that is not
  open shows main's existing closed-chat notice with Resume (`sidClosed`); the
  phase exit test checks that the jump still lands after Resume.
- **Feedback:** the copied / failed icon and `ErrorNotice` the message actions
  already use (`flashCopy`, `copyOutcomeIcon`). Strings through the i18n
  catalog.
- **Server:** no change. The route already returns `key`, `ts` and `mid`.
- **Not in Stage A:** a link that opens the dialog with a query filled in.

### Stage B: matches by meaning

Entry condition: rfc-session-semantic-search phase 3 is on main and its
`match` field ships on `search_sessions` rows.

- **Rows:** a chat the meaning leg returned and the keyword gate did not lists
  its best chunk as one hit: `{index, role, ts?, mid?, snippet, match:
  "meaning"}`. `index` comes from the chunk's `message_index` mapped onto the
  paging corpus the route already reads; the snippet is the chunk, redacted, as
  that RFC's §7.4 already cuts it. A keyword hit carries `match: "text"`.
- **Mapping the index:** `message_index` counts the texts `_iter_message_texts`
  yields, while the dialog's `index` counts rows of `read_messages_chained_full`.
  The route maps one onto the other by walking the same corpus once, keeping the
  rows `_iter_message_texts` would yield. A chunk whose message cannot be found
  (the chat changed since it was chunked) is dropped, never pointed at the wrong
  row. With #39672, both lists start with the archived head, and its
  `CORPUS_VERSION` re-chunks rows stored before.
- **Dialog:** a meaning hit is labelled "Related", the label
  rfc-session-semantic-search §8.2 gives a meaning row in the sidebar, and lists
  below the text hits of the same chat. No mode switch; with the setting off the dialog is unchanged.
- **Gates:** every gate a keyword hit passes (app ownership through
  `_AppOwnedKeys`, the role and date filters, redaction, incognito and temporary
  chats left out).

### Stage C: tool output (default off)

The accepted text said Stage C searches "the string `content` of `tool` rows",
which it took to be what a tool returned. It is not: `content` is the row's
label, `"Tool: <title>"`, and the output is `meta.output`, which no search reads
(§2, "Tool rows"). Listing `tool` rows by `content` finds which tool ran, not what
it returned. Stage C can go one of two ways; [open question 3](#12-open-questions)
asks which.

Common to both:

- **Setting:** `session.search_tool_output`, `false` by default. With it off the
  route's reply equals main's, and `role=tool` answers `400 invalid_role` (§8).
- **Listing:** with the setting on, `message_hits` also lists `tool` rows, the
  speaker filter gains "Tool output", and a tool hit shows its own icon and label.
- **Excerpt:** the same redaction as every hit (`redact` on the whole text before
  the cut), plus the refusal-row skip, cut around the match like any other.
- **Attachments:** a hit may show the names in `meta.files` beside a user hit
  (no file contents, §4).

**C1, the label only.** The text matched and shown is the row's `content`, the
label. `_iter_message_texts` already yields it, so a tool label already ranks a
chat. No index or chunk change, no version bump, no rebuild. It answers "which
chat ran the tool called X", and nothing a tool printed.

**C2, the output.** The text matched and shown is `meta.output` (the label as
well). Because `search_sessions` ranks a chat on what `_iter_message_texts`
yields, a word only the output holds never ranks its chat, so the route never
reads that chat's corpus to list the row. C2 therefore has to put `meta.output`
into what `_iter_message_texts` yields, which the SQLite index row and the fold
read:

- An `_INDEX_VERSION` bump: a one-time rebuild of every index row.
- If the output is indexed only while the setting is on, each flip of the
  setting rebuilds again; if it is indexed always, the setting only decides what
  is listed, and the index grows for everyone.
- The chunk store does not change: the chunk pass reads
  `_iter_message_texts(key, roles=CHUNK_ROLES)` (`history_vectors_index.py`),
  and `CHUNK_ROLES` is `user` and `assistant`, so a `tool` row never reaches
  `chunk_messages`. No `CORPUS_VERSION` bump, no new chunk and no embedding.
  Matching tool output by meaning would also add `tool` to `CHUNK_ROLES`, which
  is a separate choice and not part of C2.
- A tool output can be up to 1,000,000 bytes per row (`_MAX_TOOL_FIELD`), so
  the index takes the size in §7.

## 6. Migration plan

| Phase | PR-sized change | Exit criteria |
|---|---|---|
| A | "Copy link" on a dialog hit. Frontend only. | A copied link opens the chat at that message, by `mid` when the hit has one; for a closed chat, Resume then lands the jump; a hit without `ts` has no action; a refused clipboard write shows the error. Screenshots attached to the PR. |
| B | `match` on hits, the index mapping, the "Related" label. Blocked on rfc-session-semantic-search phase 3. | With `session.semantic_search` off, the route's reply equals main's. With it on, every meaning hit's `index` opens the message its chunk came from; a stale chunk is dropped; an app sees only its own chats. |
| C1 | `session.search_tool_output`, the role, the speaker filter entry; tool rows matched on their label. | With the setting off, the reply equals main's. With it on, a word only a tool row's label holds lists that row, redacted, and no index or chunk row grows. |
| C2 | C1, plus `meta.output` in `_iter_message_texts` and the `_INDEX_VERSION` bump. | With the setting off, the reply equals main's. With it on, a word only a tool's output holds lists that row, redacted, the SQLite index and the fold grow by that output and no more, and the chunk store does not change. |

Each phase can be dropped without the later ones.

## 7. Costs (the #38222 rules)

The #38222 review named the costs a search change must not add. Each stage,
against each:

| Cost from #38222 | Stage A | Stage B | Stage C1 | Stage C2 |
|---|---|---|---|---|
| Reading archive or transcript files on the query path | none | none new: the route already reads each listed chat's paging corpus | none new: the same read | none new: the same read |
| Work under the transcript lock (`index_session` reads the whole corpus while it holds `_locked(key)`) | none | none: chunks are read from the store | none: no index change | more: each indexed chat's fold also reads its tool outputs, and the one-time rebuild re-reads every chat |
| Retention's drop under a writer's lock, its `BEGIN IMMEDIATE` and WAL truncate | none | none | none | larger rows to drop, same steps |
| Index or chunk store growth | none | none | none | the SQLite index and the fold grow by the tool output text, below; the chunk store does not (`CHUNK_ROLES`) |

C2's growth, on a synthetic chat: 200 tool calls whose labels average 40
characters and whose outputs average 2,000 characters add about 8 KB of label
text today and about 400 KB of output text under C2, so that chat's indexed text
grows about fiftyfold. One output at the `_MAX_TOOL_FIELD` cap adds up to 1 MB on
its own. The chunk store and its embeddings stay as they are, since the chunk
pass reads `user` and `assistant` rows only. C2 indexed only while the
setting is on keeps the growth to people who turned it on, at the price of a
rebuild on each flip; indexed always, it costs no rebuild on a flip and grows the
index for everyone.

## 8. Backward compatibility

- Stage A adds a button; no route or field changes.
- Stage B adds `match` to each hit. A client that ignores it sees the same
  fields as today. With `session.semantic_search` off, nothing changes.
- Stage C adds a setting, default off, and `tool` as a value of the route's
  `role` parameter. With the setting off, `role=tool` answers the same
  `400 invalid_role` an unknown role value answers today, and every other
  reply is unchanged.

## 9. Risks

- **Stage A:** a link copied from a hit names a chat the receiver may not be able
  to open (another person's Crew, a deleted chat). That is true of every message
  link today; the receiver gets main's existing "not found" or closed-chat
  notice.
- **Stage B:** a wrong index mapping would jump to the wrong message. The mapping
  drops anything it cannot match exactly, and its exit test checks every hit.
- **Stage C:** tool output holds what the person never typed: file contents,
  command output, API answers. Redaction is the same as for every hit, but a
  person may be surprised that a search lists it. That is why it is default off
  and labelled "Tool output".

## 10. Security and data considerations

- No stage adds a route, a token path or a store.
- Every hit passes `redact` before it is cut, and the refusal-row skip, as today.
- Incognito and temporary chats stay out of every stage.
- An app caller keeps seeing only the chats it owns (`_AppOwnedKeys`), in every
  stage.

## 11. Alternatives considered

- **Stage A as "open in a new tab" instead of "copy link".** A new tab loses the
  dialog; a link is what the pins panel and message menus already give.
- **Stage B by running a second, per-message vector query in the route.** It
  would embed every listed message on each search. The chunk store already
  holds them.
- **Stage C by indexing attachment text.** It needs file extraction, storage and
  a privacy review of its own (§4).

## 12. Open questions

1. Should Stage A also bind a key (for example ⌘C on the selected hit), or only
   the button?
2. Stage B: should a chat with only meaning hits list at all when the person
   filtered by speaker or date? This document proposes yes, with the same
   filters applied to the chunk's message.
3. Stage C: C1 (the label, no index change) or C2 (the output, with the SQLite
   index growth and the rebuilds in §7)? And for C2, is the output indexed
   only while the setting is on, or always?
4. #38023 also lists the Bot filter, which today offers only the Bots seen in
   results. Listing every Bot needs the agents list; is it wanted as a small
   change of its own, outside this document?
5. Stage B's entry condition asks for rfc-session-semantic-search phase 3 on
   main. Its backend half is ([#44678](https://github.com/kirodotdev/KiroCrew/pull/44678)):
   with the flag on, every `search_sessions` row carries `match`, and each chunk
   records `message_index`. Those are what Stage B reads. May Stage B start now,
   or wait for the rest of phase 3 (its labels, snippets and coverage note)?

## 13. Decision

Accepted as written on 2026-11-25 by maintainer bolichen97 in his
[review of #42015](https://github.com/kirodotdev/KiroCrew/pull/42015#pullrequestreview-6063857145)
("Bolin accepts this RFC as written"). Implementation PRs may now open
against this design.
