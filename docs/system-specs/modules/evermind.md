# Evermind

Owners: `kiro_crew.evermind` (the tree, its store and summarizer, the gateway
service and the slot leaf), `kiro_crew.dashboard.handlers.evermind` (the memory
routes), `kiro_crew.mcp_tools.evermind` (the `evermind_zoom` and
`evermind_date` tools), and the three turn hooks in the dashboard runner listed in
[Turn hooks](#turn-hooks).

## 1. Purpose

Evermind is one dashboard chat whose memory never fills up. Every message is
kept, and every message and pair of adjacent summaries is summarized into a
binary tree of one-line summaries. Each turn sees a *view* of the whole chat
(recent messages one line each, older ones covered by fewer, broader lines) and
runs on a fresh backend conversation, so the view is the turn's only memory and
no compaction ever drops anything. The agent opens any line back into the two it
was made from with `evermind_zoom`, down to the original message.

The design follows UniiChat's memory tree (Apache-2.0).

## 2. The session and the switch

The Evermind session is the dashboard slot whose key is `evermind`
(`evermind.slot.EVERMIND_SLOT_KEY`). Its turns run as Evermind only while
Evermind is on: `<data home>/evermind/enabled` exists. `slot.enabled` reads
that file once per gateway and keeps the answer on its state; only
`POST /api/evermind/enabled` changes it. Turning it on makes and pins the session
(title `Evermind`) if it is missing; turning it off keeps the session and its
memory, which then behaves as an ordinary session.
At startup, once the open-tab restore has run, the gateway makes and pins the
session again while Evermind is on (`handlers.evermind.ensure_slot_at_boot`): the
restore rebuilds only a session that wrote a transcript line, so a never-used
Evermind chat would otherwise come back as "on" with no session.

While Evermind is on, its session cannot be closed: `close_slot` itself refuses
it (`409 evermind_protected`), so the slot API (`DELETE /api/chat/slots/evermind`),
session control (`close_target`), the empty-session discard and the idle sweep
all keep it. The history delete (`DELETE /api/sessions/{key}`) and the unpin
(`PATCH /api/chat/slots/evermind/pin`) refuse it the same way. It is removed only
by `POST /api/evermind/remove`, which turns Evermind off first. Should the session
still be missing while the switch is on, `GET /api/evermind` makes and pins it
again, so Settings never reads "on" with no Evermind chat. It does so only once
the startup restore has reached the boot hook: the restore skips a key that
already has a slot, so a session made earlier would hide the saved one.

The dashboard reveals Settings > Evermind behind the `mc-preview-evermind`
preview flag.

`evermind/slot.py` is a leaf the runner imports on every turn; it does not load
the tree.

## 3. The tree

`evermind/tree.py` holds one chat's tree under `<data home>/evermind/`.

- Node `(0, i)` is message `i` in at most `NODE_BYTES`; node `(lv, i)` merges
  `(lv-1, 2i)` and `(lv-1, 2i+1)`. A source that fits is its own node and is
  stored at once; a longer one is a job for the summarizer.
- A view lists nodes tiling the chat from message 0 to its end. Past its `high`
  bytes it merges the adjacent siblings whose parent is built and most due
  (`(T + 1) / 2^lv - i`, T the view's end) down to half, so detail fades with age
  and the view changes only at its end between merges. The turn view's high is
  `view_high_for(window)`: `VIEW_WINDOW_SHARE` of the turn model's context window
  (`window_for_provider_client`, `DEFAULT_WINDOW_TOKENS` when unknown) at
  `BYTES_PER_TOKEN`, up to `VIEW_MAX_BYTES`. `VIEW_HIGH_BYTES` is a floor only
  when the window is unknown: a known small window gets its share and no more
  (never under four lines). A quarter
  leaves the turn its working room under the session's autocompact threshold. A
  smaller high merges the view down at once; a larger one lets it grow, never
  un-merging. The rendered view is capped at the same high: while summaries are
  pending it keeps its newest lines and names the left-out span's roots to zoom.
  The summaries read their own view (`seen`, `SEEN_HIGH_BYTES`) up to the first
  message not built.
- A line not built yet renders as `(not summarized yet: zoom it)`: a turn never
  waits for a summary. The turn also gets the last `RECENT_MESSAGES` messages
  whole in `<recent>` (within `RECENT_BYTES`), so the previous reply is always in
  view whether or not it is summarized yet. A `chat` or `recent` tag inside a
  line of either block is written in square brackets (`[/chat]`, `[recent]`), so
  no message or summary can close a block. The stored text is not changed.
- A merge starts when a view passes its high and lands whole; one held up by
  missing parents goes on at the next message, never at a summary landing.
- Storage (`evermind/store.py`): `messages.jsonl` and `nodes.jsonl` are
  append-only and read by byte offset; `views.json` is derived and replaced
  whole, when a merge changes a view (leaves a view gains at its end are reached
  again at a load). A record is written unbuffered, and a write or sync that
  fails is cut back to where it started through the file descriptor, so a
  fragment never joins the next record, on a full disk either. A load cuts each log back to its last
  whole record before anything is appended after it (the messages log at its
  first torn, unreadable or out-of-order record), keeping the cut bytes in
  `<log>.cut-<time>`, and drops every node that reaches past the messages kept.
  The folder and every file in it are owner-only.
- A ready node's source never changes, so each is checked once for fitting a
  line as it becomes ready (`_store_free` reads only the new ones): an import of
  n messages reads each message once. An append does a fixed amount of work
  besides: a view that found no pair to merge looks again only after a parent is
  built, the cache of line texts is pruned only by a merge, and the first unbuilt
  leaf is a pointer that only moves on.
- Threading (`evermind/worker.py`): the tree is not thread-safe and does file
  I/O, so every read and write of it runs on one dedicated worker thread, never on
  the gateway's event loop.

## 4. Summaries

`evermind/summarizer.py` keeps up to `MAX_PARALLEL_SUMMARIES` jobs running.
Each is one tool-free call through `llm_helpers.run_bg_oneliner` (a fresh
background session on the selected backend) on the model of
`agent.role_models.evermind` (`service.summary_model`; unpinned, `"auto"`, never the
chat's model). A line over `NODE_BYTES` is asked
for again, showing where it must end, up to `SUMMARY_TRIES` times, and the
shortest is kept; a reply that is empty is replaced by the clipped source. A call
that fails gives its job back to the tree and the summarizer retries after
`SUMMARY_RETRY_SECS`, so calls that fail for a while only delay a node. A leaf's
prompt holds at most `SUMMARY_SOURCE_BYTES` of its message (a longer one as its
two ends around a note of what is left out; `zoom` still gives it whole), so no
message is too large for the summary model. A failure counts against a node
only when another summary about as large (half its prompt or more) answered
since the node's last failure: that separates the source from the backend, with
no call of its own. After `SUMMARY_FAILURES` such failures its clipped source is
stored instead, so a source the backend refuses every time stops costing a call
a minute once the chat's other summaries go on beside it. A backend that is
down, signed out, held by the memory gate, or that times out or refuses summary
calls under load answers nothing that large meanwhile and never clips a line; a
refused source with no summary beside it waits the same way. Each job carries the tree's
generation, which **Clear memory** moves on: a summary written for the cleared
tree is dropped when it returns.

## 5. Turn hooks

| Where | What |
|---|---|
| `chat_turn/prompt_assembly._turn_build_prompt`, before notices are prepended to the message | `service.turn_prefix` renders the view and `<recent>` into the request prefix (`request_prefix_context`, so the user's span is unshifted) and remembers the turn's own message for the landing. A slash command takes the `if is_slash:` arm instead, where `service.slash_command` writes a stopped turn's message as it stands and marks the command's output as not to be written |
| `chat_turn/prompt_assembly._session_replay_history` | a Evermind cold start replays no transcript; it pays the replay-suppression flag and the first-turn history debt like the suppression arm |
| `chat_turn/stop_recovery._turn_persist_and_settle`, beside `post_turn_reply` on a landed turn | `service.turn_landed` writes the message and the turn's spoken reply rows (`_turn_reply_mids`) to the tree in the background and marks the turn landed |
| `chat_turn/queue_cycle._end_turn_tail`, before the deferred-reset consume | `slot.turn_ended` arms `_pending_discard_conversation_key` for a landed turn, so the same consume discards the backend conversation (`replay=False`) |

- **Recovery.** A turn that does not land (stopped, or continued by a recovery)
  keeps its conversation and its remembered message, which is also kept on disk
  (`pending.json`) so a recovery after a gateway restart still writes it. A
  synthetic turn (a recovery, a synthesis) does not replace the message, so the
  continuation lands the original request once; a synthetic turn after a landed
  one (the answer after sub-agents report) writes its reply alone.
- **A stopped turn is kept.** When the person sends a new message after stopping
  a turn, the stopped message is written to the tree first, then the new one
  takes its place; neither is lost. The same message sent again by the runner
  itself (the agent process died, a model swap) stays remembered and lands once.
  A message that ends with the stopped one after a blank line is either that
  replay with the runner's notices in front or the person's own new words above
  the stopped ones; the two read alike, so the longer text is remembered in
  place of the stopped one and lands once, as the person's message.
- **Clear memory.** `service.forget` (Clear memory, Remove with "forget") clears
  the tree and all that could bring a message back: the remembered message in
  memory and in `pending.json`, the `.cut-*` side files, and the landing of a
  turn that was under way or of a recovery that continues it. That mark is in
  memory only and goes when a turn lands or the person starts one.
- **Kinds.** A message automation wrote (a cron notification, a subagent report,
  a monitor wake, an auto-nudge) is recorded as `event`, never as `user`.
- **Privacy.** An incognito or temporary slot's turns are never written to the
  tree, and a temporary slot is not given the view. A stopped (not private)
  message remembered before a private turn is written on its own, never paired
  with the private reply.

## 6. Routes and tools

| Route | Caller | Answers |
|---|---|---|
| `GET /api/evermind/zoom?id=&n=&at=` | `evermind_zoom` (MCP-only, strict internal) | the session the Evermind slot runs on, while Evermind is on |
| `GET /api/evermind/date?id=` | `evermind_date` (MCP-only, strict internal) | the same |
| `GET /api/evermind` (and `/status`) | Settings, sidebar | the switch, whether the session exists, the tree's size and pending summaries |
| `POST /api/evermind/enabled {enabled}` | Settings | turns Evermind on (making and pinning its session) or off |
| `GET /api/evermind/view` | Settings memory browser | the view's lines |
| `GET /api/evermind/browse?id=&n=&at=` | Settings memory browser | a line opened, or a message whole, with the next page's offset as its own `next_at` field |
| `GET /api/evermind/export` | Settings | every message and node as a JSON download |
| `POST /api/evermind/import[?dry_run=1]` | Settings | adds an exported chat (the file's bytes) to the tree; `dry_run` answers what it would add (section 7) |
| `POST /api/evermind/clear` | Settings | forgets every message and summary and the imports record; the transcript stays |
| `POST /api/evermind/remove {forget}` | Settings | turns Evermind off and closes its session; `forget` also clears the tree |

The memory routes recognize the caller with `_recognize_session` and refuse
anything but the effective session key of the Evermind slot
(`not_evermind_session`). The Settings routes answer the dashboard owner alone
(`require_owner_dashboard_request`). The tools are stateless, pass the strictly
verified session key (`mcp_tools/evermind.py` is a reflexive tool module), and
are listed only while Evermind is on (`advertised`); each Evermind turn starts
a fresh session, so a switch reaches the next turn's tool list.

## 7. Importing a chat

Settings > Evermind > **Import a chat** (beside **Export memory**, enabled while
Evermind is on) takes a file the session export writes
(`GET /api/chat/slots/{slot}/export`, a `.kcsession.json.gz`) and adds that chat
to the tree. The client posts the file's bytes twice: first with `dry_run=1`,
whose answer the confirm shows ("Messages remembered goes from N to M"), then for
real. Nothing names a server path.

The route reads the body with the session import's own reader
(`session_transfer._read_bundle_body`: gzip or plain JSON, streamed to disk under
its upload and memory admission), checks it with `_validate_bundle` (a known
`bundle_version`, a non-empty `messages` list of `user` / `assistant` rows; any
other role refuses the file), and redacts the rows with `_build_redacted_rows`,
the same redaction an ordinary import applies. `evermind.importer` then refuses a
file over its caps (`MAX_PACKED_BYTES` on the request length, `MAX_MESSAGES`,
`MAX_MESSAGE_CHARS`, `MAX_TOTAL_CHARS`; refused, never cut) and appends, in the
file's order:

1. one `event` line it writes itself, naming the chat's title (flattened,
   redacted), how many messages follow and the times they span, so a later turn
   tells what was said in that chat from what was said here;
2. each `user` row as a `user` message and each `assistant` row as an `agent`
   message, dated with the row's own `ts`. A row with no text is skipped and
   counted (`skipped_empty`). Nothing from the file becomes an `event`.

So a chat of n messages adds n + 1 lines (`adds`). The digest of the file and of
each row is kept in `<data home>/evermind/imports.json`: the same chat again
answers `409 evermind_import_duplicate`, a later export of it adds only the rows
an earlier import did not (`skipped_duplicate`), and **Clear memory** forgets the
record with the tree. The dry run also answers `summary_calls`, an estimate of the
summary calls the import costs (each summary taken at its longest), which the
confirm shows. The route also refuses while Evermind is off (`evermind_off`) and while its
turn runs (`evermind_busy`). The new leaves are summarized under the summarizer's
usual limit (`MAX_PARALLEL_SUMMARIES` calls at once); a message that fits a line
(`NODE_BYTES`) needs no call. To undo an import, **Clear memory** (it clears the
whole tree); export the memory first to keep a copy.

