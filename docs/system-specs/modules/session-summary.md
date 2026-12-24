# Session Summary

## Overview

The session summary is an intent-level description of a chat session, generated
after a turn completes and rendered in the chat right panel; a chat the person
returns to on a current summary also shows its newest live intent as one row at
the end of the transcript ([the "Where you left off" row](#the-where-you-left-off-row)). Its purpose is
narrow: make **re-entering** a session cheap. A person who kicked off work, got
pulled away, and came back needs three things — why they asked for this, what
happened, and what to do next — without re-reading the transcript.

The organizing unit is an **intent**: a goal the person pursued, which can span
many turns. It is not a per-turn log and not a diff. A session where the person
pivoted produces several intents.

Off by default. Generating a summary spends tokens on a turn the user did not ask
to pay for, so the whole subsystem is inert until `session_summary.enabled`.

| Concern | Module |
|---|---|
| Config section and its clamps | `config/memory_sections.py` (`SessionSummaryConfig`; built by `config/section_builders.py`) |
| Transcript extraction, payload shaping | `session_summary.py` |
| Turn-end generation, the prompt | `dashboard/chat_summary.py` |
| Sidecar cache | `history_summaries.py` (bound on `ConversationLog`) |
| Read endpoint | `dashboard/chat_api/slot_summary.py` (`api_chat_slot_summary`) |

## Storage: a sidecar, never the transcript

Summaries live in `~/.kiro/crew/sessions/.intents/<safe_key>.json`, keyed by the
session's **transcript** key, with the payload shape below plus the `sig` and
`gen` fields that together identify the content it describes, the
`transcript_created_at` field that names the transcript it was cut from, and the
`archive` field that names the archive segments its read began with.

```json
{"sig": 1760000000.5, "gen": 3, "generated_at": 1760000123.1, "user_turns": 7,
 "last_activity": "2026-08-10T10:00:00+00:00",
 "transcript_created_at": "2026-08-10T09:00:00+00:00", "archive": [],
 "intents": [ … ], "constraints": [ … ]}
```

`transcript_created_at` is the transcript's metadata `created_at` at the write
(`thread_transcript_identity`). Session Storage's reclaim leaves this sidecar in
place and a key can be used again (a Bot's DM chat is `dashboard:member-<slug>`),
so a payload whose recorded identity differs from the current transcript's reads
as no summary, never as a stale one; so does one that carries the field (`null`
included) when no transcript is on disk (a chat opened again and not saved yet).
A missing identity on either side compares as `""`, so a `null` payload is not
served to a recreated chat after its first save either. A sidecar without the
field keeps the `sig` + `gen` contract alone.

`archive` is `intent_archive_term`: the names of the `rotate` archive segments of the
transcript's chain (`rotated_segment_paths`, less those whose header names another
reason, rows a rewind or Regenerate discarded and no summary reads), listed before the
rows are read. A rotated chat's summary is cut from those segments' rows too, and
archive retention removes a segment without moving the live file's mtime or the
generation, so a payload whose list differs from the segments on disk now reads as
stale. An empty list, or a sidecar without the field, adds nothing to the check: a
rotation of the key moves its generation, and a removal cannot change a list that is
already empty.

Three properties of this arrangement are load-bearing:

**The transcript is never rewritten.** A summary write touches only the sidecar.
The session JSONL's mtime is the cache-validity signature for *every* derived
artifact and the sort key for `list_sessions`, so a write that advanced it would
invalidate unrelated caches and reorder the user's session list. Housekeeping
rewrites (title edits, consolidation, rotation) deliberately restore the previous
mtime for the same reason — see `history.md`. `test_session_summary_storage.py`
pins that writing and reading a summary leaves the transcript's bytes and mtime
untouched.

**Identity is `sig` + `gen`, plus `transcript_created_at` for the intent
sidecar, and freshness requires `sig` and `gen` to match (and, for an intent
payload cut from archived rows, `archive`).** A payload with
another `transcript_created_at` is not stale but absent: a recreated chat
restarts at generation 0 and can share the mtime tick. `sig` is the session
file's mtime: any real append advances it, so it catches the ordinary case for
one `stat`, with no content comparison. `gen` is
`rotation_generation` — the transcript's content-identity counter.

The second half is not redundant, because the first half has a blind spot the
paragraph above creates. Housekeeping that CHANGES the messages — a rotation,
the dashboard rewrite save (regenerate / rewind / fork), a channel transcript
merge — deliberately restores the previous mtime so it does not reorder
`list_sessions`. Against mtime alone those rewrites are invisible, and a summary
describing the pre-rewrite conversation stayed valid indefinitely: unlike the
in-process caches, a sidecar is a FILE, so the staleness survived a restart. All
of them advance the content generation, which is what `gen` reads.

Metadata-only rewrites do NOT invalidate. `mark_consolidated` rewrites the
metadata line and never touches a message, so it moves neither signal — an
LLM-generated summary is not discarded for bookkeeping that did not change what
it describes.

**The pass flushes the slot before it captures `sig`.** `_ChatSlot.append` marks a
slot dirty and leaves the disk write to the 5s `_flush_loop`, and this pass is
dispatched from `_finish_queue_cycle` in the same synchronous block that appended
the turn's final assistant message. So at dispatch the transcript is always
missing the very turn being summarised, and a signature taken then is invalidated
the moment the loop fires — mid-model-call, since that call takes seconds. Every
write was refused, on every turn, and the "don't advance the turn mark, the next
turn retries" recovery could not converge because each turn reproduces it.
`state.flush_slot_now(slot)` lands the pending write first, so the signature
stamps the transcript the summary actually describes.

Clearing the dirty bit is part of that, not incidental: a flush that wrote the
bytes but left the slot dirty would be re-saved by the loop moments later, moving
the mtime again. `flush_slot_now` is shared with `_flush_dirty_slots` so the
generation-compare bookkeeping that makes the clear safe lives in one place.

**It is a different file from the one-line summary.** `.summaries/<key>.json`
holds the on-demand one-line description shown in the sessions list, written by
`set_cached_summary`, which overwrites the whole file. It carries only the
`sig` + `gen` identity and is validated the same way — the blind spot above is
a property of the transcript, not of either consumer. The two artifacts have
independent writers and independent triggers, so sharing a file would have them
clobbering each other — exactly the read-modify-write race the sidecar design
exists to avoid.

Both sidecars are reaped by `delete_session`, which is contractually a permanent
removal: a deleted session must leave no orphaned model-generated text on disk.
Their user-facing reads validate the transcript's derivation policy through
`ConversationLog.derivation_hold` while holding the transcript lock; the intent
panel's GET, the POST's read-back and the `session_summary` MCP tool's
`GET /api/session-control/summary` share one helper
(`chat_summary.read_cached_intent_summary`), so a `.intents`
file left by the key's earlier persistent life is never served bare to a slot that
is now restricted. Each writer revalidates through
`ConversationLog.publication_hold` immediately after the model call and keeps that
hold through the sidecar write. A lock timeout maps to `TranscriptBusy` and follows
the existing empty/refused result on both READ and PUBLISH: the publish-time
privacy verdict could not be obtained, so `_summarize_one` discards the generated
one-line summary as well as skipping its sidecar write; the intent generator,
which returns no text to a requester, likewise reports the pass as not published.
The `TranscriptBusy` and `TranscriptWithheld` refusal arms therefore both return an
empty summary and differ only in their diagnostic log text. No transcript lock
spans model latency.

**The write is guarded against resurrecting a delete.** Generation holds no lock
while the model call is in flight (it can take tens of seconds), so a permanent
`delete_session` can complete in that window — removing the transcript and both
sidecars. `set_cached_intent_summary` therefore takes `_locked(key)` and writes
only if the transcript still exists with the exact signature the generation
started from; otherwise it refuses (returns `False`) and the generator discards
the payload without pushing a WS update or advancing its turn mark. The same
check drops a summary a mid-generation append has already made stale, rather
than storing it as the latest word. `_summarize_one` makes the same signature
check inside its `publication_hold` before `set_cached_summary`: a transcript
deleted during the model call gets no sidecar and an empty summary, so the
caller falls back to the title; a changed one gets its summary back uncached.

**Every part of the identity is snapshotted by the CALLER, before the model
call.** The generation, and for the intent sidecar the transcript identity (`""`
when it has none), are captured next to `sig`, never read at write time (a chat
recreated mid-generation never gets the old chat's summary), for the same reason
the guard above exists: a content rewrite landing mid-generation preserves the
mtime while advancing the generation, so reading it at write time
would stamp the NEW content's identity onto the OLD summary and bless it as
fresh — and with the mtime preserved, nothing downstream could ever catch it.
`set_cached_intent_summary` refuses a payload whose generation moved, exactly as
it refuses one whose mtime moved, and one whose `archive` list moved since the
pass listed it before the read; `set_cached_summary` records the snapshot, so
the entry it writes is already invalid on the next read. This mirrors
`mark_consolidated`, which likewise takes the generation its caller snapshotted
rather than sampling it after the slow call.

### Keyed on the transcript key, not the slot key

The cache is keyed by `slot_history_key(slot)`. That differs from `slot.key` for a
channel-born slot the dashboard could not bind, and keying on the slot key would
stat a file no read path addresses — the summary would be written to a phantom
transcript and the panel would never find it. Generator and endpoint resolve the
same key for this reason.

## Payload shape

Each intent carries:

| Field | Meaning |
|---|---|
| `title` | The goal, short, in the person's terms |
| `ranges` | **List** of `[first_user_turn, last_user_turn]` pairs |
| `status` | `active` \| `completed` \| `abandoned` — about the work |
| `verified` | `true` \| `false` \| `null` — about the result, independent of status |
| `state` | Derived single word the panel renders |
| `last_touched_turn` | Highest turn in `ranges`; the panel's sort key |
| `origin_turn` | The turn that triggered this intent, or `null` |
| `initial_intent` | Why the work started |
| `progress` | A runbook of what is true now, not a history |
| `next_steps` | List of `{what, why, expect}` objects — the summarizer's inferences |

**`ranges` is a list, and ranges may overlap.** An intent can go dormant and
resume days later, and one intent can sit inside another's span (a question asked
mid-intent whose answer becomes part of the work). A single interval cannot
express either, and forcing them apart would misdescribe the session.

**Status has two axes because they disagree in the cases that matter.** Work whose
discussion ended while the goal was never reached — diagnosed but never fixed,
merged but never run — is exactly what a person forgets. `status: completed` with
`verified: false` says that; one field cannot. `derive_state()` collapses the two
into the single word the panel shows, so both surfaces agree by construction:

| status | verified | state |
|---|---|---|
| `abandoned` | any | `dropped` |
| `completed` | `false` | `needs-you` |
| `completed` | `true` / `null` | `done` |
| `active` | any | `in-progress` |

`constraints` is session-level, not per-intent: recurring operational facts about
how this project has to be run (a required build flag, a step that must follow a
change, a name the user corrected). The `max_constraints` safety ceiling defaults
to 50; a long list stops being read. Durable cross-session preferences belong in
**lessons**, not here; this field is scoped to the session's project.

## Extraction: what the model actually reads

`extract_turns()` reduces raw transcript records to a bounded input:

- **`role`, `content` and `ts`; `meta` only to skip a whole row.** Every other field is ignored, notably the `meta`
  blob on assistant rows — in one real 15.6 MB session, message content totalled
  602 KB and `meta` was the other 14.65 MB. Ignoring it rather than excerpting it
  is the single largest saving available. `meta` is read only to drop a whole
  row: a warm task brief, a steered wake (below), or a steer marked `steerState: superseded` whose
  `supersededBy` successor is in the same list (the chat's own rule, kept in
  `superseded_steer_rows` and read by the Crew API's chat items too), here and
  in the user-turn count. That steer's turn ended before reading it, so the text
  ran as its own turn under the successor row; reading both would count one
  message twice and call the turn that ran it a resend.
- **Tool and error rows are dropped.** The assistant has already distilled them.
- **A sub-agent report and a wake are read as automation.** A `subagent` row or a
  monitor or AutoNudge `nudge` row opens a turn the assistant answers, so it is read
  in place and marked automation, as a `[subagent completion event]` user row is; it
  never counts as a user turn. One steered into a running turn (`meta.steer`) opened
  none and is dropped.
- **User messages capped at 4 000 characters (head kept), assistant messages
  excerpted** head-and-tail at `assistant_excerpt_chars` (default 400). A cut user
  message is labelled `[first N characters of a longer message]`, as a cut
  assistant one is `ASSISTANT [excerpt]`. Intent lives in the user's messages,
  which are small; progress lives in the assistant's, which are not.

Measured against three real sessions, this reads roughly 1% of a transcript's
bytes.

`render_bounded_input()` then caps the transcript part of the prompt at
`_MAX_INPUT_CHARS` (40 000); the fixed instructions come on top. A session under it renders unchanged. Over it, the input keeps the turns
through the first `_KEEP_FIRST_TURNS` (3) user turns while they fit in half the
budget, then as many of the newest turns as fit. One
`[... user turns A-B omitted ...]` line stands in for the middle, naming the user
turn numbers it dropped. Any single turn is cut again to its head and tail, about a
quarter of the budget, so a very large `assistant_excerpt_chars` is not honoured
there. A user turn, already capped at 4 000 characters, is kept whole or dropped. The trade is
deliberate: the opening goals and the current state usually stay in view, and an
intent that lived only in the dropped middle can fall out of a regenerated
summary.

### Mechanically detectable traps live here

Two transcript shapes reliably produce a wrong summary and are both detectable
without judgement, so they are labelled in extraction rather than left to the
prompt:

- **Automation posting under `role: "user"`** — cron notifications, subagent
  completion events, auto-nudge cycles, structured monitor and work-ledger wakes,
  tool refusals and stalls, `[system]` rows,
  the turn the gateway runs when a workflow finishes, restored webhook context.
  These are flagged `injected`, excluded from the user-turn count, and rendered
  as `[automation, not the user]`. Counting one invents a goal the person never
  had.
- **A verbatim resend** of the previous user message is marked `repeat_of`. The
  whole message is compared, not its capped head. A
  resend looks identical to insistence, and reading it as insistence produces
  "the user asked repeatedly, so it was ignored" for a request that already
  succeeded.

An oversized user paste (a stack trace, a log dump) is capped so one paste cannot
crowd out the session. Its label says it was cut, so the model does not read the
kept head as the whole request.

## Generation

Dispatched from `_finish_queue_cycle` in `dashboard/chat_turn/queue_cycle.py` — the post-turn
hub, alongside auto-titling — as a background task, for a cycle in which a turn
reached a provider (learn-cron-dashboard.md, "Every turn exit runs the turn's
tail"); a cycle of local commands has nothing to summarize. Not from `hooks.py`: the
`Stop` hook event is script/config-driven, and shipped behavior does not belong on
a user-extension seam.

`_should_summarize()` returns a **skip reason string** rather than a boolean, so a
declined pass is auditable in logs; a feature that silently declines to run is
indistinguishable from one that is broken.

| Reason | Cause |
|---|---|
| `disabled` | The flag is off — the common case, and it costs nothing |
| `in_flight` | A pass for this slot is already running. The marker is taken **before the first await**, so two concurrent callers cannot both reach the model call — on-demand generation made that reachable from two clients at once. A turn-end pass skipped this way is owed, not dropped: the running pass read the transcript before that turn landed, so when it ends it runs that pass as the turn would have (`slot._summary_pass_owed`, in memory only): the config is read again and every gate applies. A Generate click whose model call a turn ends inside answers after that pass |
| `running` | A turn is in flight (`slot.running`). Consulted directly rather than inferred from the stop reason, because the marker is cleared at turn start: an empty `_last_stop_reason` means BOTH "idle session restored in a later process" and "streaming right now". **Holds under `force`** |
| `memory_mode` | Incognito or temporary: no derived artifact from this conversation (mirrors `history.INCOGNITO_MEMORY_MODES` — the transcript is kept for the user's own History, and a summary is exactly the kind of model-produced artifact the mode withholds). Checked on the live slot AND on the on-disk line (`ConversationLog.derive_messages_chained_full_with_keys` validates the line and reads the rows under one lock hold, failing closed on an unreadable line), because the rows come from disk and the file can be stricter than the slot that kept it in memory. The panel read applies the same two gates while holding the transcript lock across its `.intents` sidecar read, so a summary cached before a same-key restricted recreation is not served. The sidecar is retained rather than deleted: a later persistent holder may legitimately reuse it if its transcript signature still matches and the transcript is the one it was cut from. |
| `stop_reason:<r>` | The turn did not cleanly end |
| `too_few_turns` | Below `min_user_turns` |
| `cadence` | Fewer than `regenerate_after_turns` since the last pass |
| `unopened worker` | Runtime Fabric only (`edition_locks.runtime_fabric_on`; off, no slot is an unopened worker and every `quiet_workers` entry point is a no-op). The slot is bound to a work item (its `work_ledger` binding file exists) and no person's dashboard has focused it (`dashboard/quiet_workers.py`). Checked after the gates above, off the loop, and never under `force`. The first owner `slot_focused` frame that finds such a slot built (`slot_retention.note_foreground` → `quiet_workers.note_person_opened`; a focus before the open-tab restore built it tells only the consolidator) runs the pass it skipped, so the person sees a summary with the rest of the chat. "Opened" is held in memory, so after a restart the worker is quiet again until it is opened again |

**Only a clean `end_turn` qualifies — and the marker is fail-closed.** Timeout,
cancel-unacked, tool-stall and stale-recover all describe a turn that was cut
short; summarizing one would present interrupted work as concluded. Because
`_finish_queue_cycle` does not receive the stop reason, it is recorded on the slot
at `EVENT_COMPLETE` (`slot._last_stop_reason`) — and **cleared at turn start**, so
a turn that dies before `EVENT_COMPLETE` (ACP crash, auth expiry, transport drop)
leaves an empty marker rather than the previous turn's stale `end_turn`. The gate
requires the marker to equal `end_turn` exactly; empty means "this turn never
finished" and skips as `stop_reason:missing`.

**Input is the full on-disk transcript, not `slot.messages`.** A restored slot
keeps only the most recent 500 messages in memory (`chat_persistence` caps the
restore), so summarizing the in-memory tail of a long session would regenerate
from a truncated view and overwrite the sidecar — earlier intents would silently
vanish from the panel. The generator reads `derive_messages_chained_full_with_keys()`
and runs `extract_turns` off the event loop, each chain member's size-rotated archive
head first: past the rotation size the live file keeps only its newest lines, and that
tail alone would drop the first turns the same way. The cheap slot-level gates
(disabled, unclean stop) run first so the common skip cases cost no disk IO, the
cadence counts the live rows' user turns (`derive_messages_chained()`, as the turn
mark does) so a pass it skips reads no archive, and `extract_turns` plus
`render_bounded_input` bound what the model reads. A summary of archived turns alone
leaves a mark of 0, the value of no mark; the cadence tells the two apart by that
summary's sidecar (an `archive` list, cut in the current generation).

**An unchanged transcript costs no model call.** Before any model call the pass checks
the sidecar; a valid signature means the stored summary is already exactly right.
This is what makes the summary stable rather than a live feed — a property of the
cache, not something the UI has to enforce.

The model comes from `AgentConfig.resolve_model("background")`; the role never
inherits `agent.model`, so unattended summarization cannot ride the interactive
flagship. Every failure path is swallowed and logged: a lost summary must never
surface as a failed turn, and the previous cached summary stays valid.

The summary text follows the **workspace UI language** (`dashboard.language`)
rather than the transcript's. `_generate_locked` hands `context.ui_language_tag(cfg)`
to `_build_prompt`, which fills the prompt's `{language}` slot just before the
transcript; an unset language, or a tag that names no shipped catalog, fills it with
nothing and leaves the prompt byte-identical. The slot is filled by `str.replace` on
the constant alone, before the transcript is appended, so a transcript that quotes
`{language}` cannot restate it. The JSON keys and the `status` values stay as the
prompt spells them, because `normalize_payload` reads them. A summary already cached
for the current transcript keeps the language it was written in until the transcript
changes. `TestPromptFollowsTheUiLanguage` in `test_session_summary_generate.py` pins
the slot.

On success, `push_session_summary()` broadcasts `{"_type": "session_summary"}` so
the panel invalidates immediately rather than polling.

`_broadcast` must carry a **typed** WS branch for it — `{"type":
"session_summary", "data": {"key": ...}}`. This is not cosmetic: the generic
`notification` fallback rewrites the envelope as `{"type": "notification"}`, and
because the client dispatches on the outer `type`, its `case 'session_summary'`
would never match. The panel would then never invalidate — and since it
deliberately does not poll, a missed broadcast is not a late update but no update
at all until the user reloads. The fallback also dispatches the payload as a
Notification, adding a `ts`-less entry to the bell feed.
`test_session_summary_api.py::TestSessionSummaryBroadcast` pins the envelope.

The client closes the same gap on its other edge: the socket's reconnect
catch-up (`website/src/hooks/websocket/reconnectCatchUp.ts`, through
`refreshServerStateAfterReconnect` in `website/src/hooks/websocket/serverState.ts`)
invalidates `['session-summary']` wholesale, because a summary
regenerated while the socket was down pushed a frame nobody received, and a
non-polling panel would otherwise keep showing the stale one until the tab
remounted. `useWebSocket.sessionSummary.test.ts` covers both the live frame and
the reconnect.

### The prompt's trap list is tested

The judgement traps cannot be detected in code, so the prompt names each one, and
`test_session_summary_generate.py` asserts the prompt still mentions them. A later
trim of the prompt fails a test instead of quietly degrading every summary:
retractions supersede the claim they retract; option lines are offers that were
mostly declined, not requests; merged is not verified; a feasibility question is
not a work order; facts go stale inside one session; a compaction is not a topic
boundary; the session title describes only its beginning.

The prompt also ranks the boundary signals: commits and merges punctuate a session
more reliably than any phrasing, timestamps separate a daily routine from a failed
retry, and a user correction is the highest-value signal per character in the file.

## Endpoint

With the dashboard preview flag on, the Sessions three-dot menu also opens `/session-dashboards`: a read-only
summary gallery alongside each session's model-authored Dynamic Dashboards.
The gallery cards the sessions that have a CARD to show, by `canCarryCard` — not
private, not remote, no session-tree `parent` — which is the same predicate
`SessionStatusFrame` fetches on, so the list and the frame cannot disagree about who
has a board. That is deliberately NOT the root test: `GET .../dashboard-card` has no
root test, so a session another session DISPATCHED still owns a derived board and the
route serves it, and this gallery is that board's only mount. What a non-root session
does not own is the dashboard PACKAGE (`GET .../dashboard`, 404 `not_root_session`,
and the side panel's Overview), so the page's own wording names what an entry carries
— a saved summary and a status card — rather than promising each session a dashboard
of its own.
Sessions the gallery withholds are SAID, not silently dropped: a muted line under the
list counts them (`commandCenter.cards_withheld`), and when the open sessions have no
card between them the empty state says that (`commandCenter.no_cards`) rather than "No
sessions", which would tell someone with open sessions that their sessions were gone.
"No sessions" is kept for the one case where it is true, no open session at all.
A centralized Needs you inbox precedes the gallery, including on phones. It covers
every open session, carded or not: an adopted worker's question is answered here,
and the search and Needs you filter reach those items. Each
native question or approval has one control there, labeled with its human
session name and current task context when available; session cards do not
duplicate those controls. Search filters both sections, but the summary page
limit never hides pending decisions. The view shares `['session-summary', slot]` with the chat
panel and its websocket invalidation. Only visible cards read summaries (a window of 12,
moved with explicit Previous sessions / Next sessions buttons); opening, filtering, or refreshing this
page never calls the generation POST. Disabled, missing, stale, and failed
summary reads remain distinct. Filtering hides inbox items rather than unmounting
their unsent answer drafts. Hidden model-authored iframe documents are unloaded;
the current page mounts at most 12 session cards. This view does not change summary
generation, privacy, or ownership policy. Automatic HTML status cards are a
separate opt-in (`dashboard.dynamic_dashboard_cards`), updated from session
events under their own budget, not by this summary GET or its refresh interval.
See [automatic session cards](learn-cron-dashboard.md#automatic-session-status-cards).

```
GET /api/chat/slots/{slot}/summary
```

Read-only, and deliberately so: it never triggers generation. A panel that
generated on open would spend tokens on every look and reward refreshing — the
behavior the feature exists to remove.

| Response | Meaning |
|---|---|
| `200` | `{enabled, stale, intents, constraints, generated_at, user_turns, last_activity, generate_state}` |
| `200` with `enabled: false` | Feature off; the panel explains itself rather than erroring |
| `404` `{"code": "slot_not_found"}` | Unknown slot, or a slot the calling app does not own |

While `enabled` is false the panel's `+`-menu row is **hidden** as well
(`newMenuSections` in `SidePanelAddMenu.tsx`), because the feature is turned on from
Settings → Chat (`session_summary.enabled`), not from the panel, so offering the
row would only lead to a panel saying the feature is off. `SidePanel` reads the flag from this same
endpoint under the same react-query key the tab uses, so it is one cheap
read-only request per slot that doubles as the tab's prefetch, and it fails OPEN
so a slow response can never hide a feature that is enabled.

With Pin Summary in Side Panel (`dashboard.side_panel_pin_summary`) on, Summary is
the first pinned tab instead, ahead of Changes, Artifacts and Files
(`pages/chat/usePinnedViews.ts`), and the `+` menu leaves its row out. The pin reads
the same flag strictly: Summary is pinned only once a read says on, since a chip
pinned on an unknown flag would come down again when the read says off. Until a
chat's read answers, the strip keeps the pinned block it has. A plain show of the
panel lands on Summary once per show, after a read that says on; a panel opened for
something specific, like a file chip, keeps that item (`takePlainPanelShow` in
`hooks/usePanelTabs.ts`). After that landing, an automatic discovery open creates or
updates its Git, Changes or Issues tab without moving focus while pinned Summary
remains active. Before the landing, after another tab is chosen, with Pin Summary
off, and for every explicit open, the opened tab takes focus as before. A host that
withholds Summary, such as the Members page, never pins it.

### `POST /api/chat/slots/{slot}/summary` — generate on request

Same path, different verb, because **reading must stay free of side effects**: the
GET runs on every panel mount, and a query flag that could spend tokens on a read
would make opening the panel a purchase. This route exists because the turn-end
trigger alone leaves every session that predates the feature — or that has not been
touched since it was switched on — permanently empty, with nothing a person can do
about it from the panel.

Explicit consent is the whole justification for the spend, so there is **no batch
form**: one request summarizes one session.

| Response | Meaning |
|---|---|
| `200` | The GET's body, once a summary exists |
| `409` `summary_disabled` / `summary_in_flight` / `summary_turn_running` / `summary_unavailable` | No summary could be produced; the code says which, so the panel can distinguish "wait" from "refused" |
| `404` `{"code": "slot_not_found"}` | Unknown slot, or a slot the calling app does not own |

A forced pass lifts **exactly two** gates — `stop_reason` and `cadence` — because
those bound spending nobody asked for, and an explicit click already carries the
consent they stand in for. `disabled`, `in_flight`, `memory_mode`, `running` and
`too_few_turns` all still hold, and the cache check is not skipped, so a second
click cannot buy an identical answer. The handler answers from a **read-back** of
the sidecar rather than the pass's return value (a forced pass returns `False` both
for "produced nothing" and "already current"), and that read-back is the GET's own
gated read: a pass skipped for `memory_mode` is answered `409 summary_unavailable`,
never with a `.intents` sidecar the key wrote in an earlier persistent life.

`generate_state` on the GET tells the panel which affordance to offer:
`ready` / `too_few_turns` / `private` / `unavailable`. `private` is an incognito or
temporary session: the panel says such chats are not summarized, and offers no
button and asks for no message. It is decided before `unavailable`'s pass already
running. `too_few_turns` is claimed only when the
whole session holds fewer user turns than the minimum, with one exception named
below: the slot's in-memory window has no older live rows, and for a chat with
archived rows, which a restored window does not hold, the count is the generator's:
its transcript read through the derivation seam, joined with the window's rows it
does not hold yet as slot detail joins them (`_append_unflushed_tail`, the window
taken on the loop after the read; the generator's flush writes those rows before
its read), and with the window's rows that were not below the save's boundary
(`_disk_window_len`) before the read and that this join did not keep, since it can
take one for another writer's row with the same text and the save still writes it,
so rows an open window kept through the rotation, a chained window's earlier
members and rows a crashed rotation left in both files count once and a steer
superseded across the archive seam is hidden (off the loop, from the archive cache
slot detail reads, and only for a window that would otherwise claim too few). While
a rewind or regeneration waits for its save, the transcript still holds the rows
that save drops, and a save or a rewind under way during the read can leave a row
in both lists, so the count can run high and the POST's count decides. The one
exception runs low: a row the join takes for another writer's row is missed when it
sits below a boundary that a mid-stream flush left ahead of the window. On that
read, a line the seam withholds answers `private`, as the slot's own incognito
mode does, and a transcript it could not lock, or an archive that cannot be read,
answers `ready` and leaves the decision to the POST; a window that holds
the minimum answers `ready` with no read. It is decided server-side so the frontend
never re-implements the turn threshold, and it is **optional** in the payload so a
dashboard talking to an older gateway degrades to the read-only behaviour instead of
rendering a button the backend cannot serve. A turn in flight is deliberately NOT one
of its values: the field is only refreshed when a summary is *written*, so a mid-turn
verdict would arrive stale and stick when a turn ends without producing one. The
panel derives that state from its own live per-slot turn signal and disables the
button; the server stays authoritative via the `summary_turn_running` 409.

**Publishing requires the session to be quiescent, checked on both sides.** The
signature comparison in `set_cached_intent_summary` covers DISK (any append moves the
mtime, a `rotate` segment added to or removed from the archive since the pass listed it
moves `archive`, and the write is refused). It cannot see MEMORY: a turn that starts during the
model call and has not reached the 5s flush leaves the mtime untouched, so the write
would be accepted and broadcast a summary omitting that turn as *current*. So
`running` and `_dirty` are re-read immediately before the write. Together the three
answer one question — is the transcript I summarized still the whole session?

`stale: true` means a summary exists but the transcript has moved on. The stored
payload is still returned: an empty panel reads as "this is broken" while a stale
one reads as "not regenerated yet", which is the truth. A payload cut from another
transcript under the same key is not returned. `read_intent_summary()` is
the non-strict accessor for this; `get_cached_intent_summary()` is the strict one
the generator uses.

The flag gates the READ as well as the write. Turning the feature off has to stop
serving summaries, not merely stop producing them — otherwise a sidecar written
during an earlier opt-in keeps being returned after opt-out, which is the opposite
of what the switch promises.

Reads are subject to App Kit §5.2 ownership isolation (mirroring
`api_chat_slot_delete`): a summary is derived conversation content, so a slot
merely existing must not make it readable. An app token may read only slots that
app created, never an unscoped slot; a dashboard user (explicit empty
`request["app"]`) is unaffected. A denied read answers `404`, not `403`, so a
foreign slot is indistinguishable from a missing one (anti-enumeration, CWE-204);
the true reason is recorded via SEL.

## The "Where you left off" row

When a person returns to a chat on the main chat page, the end of its transcript
shows the summary's newest live intent as one notice row, `Where you left off:
<title>. <progress>`, with a **Dismiss** link after it
(`pages/chat/WhereYouLeftOffRow.tsx`). The text is
`pickRecap` (`types/sessionSummary.ts`), the recap the sidebar's
needs-me card shows: the intent that is not `dropped` with the highest
`last_touched_turn`, its title and its `progress` lines.

The row is one more reader of `GET /api/chat/slots/{slot}/summary`, under the
`['session-summary', slot]` key the panel uses. It adds no generation path, no
model call and no transcript row, and it never sends the POST. `ChatTranscriptView`
mounts it once per opened chat (`key={slot}`), after the history has loaded, and
never in an embedded or popped-out chat or a split pane.

While `session_summary.enabled` is off, or the shared `['kirocrewConfig']` read
has not answered yet, the row sends no read, keeps no leave time and draws
nothing, so a person without summaries sees no change. The side panel still
reads the summary then, and a failure of that read draws nothing here either.

An open is a return when this browser has no record of the chat leaving the
screen, when the chat left at least 30 minutes ago (`AWAY_MS`, the away time the
"Since you left" brief uses by default), or when the summary's `generated_at` is
later than that leave and no later than the open. A summary written during the
visit, which the `session_summary` event refetches, describes what the person
has just seen. The row records the leave when the chat leaves the screen:
a switch to another chat, a move to another page, and the page hiding, which also
covers a browser reload or a closed tab. `ChatTranscriptView` also unmounts the
row while the open chat reloads in place: the chat page re-fetches it when the
person comes back from another page, and a click on the open chat does the same.
The chat stays on screen then, so that records no leave, unless the visit has
already moved on, which keeps the row gone after the remount. The gateway's `last_read_ts` cannot stand in for it: it is the newest
row the person read, not when they were there, so a chat left a moment ago and
one left a day ago look the same when no row has landed since.

| The row shows only while | Why |
|---|---|
| `enabled` is true and an intent that is not `dropped` has text | A chat with no summary shows nothing new |
| `stale` is false | The row says where the chat stands. A stale summary describes an earlier point, and the panel still shows it with its freshness line |
| the read this open started has succeeded (`isFetchedAfterMount`, no error) | A summary cached before the chat opened can be stale by now, and a failed read keeps that copy |
| the open is a return | A reopen soon after leaving repeats what the person has just seen |
| the person has not dismissed this summary in this chat | **Dismiss** keeps the summary's `generated_at`, and only a later summary shows again |
| the chat was not busy when it opened (no turn running, no catch-up brief being prepared), has not been busy since, and its newest row is the one it opened on | The person then reads the new part itself. Loading older rows does not count, because it leaves the newest row in place |

When the read this open started fails on an open where the row would show, one
inline error notice, `Could not load where you left off.`, takes the row's place,
with the agent hand-off, and never shows cached recap text. The hand-off is safe
here: the composer's draft is kept per chat, and an in-chat hand-off opens a fresh
chat without leaving the page. A quick reopen whose read fails shows nothing, and
so does a failed read when the copy cached before the open says summaries are off,
the same fail-open read of the flag `SidePanel` makes. When the browser refuses to
save a dismissal, the row stays and an inline error says so, with no hand-off: the
browser just refused a storage write, and the composer's draft is kept in that
same storage.

The leave time and the dismissed summary live in per-chat browser keys
(`mc-left-off-at:` and `mc-left-off-dismissed:`, `pages/chat/whereYouLeftOff.ts`).
Each ends in the slot key, so `utils/storageGc.ts` sweeps it with the chat's other
per-chat entries.

Once the last condition fails, the row is gone for the rest of the visit, and the
next open reads the summary again.

## Redaction

The payload is model output derived from transcript text, so anything the user
pasted into the conversation — a token, a key, a beacon URL — can be reproduced
inside it. `normalize_payload()` therefore runs the whole payload through the
canonical `security.redact` composition (exfiltration-URL then credential
redaction) before it is returned, recursively: the payload nests (intents → next_steps → strings) and a
top-level-only pass would leave every field the panel actually renders unredacted.

Redaction sits in normalization rather than at the write site so that every path
into the sidecar is covered by construction, and at write time rather than render
time because the sidecar is durable — a secret written once would be served on
every subsequent open.

## Configuration

`session_summary` in `config.json`. All knobs exist so cost can be reduced without
losing the feature.

| Key | Default | Purpose |
|---|---|---|
| `enabled` | `false` | Top-level switch; the subsystem is inert while off |
| `min_user_turns` | `2` | A one-exchange session has no intent structure |
| `regenerate_after_turns` | `1` | Turns between rebuilds; raise to trade freshness for tokens |
| `max_intents` | `50` | Safety ceiling, not a display limit; the oldest-touched tail is dropped from the record before the write |
| `max_constraints` | `50` | Safety ceiling on project notes; `0` suppresses the section |
| `assistant_excerpt_chars` | `400` | Head/tail kept per assistant message |

Out-of-range values are clamped with a warning rather than raising, and a
malformed section degrades to defaults, so a hand-edited `config.json` cannot
prevent the gateway from starting.

## Scope

**The boundary is the turn loop, not the surface.** `_should_summarize` contains
no check on where a message came from — it gates on `enabled`, an in-flight pass,
incognito mode, liveness, a clean `end_turn`, the turn count and the cadence, and
nothing else. Coverage is decided instead by *where the generator is called from*:
the automatic pass has exactly one dispatch site, `_finish_queue_cycle` at the
tail of a `_ChatSlot` turn in `dashboard/chat_turn/queue_cycle.py`, plus the explicit
on-demand route in `dashboard/chat_api/slot_summary.py`. Only a turn that ran through
`_run_chat` on a slot reaches the automatic pass — and reaching it is not the same
as producing a summary, because the gates above still apply. The on-demand route
is the one path that produces a summary with no turn at all.

So the excluded set is every surface that owns its own turn loop, and it is wider
than "not the dashboard":

| Surface | Where its turn is driven instead |
|---|---|
| Slack | `slack/handler_runtime/turn.py` (native ACP loop, run by `slack/handler.py`) or `messaging/driver.py` (`TurnDriver`) |
| Discord, Telegram, Teams, Webex, WeCom, WeChat | `messaging/driver.py` (`TurnDriver`), one shared loop |
| Task runner | `task_executor.py`, streaming an ACP client directly |
| Cron wake | `slack/gateway_runtime/cron_turn.py`, `cron_turn_sequence.py` and `cron_delivery.py`; the result is *appended* into a `cron-<id>` slot by `dashboard/cron_inject.py` — a bare append with no turn lifecycle |
| Agent webhooks | `dashboard/handlers/hooks.py` |
| Workflow phase calls | `workflows/agent_exec.py` |
| Subagents | `subagent.py` — never a `_ChatSlot` at all, so a `.intents` sidecar is not reachable |
| `kirocrew chat` | `cli_chat.py`, straight onto the provider |

Two corollaries the "dashboard only" shorthand gets wrong in both directions.
The OpenAI-compatible endpoint (`dashboard/openai_compat.py`) calls `_run_chat` on
a real slot, so it **does** summarize — a single-shot ephemeral request still
stops at `min_user_turns`, but a caller reusing an `id` does not. And the
initiator is not the boundary: a Slack thread explicitly linked to a slot, an
auto-nudge cycle **on a dashboard slot** (a nudge on a channel key uses a separate
fire path and does not), a cron delivering with `session="origin"`, a workflow's
post-run auto-turn, and the task runner's review handoff to chat all cross into
`_run_chat`, and so reach the automatic pass on the dashboard session they drive —
never on themselves, and still subject to every gate above.

Excluding the channels is deliberate, and enforced rather than incidental:
`DashboardState` refuses to index a channel-born session's self-referential
`slack_thread_ts`, because binding it would make inbound Slack resolve to a
"linked" slot and silently change the execution engine and approval semantics of
all Slack traffic.

Widening coverage is therefore not a matter of threading the config flag to more
call sites — the flag is already global, and every excluded surface skips the
generator by never reaching its dispatch site. It needs either a turn-end dispatch
in each surface's own loop, or one shared post-turn boundary that all of them
cross. Note also that reaching the dispatch site is not sufficient: an auto-nudge
cycle does reach it, but a nudge row is persisted under role `nudge`, which
`extract_turns` reads as automation, so a nudge cycle never advances
`count_user_turns`. A nudge-only session therefore stays below `min_user_turns`
until a person types.

No governance capability scope. Nothing enforces one, and a scope is a data-only
addition later; if one is ever added it must be registered inline in
`SCOPE_CATALOG`, never lazily from a feature package, because
`load_security_policy()` runs at boot before feature imports.

## Tests

| File | Covers |
|---|---|
| `test_session_summary_config.py` | Defaults, clamping, disk parsing, malformed sections |
| `test_session_summary_extract.py` | Role filtering, `meta` ignored, excerpting, the two mechanical traps |
| `test_session_summary_storage.py` | Sidecar round-trip, invalidation, transcript-untouched, delete reaping |
| `test_session_summary_generate.py` | Gating, caching, failure containment, prompt trap coverage, the UI-language slot |
| `test_session_summary_api.py` | Status codes, error `code`, stale flag, never-generates |
| `test_mcp_dashboard_session_summary.py` | The `session_summary` MCP reader |
| `website/src/pages/chat/WhereYouLeftOffRow.test.tsx` | The "Where you left off" row: its text, the summaries it leaves out, which opens are a return, a reload of the open chat in place, summaries off, a failed read, Dismiss, and when it goes |
| `website/src/pages/ChatPage.views.test.tsx` | Where `ChatTranscriptView` mounts the row (never embedded, popped out, loading or reloading in place) and when it hands the row `busy` |
