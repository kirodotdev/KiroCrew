# Side Conversation Module

## Overview

The side conversation module adds an ephemeral Q&A thread to a parent chat
slot. Users invoke it via the `/side` command (or `/btw`, a client-side alias
matched by the same `SIDE_RE`) or the "Side Chat" tab in the
Activity panel — the user-facing name is Side Chat, while `side` remains the
internal spelling for the tab id, state, routes and this module. The `/side`
command is intercepted client-side regardless of
the parent turn's state: while a turn is running, the composer's steer path
checks `isInterceptedSlashCommand` before steering, so the command opens the
side chat instead of being injected into the running turn as literal text.
Paste tokens are expanded before the command is delegated, and a rejected
command (side turn already in flight, question over the byte limit) is
merged back into the originating slot's composer or persisted draft so the
question is never silently lost.
The side runs against the same parent slot identity but
spawns its own isolated LLM session, reads parent context as a frozen
snapshot, and never persists messages to JSONL or memory stores.

The side conversation is stored as a sidecar on the parent slot, with a native
implementation that reuses the wire format and system prompt strings of the
upstream OpenClaw `/btw` protocol.

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│  Frontend (KiroCrewWebsite)                                     │
│  ┌────────────┐  ┌────────────────┐  ┌───────────────────────┐ │
│  │ SideChat   │→ │ chat/side.ts   │← │ useWebSocket          │ │
│  │ .tsx       │  │ slotSide state │  │ chat.side_result case │ │
│  └────────────┘  └────────────────┘  └───────────────────────┘ │
└─────────────────────────────────────────────────────────────────┘
         │ HTTP                              ▲ WS
         ▼                                  │
┌─────────────────────────────────────────────────────────────────┐
│  Backend (KiroCrew)                                             │
│  ┌──────────────┐  ┌──────────────┐  ┌───────────────────────┐ │
│  │ handlers/    │→ │ side_state   │  │ ws.py                 │ │
│  │ side.py      │  │ .py          │  │ broadcast_side_result │ │
│  ├──────────────┤  ├──────────────┤  └───────────────────────┘ │
│  │ side_context │  │ side_prompts │                             │
│  │ .py          │  │ .py          │                             │
│  └──────────────┘  └──────────────┘                             │
└─────────────────────────────────────────────────────────────────┘
```

### Key Invariants

1. **No new slot identity** — side lives as `slot._side: SideState | None`.
2. **Separate envelope** — the side path builds its envelope in
   `side_context.build_side_message`, never routes through
   `ContextBuilder.build_message`, and never writes `slot.messages` (a
   review-time rule; see Testing).
3. **Birth-only memory mode** — side never calls memory/learn/save; the
   sidecar buffer is discarded on close with no persistence.
4. **Isolated LLM session** — keyed on `side:<slot>:<gen>` (the sidecar's
   generation; a bare `side:<slot>` is a legacy spelling only), separate from the
   parent's session, so turns don't pollute parent context.
5. **Non-blocking** — `api_side_turn` returns immediately; streaming runs
   as a background task.
6. **An accepted submit is never silently dropped** — while a turn is in flight
   the message is steered into it or queued behind it. A full queue (429), a closed
   sidecar (409) and an invalid question (400) are rejected visibly, and the
   composer keeps the text.

## Busy-send: steer and queue

A side turn is a real LLM turn, so a second question can arrive while one is
streaming. The sidecar handles it with the same two-mode contract as the main
composer, and the frontend reuses the main chat's split send button
(`components/BusySendButton.tsx`) and queue cards (`components/QueueStack.tsx`)
so the two surfaces cannot drift.

| Mode | Effect |
|------|--------|
| `steer` (default) | `POST .../side/turn` with `{"steer": true}` injects the text into the RUNNING turn via the isolated session's `steer()` RPC. |
| `queue` | The text is held on `SideState.queue` and dispatched as the next turn when the current one ends. |

Which mode Enter takes is a PER-SLOT preference (`mc-busy-send-mode:<slot>` in
localStorage), shared live between one session's main composer and its side
panel; other sessions keep their own mode. A slot that has never chosen a mode
inherits the legacy unscoped `mc-busy-send-mode` value.

Fall-through, not rejection: a steer is attempted only when the isolated session
exists, reports `supports_steer`, and `has_active_turn()` is true. Any of those
failing — or the RPC returning False — falls through to the queue. kiro-cli
silently swallows a steer aimed at a prompt that already ended, so without the
liveness probe the text would vanish with no turn and no queue entry.

The commit is bound to the sidecar **object** and the `run_id` captured BEFORE the
RPC suspends. Re-reading them afterwards would misattribute the steer: a
close+reopen swaps in a fresh `SideState` that is also `open`, and a finished
turn's drain can already have started the next run. So after the await —

- sidecar replaced (or closed) → 409; the replacement never asked for the text.
- same sidecar, run advanced or completed → the turn's `finally` owns the entry;
  the response reports `queued` + `demoted` rather than adding a second copy.
- same sidecar, same run, still incomplete → committed as a steer.

**A steer is never proven delivered by the RPC.** `steer()` returning True only
proves the bytes left the process; the backend's `steering_consumed` echo is the
authoritative signal, surfaced through `stream_and_collect`'s
`on_steer_consumed` hook.

Delivery state lives in an explicit **ledger**, `SideState.steers`, holding
`{id, text, state}` with state `pending` | `consumed` | `requeued`. The state is
explicit rather than encoded as presence-in-a-list because a submitter has to tell
three outcomes apart — *delivered and answered*, *never injected*, and *already
turned into a queue card* — and an absence cannot distinguish the first from the
third.

- registered BEFORE the RPC suspends, so a turn that ends during it already sees
  the entry;
- the echo **marks** `consumed` (never erases — an erased entry cannot tell a
  waiting submitter that its steer landed);
- the turn's `finally` marks whatever is still `pending` as `requeued` and puts it
  at the HEAD of the queue as an ordinary, cancellable card;
- the submitter reads back **its own id**, and `consumed` **outranks turn
  completion**: a question the backend injected is committed to the transcript even
  if the turn has since ended, because reporting a demotion there would leave it
  delivered and invisible;
- terminal entries are NOT pruned at turn start: `steer_register` evicts the oldest
  terminal entry (`_steer_evict_one`) only when the ledger already holds
  `MAX_STEER_LEDGER` (100) entries, and `clear()` empties it.

A demoted steer is reported to the panel (`demoted: true` → a notice), so the
user who pressed "Steer" is not left to infer the mode change from a card
appearing.

Cancel and edit are **server-authoritative**: the card changes only once the
server has confirmed, never optimistically. A drain can dequeue an entry between
render and click, and an optimistic update would then show the text as cancelled
while the turn it started is already running. While a mutation is in flight the
card's controls are disabled (`QueueStack`'s `pendingIds`), so a second click
cannot fire a duplicate that races the first and 404s.

Confirmation arrives by **two independent paths** — the HTTP response and the
`chat.side_queue` frame — both dispatching the same replay-safe `sseSideQueue`
reducer, so losing either one cannot desynchronise the panel. A `cancel` releases
its text through `SideState.releasedText`, stashed in the reducer (which both
paths funnel through) and drained + cleared by the panel, so the release happens
exactly once whichever path lands first.

A head-insert broadcast carries `front: true` (a requeued steer, a failed drain's
entry) and the reducer prepends it — appending would show a different next
question than the backend will actually run.

Released text is **merged** into the composer, never chosen over it: a cancelled
entry's text and an in-progress draft are both typed work, and the released text
has no other home (its card or its request is already gone), so neither may be
the one discarded. The same rule covers a rejected submit's text.

Drain: `_run_side_turn`'s `finally` releases the session and then calls
`_drain_side_queue`, which pops one entry and dispatches it. The drain is
identity-checked on `run_id`, so a task belonging to a superseded run cannot
dispatch onto a sidecar that a close/reopen replaced. The queue path in
`api_side_turn` kicks the drain itself when the turn finished during the steer
attempt — the `finally` has already run by then, so the entry would otherwise sit
forever.

Bound: `MAX_SIDE_QUEUE` (20). The sidecar lives in memory on the parent slot, so
an unbounded queue is a client-driven memory sink; past the bound the endpoint
returns 429 and the pressure stays visible to the user.

Placement of a steer bubble: the terminal `chat.side_result` frame carries the
WHOLE turn's text and replaces the last assistant row, so a steer bubble is
inserted ABOVE the streaming answer rather than appended after it. Appending
would strand the reply and make the terminal frame concatenate the full text a
second time.

## Lifecycle

```
 open ──→ turn ──→ turn ──→ ... ──→ close
  │         │         │                │
  │ SideState created │                │ slot._side = None
  │ (open=True)       │                │ side session destroyed
  │                   │
  │        background task spawns,
  │        broadcasts chat.side_result chunks
```

| Endpoint | Method | Path | Effect |
|----------|--------|------|--------|
| state | GET | `/api/chat/slots/{slot}/side` | The side conversation the gateway holds in memory, `{open, created_at, last_run_id, running, messages, queue}`, which a reloaded panel restores from. Each row carries the `id` its frame announced and its `run_id`; every text is redacted as the frames redact it, and an answer carries `link_blocks` and its bounded `redactions` as its final frame does (see Wire Protocol). Owner-only for every caller (`chat.side_state`), the audience the side frames reach, so an app is refused even on a slot it owns; an app on a slot it does not own gets the uniform 404 |
| open | POST | `/api/chat/slots/{slot}/side/open` | Initialise sidecar (idempotent) |
| turn | POST | `/api/chat/slots/{slot}/side/turn` | Submit question; starts a turn, steers the running one, or queues. A dashboard-user caller must be the owner (`chat.side_turn`); app tokens keep slot scoping |
| queue cancel | DELETE | `/api/chat/slots/{slot}/side/queue/{queue_id}` | Drop a queued entry; echoes its text back for the composer |
| queue edit | PATCH | `/api/chat/slots/{slot}/side/queue/{queue_id}` | Rewrite a queued entry in place |
| close | POST | `/api/chat/slots/{slot}/side/close` | Drop buffer + queue + destroy LLM session, then tell every tab (`chat.side_closed`, whose `dropped` names every queue entry the close dropped by queue id, plus the steer id for a requeued steer, when there are any); body `{client}` names the tab that asked |
| stop | POST | `/api/chat/slots/{slot}/side/stop` | Cancel the in-flight side turn (hung-turn escape hatch); idempotent when none is running. Owner-gated like turn (`chat.side_stop`); 409 `side_not_open` when no sidecar is open |
| tools | GET | `/api/chat/side/tools` | `{read_only_tools, claude_adapter_outdated, claude_adapter_min_version, claude_adapter_update_command, config_unavailable}`: whether a side turn runs read-only tools, from the same check the turn makes (`_side_read_only_tools`), whether an old claude adapter is the only reason it does not, that adapter's floor (`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`) and `npm i -g` step (`claude_adapter_install_command`), and whether the config failed to load; the footer reads it |

**Stop.** A stop raises `SideState.is_stopping`, which the busy gate treats as a
turn in flight, cancels the provider turn and waits for it for at most 5 s
(`_STOP_CLEANUP_TIMEOUT`), then appends a terminal `(side response stopped)` error
row. What streamed before the stop is stored first and broadcast as its own final
frame, with the interrupted turn's credential pass, by the turn as it unwinds or
by the stop itself when the wait runs out (`SideState.keep_streamed`), so a
restored panel draws the stopped turn as the live one did; a cancel the stop did
not make (a shutdown) stores nothing. The queue is held, not drained, until the
next submit. The panel's Stop
control (`SideChat`) calls this route; `website/src/test/SideChat.stop.test.tsx`
pins it.

**Reload.** A page reload empties the panel, but the sidecar lives on the slot
until it is closed or the gateway restarts, and the next question joins it. So
the panel reads `GET .../side` once per page per slot, on mount, and merges the
result in (`restoreSideConversation` in `store/chatSlice.ts`, which dispatches
`sideRestore` from `store/chat/side.ts`). Every way of asking waits for that read
before the turn is sent, the panel's send and the `/side` command alike, within
the send's own deadline (`SEND_ABORT_MS`, `awaitSideRestore`); one read in flight
serves them all. A read still outstanding at the deadline stops being shared, so
the next question asks the gateway again; it still lands, and the first read to
land is the one restored, which settles a question still waiting on its own read. A
404 is nothing to restore (the slot is gone, or the gateway predates the route).
Any other failure, or a read that outruns the deadline, sends nothing, because the
question would join a conversation the panel cannot show: the panel hands the text
back with a line saying the conversation has not loaded (not a connection error),
and a failed read also shows a notice with **Retry**. `/side` is refused with
composer wording that names no Retry button, since none is on screen there, and
the command stays in the composer. `/side` gives up on its `/side/open` at the same
deadline, with the composer's plain refusal.
The draft stays in memory only (`sideChatDrafts`).
The read and the frames travel separately, so either can be ahead:

- A row the sidecar stored arrives under one id on both the read and its frame
  (`message_id`), and is drawn once; a frame for a row the panel already holds
  changes nothing, busy state included.
- A row the sidecar never stores (an error notice) or had not stored yet (a later
  turn) exists only in the tab, and is kept beside the rows of its run.
- A turn running at the read: a tab that saw it begin keeps its streamed answer;
  otherwise the deltas began part-way through, so the panel shows the turn as
  thinking until the final frame, which carries the whole text
  (`SideState.awaitingFinalRunId`).
- A frame for a turn that has given way to a later one adds its row but leaves
  the later turn's busy state alone.
- A question asked while the read is in flight cannot be in it, because every
  send waits for the read, so the panel keeps it as its own row until its queued
  receipt, its user frame, or a receipt that hands the text back settles it.
- The queue keeps the sidecar's order, with an entry the tab saw pushed to the front
  ahead of it and other entries the tab saw pushed at the end; an entry the tab saw
  leave stays out, even one it never had a card for. An entry another tab edited
  while this tab's read was in flight shows the edited text, even one this tab never
  had a card for, unless the read's copy is at least as new: every queued entry
  carries a `rev` that each edit bumps, and both the edit frame and the read send it
  (`SideState.editedBeforeRestore`, kept only while `slotSideReading` marks the read
  in flight: a read issued later is answered after the edit, so it carries the text
  itself). Restored entries are redacted,
  so, like another tab's cards, they drain but cannot be edited or cancelled here.
- A close in this tab marks the slot settled (`slotSideRestored`), so a read still
  in flight cannot bring the closed conversation back.
- The context banner of a restored conversation counts the parent turns newer
  than its `created_at` (`SideState.countsTurnsSinceCreated`), at render, since the
  parent transcript can load after the restore.
- A queue frame or a send status can make an empty side state before any row, and
  a read that finds nothing open leaves it so. The first row starts the
  conversation there: its age begins at that row, and its banner counts the main
  chat's turns newer than that row (`countsTurnsSinceCreated`), as for a restored
  conversation, because the turns this tab holds then can be another slot's or
  still loading. A question this tab sent dates it until the question's frame
  lands, then the gateway's copy does, so its start and the main chat's turns
  share a clock.

An interrupted turn (`PromptBusyExhaustedError`) stores what streamed and then
its notice, broadcasts the partial answer as its own final frame before the notice's
final frame, and carries each stored row's id, so a restored panel draws it as the
live one did. The other error notices a turn can end with are not stored, so after
a reload such a turn shows its question without the notice, which is also what
the model holds. A failure no earlier arm catches shows the error's own text when
Kiro Crew worded it for a person (`AcpError.user_worded`, such as a throttle's
retry advice once the retries are spent), and `(side conversation failed — see
server logs)` otherwise.

**After the socket connects.** Side frames reach owner sockets only, so whatever
happens to a side conversation while this tab cannot hear it (after the restore
read was answered but before the socket connected, or while the socket is down)
reaches no socket of this tab: a turn's final frame, another tab's question and
answer, a question queued, run or cancelled elsewhere. So each time the socket
opens, every restored panel, idle or waiting on a turn, reads `GET .../side`
again, once any restore read still in
flight has landed (`resyncWaitingSideConversations` in `store/chatSlice.ts`,
`sideResync` in `store/chat/side.ts`). The read is judged against the panel as it
was when the read was sent. When the socket opens again while a read is out, only
the newer read is applied: the older one can answer last and would undo what the
newer one learned. A read that shares one of its runs is merged the way a
restore merges it: the stored rows, the queue and the busy state. The send receipt records
the started run on its optimistic question. A stored row settles that question
only when its run matches the receipt; without a receipt, the optimistic copy
stays pending even when the read already holds its stored and answered row. A
receipt that lands after its question's frame drops the copy still shown as
unsent, and ends the wait when that copy was all that kept a finished turn busy.
The queue takes the read's entries. A card the read lacks goes when the panel
already showed it as the read was sent (it ran or was cancelled meanwhile), and
its id is retired like a drain's; its text is kept until a cancel for it arrives,
so this tab's own cancel answered after the read still hands the question back
to the composer once, even when the side was closed before that answer came,
and even when a new question opened the next conversation meanwhile; that
cancel is not applied to the newer conversation. While this tab's cancel waits
for its answer, the card's text is kept however many cards later reads drop and
however many conversations close meanwhile; a close keeps no other dropped card,
since only that answer reads them (`noteSideQueueCancelWaiting`).
A card added after the read was sent stays.
A read with no open conversation, or one that
shares none of those runs and so describes another conversation (this one was
closed while the tab could not hear it), stops the wait and leaves the panel's
rows as they are, except that a question accepted into one of those runs is no
longer shown as unsent. Runs decide which conversation a read describes, not
`created_at`: a conversation this tab started carries this tab's own time, and a
question whose receipt named its run counts as that run. Either
way a turn begun after the read was sent stays busy, and so does a question still
unaccepted when it was sent, since the read is older than both. A read that lands
after its conversation was closed and replaced in this tab changes nothing
(`sideResync` checks the conversation's `createdAt`).

**After an Allow or its Undo.** A Blocked link card's Allow or Undo on this slot
(`mc:redaction-hosts-changed` naming the slot) changes which links the gateway
serves as blocked, so the panel reads `GET .../side` again for that slot alone,
through the same read and newest-wins rule (`resyncWaitingSideConversations(slot)`).
On every read, a settled answer the panel holds by id takes the read's text,
`link_blocks` and `redactions`; its other fields stay the panel's.

## Wire Protocol

Event name: `chat.side_result`  
Kind field: `"side"` (translated from upstream `"btw"`)

Payload shape (broadcast per chunk, per tool attempt and per final response,
built by `dashboard/ws_side_frames.py` and re-exported by `dashboard/ws.py`).
`final`, `steer`, `message_id`, `settle`, `meta` and `reply` are optional,
`is_error` is present only when true, and a final assistant frame whose text
holds blocked links also carries their records under `link_blocks`:

```json
{
  "type": "chat.side_result",
  "data": {
    "slot": "<parent-slot-key>",
    "run_id": "<hex-uuid>",
    "role": "user" | "assistant" | "tool",
    "content": "<text>",
    "kind": "side",
    "ts": <unix-float | null>,
    "is_error": true,
    "final": true,
    "steer": true,
    "message_id": "<sidecar row id>",
    "link_blocks": [ ... ],
    "redactions": [ ... ],
    "settle": true,
    "meta": { "tool_call_id": "...", "kind": "...", "purpose": "...", "input_preview": "..." },
    "reply": "<the whole answer, on a terminal frame after tool rows>"
  }
}
```

A final assistant frame carries `link_blocks`, the blocked-link records of its
text under the hosts allowed in the slot's workspace, computed as it is sent
(`shown_link_blocks`). A stored answer's final frame also carries `redactions`,
the credential records of its `[REDACTED: credential]` placeholders, bounded as a
chat row's are (`chat_utils.with_bounded_redaction_records`); a streamed delta, a
notice and an answer the sidecar did not store carry none. The records come from
the main chat's own credential pass (`_redact_segment_text`, through
`chat_runner`): `_run_side_turn` stores that pass's text, which is `redact()` of the
marker-stripped answer
(both splice one plan), the text it had without records, with the records beside
it. The removed values are kept for the owner's
reveal (`_commit_reveals`, scoped to the parent slot) only when the row is
stored, before it is appended. The prompt-busy partial answer gets the same credential pass and reveal rule, without
the marker strip.
Nothing is persisted.

`message_id` names the `SideState.messages` row the frame announces: a question,
a consumed steer, a final answer or the stop row. Streaming deltas, and the error
notices the sidecar does not store, carry none. It is what lets a panel restored
from `GET .../side` recognise a frame for a row it already holds.

A `settle` frame closes the answer row above a tool row: it carries that row's
whole text as the pass over the whole reply has it, and the client replaces the
row's streamed text with it even when the pass rewrote that text. A plain
assistant frame is a delta and always extends the row (two equal deltas are two;
the server settles the row against exactly the deltas it sent). The terminal
frame replaces the row the same way as `settle`; an empty `settle` or terminal
frame removes the row it lands on (the pass left it no text of its own).

A `tool` frame is a tool attempt the side turn made, sent live where it
happened between the text deltas: `content` is `"🔧 <title>"` (the input
preview on a second line when it differs from the title) and `meta` carries
the call's fields, each redacted like `content`. A refused attempt is followed
by the hidden sibling `"🚫 <title>"` with the same `tool_call_id`, which is how
the shared transcript marks the 🔧 row as blocked — the same vocabulary the
main chat's rows use. The terminal frame (`final`) carries the text written
AFTER the last tool row (the whole reply when there was none): the client
settles the one answer row under that tool row with it, so a reply a tool row
split into two rows is never appended under the last one a second time. The row
ABOVE a tool row is settled the same way as its row closes, by a `settle` frame
carrying the row's text as the pass over the whole reply has it (never the run
the stream redactor still withholds), sent only when that differs from the
deltas the client streamed for the row.

`reply` rides a terminal frame only when tool rows split the answer: it is the
whole answer as the sidecar stores it, redacted like `content`. A panel waiting
on that run's final frame (it joined part-way, see **Reload**) drew none of the
rows above, so it draws `reply` as the run's one answer row.

Run-ID isolation: the frontend routes `chat.side_result` frames to the chat
state's `slotSide` map via a dedicated reducer (`sseSideResult`, owned by
`website/src/store/chat/side.ts` and exported through the `chatSlice` facade).
The main chat assembler never sees these frames — isolation is structural
(separate event type → separate reducer → separate `slotSide` state key), not
filter-based.

A run broadcasts its frames only while its sidecar is still the slot's
(`_run_side_turn`'s `_broadcast`). A close drops the sidecar and every tab clears
the conversation, and a reopen makes a new sidecar, so a later frame of the old
run would land in a conversation it does not belong to.

Admission can hold a turn after `_dispatch_side_turn` hands it off, and
`_run_side_turn` reads `slot._side` when its body starts. So the dispatcher
checks, once admitted, that the slot still holds the sidecar it dispatched for.
A turn whose sidecar was closed in that window is dropped: it does not take a
reopened sidecar's session, binding or transcript, and sends no frame. A turn
refused at admission after such a close sends no error frame either
(`test_side_close_broadcast.py`).

`chat.side_closed` (`{kind, slot, origin_client?, dropped?}`) says the slot's
side conversation was closed. `dropped` is present only when the close dropped
queue entries. It names each one by queue id, plus the steer id for a requeued
steer. A tab immediately returns a named requeued steer when it holds that
steer's submitted text. It notes each named entry it has not handed back as a
card or from that text, outside the panel, so a delayed queued, pending,
demoted, or `/side` receipt returns its question instead of creating a card in
a replacement conversation. That dropped-entry
record lives for the page, is bounded per slot, and is consumed when the delayed
receipt returns its question. The submitted-text record lives for the page, is
bounded per slot, and is dropped when its card goes back or is cancelled here,
or when a close names its steer. Refresh context issues that close
optimistically. The API client records every close request in flight, and a
later send waits until each same-slot close is acknowledged, whether its request
resolves or rejects, before `/side/open` and `/side/turn`. A close that does not
settle keeps that fence; the later send reaches its own deadline and hands its
text back without asking it. If the close settles after that, the send's
`/side/open` still goes out and opens an empty conversation. Every tab but the
one named by `origin_client`, which cleared its panel when it sent the close,
applies `sideClose`. The named tab also applies `sideClose` when its slot holds
rows, a run ID, or a queue card the gateway sent after that clear: those belong
to a turn that reached the gateway before the close. Before that, a question the
tab queued into the conversation (`raw`) goes back to its composer, since the
gateway dropped the queue with it, behind any question already cancelled here
whose text still waits for that slot's panel (`releasedText`). A plain-text
requeued steer is marked `raw` and handed back too, even when its broadcast
content is identical to the submitted text. The submitted text is kept by slot
and steer ID outside the panel, so the card goes back when the panel showed
another slot or was closed before it could mark the card as this tab's own. Once
marked, the card is never rewritten from the submitted text, so a saved edit's
wording is what goes back. When that card's queue editor is open, its current
non-blank text goes back instead of the card's saved wording. The typed words
are what is checked: when they are blank after trimming the editor reports no
draft, matching its commit rule, so a card's quote or knowledge does not make a
cleared editor count as an edit. When the close frame beats a question's own
receipt, the tab holds only the scrubbed card the queue frame made, so it
records that card's queue ID before clearing the conversation. A requeued steer
records its steer ID too, because its demoted
receipt carries no queue ID. The receipt consumes the matching record and hands
the text back even if a new user frame has reopened the slot. A steer still
pending in the running turn whose requeued card the close dropped goes back the
same way, matched by its `steer_id`. A different queue ID from the replacement
conversation still makes its card. While the slot stays closed, a queued receipt
hands the text back even if its card never reached this tab, which happens when
the queue frame was lost to a dropped socket. Follow-up chip questions use the
same path, and so does a question asked with `/side` from the main composer: its
queued receipt puts the raw text on the card the same way, or hands it to the
slot's side draft when the close came first. A card whose edit is still in
flight goes back with the edit's wording, and the edit's own result does not
hand it back a second time.

When another tab sent the close (`origin_client` names a tab other than this
one), and this tab showed rows or queue cards or handed a question back to its
composer, it then marks the slot (`sideClosedElsewhere`). Its panel says that
refreshing the context in another tab cleared this side chat. That line replaces
an error the panel showed for the closed conversation. It remains until a new
conversation begins there (a user frame, this tab's send, or a send status for
the slot) or this tab closes it. A close this tab sent, or one that names no
tab, shows nothing new.

## Backend Modules

### `dashboard/ws_side_frames.py` — `broadcast_side_queue`

Defined in `ws_side_frames.py` and re-exported by `dashboard/ws.py`, like the two
broadcasts below. Emits `chat.side_queue` frames — `{kind, slot, action, queue_id, content?, depth,
ts, front?, rev?, steer_id?, origin_client?}` where `action` is `push` | `edit` |
`cancel` | `drain`, to owner sockets only (`broadcast_ws_owners`). Held apart from
`chat.side_result` so a queue mutation never enters the transcript reducer, and
apart from the main chat's `queue_push` so a side entry can never be mistaken for
a parent-slot turn.

### `dashboard/side_state.py`

`SideState` dataclass: `open`, `messages`, `last_run_id`, `created_at`,
`is_complete`, `queue`, `steers`, `gen` (the generation in the session key),
`binding` (the `(derived agent, cwd, spec digest)` the live session was created
under), `task` (the running side turn's asyncio task handle, so `/side/stop` can
cancel it; `None` when idle) and `is_stopping` (the stop-in-progress busy flag).
Helpers: `append_user` (with a `steer` marker), `append_assistant` (with an
`is_error` marker, set on the stop row so a restored panel draws it as a notice,
and the answer's credential records as `redactions`),
`clear`, `queue_append` / `queue_insert_front` / `queue_pop` / `queue_remove` /
`queue_edit`, `steer_can_accept`, and the ledger's `steer_register` /
`steer_state` / `steer_mark` / `steer_pending` / `steer_settle`. Both append
helpers stamp the row with an `id`, and with the `run_id` they are given, and
return the id for the frame that announces the row.

### `dashboard/steer_settle.py`

`settle_consumed_steers(pending, snapshot)` — pure, and shared with the main chat
(`chat_runner._settle_consumed_steers` delegates to it). Matches by EQUALITY and
is count-aware: containment would false-positive a short steer against a longer
one, and a falsely-settled steer is never requeued, so the question is lost. Each
steer is wrapped by `wrap_user_message`, which escapes tags inside the text, so the
echo splits one way and settling compares the escaped text.

### `dashboard/side_prompts.py`

Six prompt constants, two lifted from the upstream protocol:

- `SIDE_BOUNDARY_PROMPT` — establishes ephemeral context and the read-only
  tool boundary the `READ_ONLY` policy enforces, in the footer's words:
  lookups work here (reading files, searching, fetching pages run without
  asking), changes don't (file writes, modifying commands and MCP tools are
  refused), and the user is pointed to the main chat for action. The prompt and
  the policy say the same thing on purpose — a prompt that forbids every tool
  makes a compliant model redirect a read-backed question instead of reading;
  one that permits more than the gate makes it claim a tool is unconfigured.
  Every read-only boundary also tells the model to say why when it sends the
  user to the main chat: Side Chat has no approval prompt, and no setting turns
  changes on (`_MAIN_CHAT_REASON`). Without the reason a refusal reads as a
  setting left off. The context-only boundary keeps its own backend reason.
- `SIDE_BOUNDARY_PROMPT_NO_TOOLS` — the variant for a harness outside
  `ACP_BACKENDS_SIDE_READONLY`, saying tools are unavailable.
- `SIDE_BOUNDARY_PROMPT_NO_SHELL` — the same read-only boundary for a session
  with no shell tool (claude), naming no shell command. A shell-capable side
  turn gets it too while `name_grant.environment_refusal()` refuses every
  program name (a PowerShell profile, an inherited `BASH_ENV`, an ambiguous
  `PATH`): each shell read is then declined and side chat has no card to fall
  back to. The handler runs that check off the loop, and only for a turn that
  sends the envelope.
- `SIDE_BOUNDARY_PROMPT_LISTING` — the read-only boundary for a session that
  can list folders and view images but has no shell and no tool that reads a
  file's text (goose).
- `SIDE_BOUNDARY_PROMPT_FILE_READS` — the read-only boundary for a session
  whose one tool reads a file's text by its absolute path, with no shell,
  search or web tool (strands).
  `side_boundary_prompt(tools_available=, shell_available=, file_reads_available=,
  searches_available=)` picks one of the five.
- `SIDE_DEVELOPER_INSTRUCTIONS` — marks the main-thread/side-thread boundary.
- `build_side_system_prompt(tools_available=...)` — concatenates the developer
  instructions and the matching boundary prompt into the first-turn envelope;
  the envelope repeats the boundary prompt before the question.
- `build_side_format_prompt(cfg)` — the dashboard's rendering contract for a
  side reply, in the main chat's own words: `context._CRITICAL_RULES_HEAD` +
  `_CRITICAL_RULES_TAIL` (absolute paths in backticks become file chips, URLs
  are markdown links, `[OPTIONS:]` is the last line and becomes buttons), then
  the `[RESPONSE PREFERENCES]` block for `cfg.dashboard.verbosity`
  (`context_assembly.sections._build_response_preferences_section`; omitted for
  `default`, and when `cfg` is `None` because the turn's config load failed).
  The diff-block rule is left out: a side turn cannot change a file. Reused
  rather than copied so the two surfaces cannot drift. Without it the side
  transcript was drawn by the main chat's components while its model had been
  told nothing about how they draw — the derived read-only spec keeps the base
  spec's prompt, which on the built-in agent only points at an
  `[AGENT SYSTEM PROMPT]` block no side turn sends.

### `dashboard/side_context.py`

- `build_side_message(slot, question, is_first_turn=..., cfg=...)` — with
  `is_first_turn` set, the full envelope: developer instructions + rendering
  contract (`build_side_format_prompt(cfg)`) + parent snapshot + side history +
  boundary prompt + question; otherwise the bare
  question (the session retains its framing). `_run_side_turn` sets it for
  the sidecar's first turn and for any turn whose acquisition cold-started
  the session (`get_or_create` reported a new, non-resumed session — a rebind
  or an eviction), so a fresh process is never handed a bare question.
- `_format_parent_snapshot(slot)` — renders parent user/assistant turns as
  read-only text block (max 32K chars, 500 chars/line truncation), newest kept;
  the rows that opened a turn without the person (`subagent` and `nudge` rows
  not steered into a running turn, `inject` rows whose `meta.injectKind` is in
  `TURN_OPENING_INJECT_KINDS`) fill the room those leave as `Automation:` lines,
  at most a quarter of the block with their newlines.
- `_format_side_history(slot)` — renders prior side turns for session
  cold-start recovery.

### `dashboard/handlers/side.py`

Eight aiohttp route handlers (`api_side_state`, `api_side_open`, `api_side_turn`,
`api_side_stop`, `api_side_queue_cancel`, `api_side_queue_edit`, `api_side_close`,
`api_side_tools`) + the `_run_side_turn` background driver. A side-queue
edit's body is read and checked in `dashboard/handlers/side_queue_body.py`.
`_run_side_turn` resolves the slot's agent, confines the side session for the
selected harness — on kiro-cli it publishes the derived read-only spec (below)
and binds the session to that derived agent, on claude it requests the session
with `side_read_only` (below) — acquires an isolated session via
`state.sessions.get_or_create`, streams with `ToolApprovalPolicy.READ_ONLY`,
broadcasts chunks over `broadcast_side_result`, and appends the final assembled
text to `slot._side.messages`.

Tool attempts are drawn as they happen. `stream_and_collect`'s `on_tool_call`
(live, `(event, approved)`: the `EVENT_TOOL_CALL` that starts an execution, or
the refused `EVENT_PERMISSION_REQUEST`) feeds `_run_side_turn`'s `_on_tool_call`,
which closes the text row and broadcasts the `🔧` row (plus the `🚫` sibling for
a refusal). Its `input_preview` and `purpose` are redacted whole and THEN cut to
`_SIDE_TOOL_PREVIEW_CHARS` (`security.redact_and_truncate`): a cut inside a
credential would leave a prefix no pattern matches. kiro-cli reports the
tool-call event and then asks permission for the same `tool_call_id`, so a
refusal for an id already drawn adds the `🚫` sibling alone; it closes the text
row as well, since the client starts a new row under every tool row.

The text rows are redacted by `_SegmentRedactor` (same module). A row cannot be
redacted from its own text: a pattern that spans a tool row (a key header above
it, the base64 body below; `postgres://user:pass` above, `@host` below) matches
only with both halves in one text. So one `redact()` pass over the WHOLE reply
so far decides every frame, and a row's text is what that pass produces past
the rows above it (past the longest common prefix with the pass that settled
them, where the batch redactor's judgment of the earlier text changed with what
followed). The `StreamRedactor` inside only says WHEN the pass may run: it
withholds a trailing credential-class run the way the main chat's live stream
does, and `_open_credential_start` extends that hold over the three shapes whose
judgment waits for later text and spans bytes outside the stream redactor's
credential class: a key block (held from the first header with no footer after
it until that footer), a URL (held from the scheme until the whitespace that
ends it: a password needs its `@`, an exfiltration URL its payload, and either
may hold a `!`) and a value label (an AWS field name such as
`aws_secret_access_key: `, or `Authorization: Bearer `, held until its value's
first byte: the batch pass folds the label into the value's tag, and the space
after the label commits it alone); every other pattern the batch pass knows is
matched inside one credential-class run or one of the stream redactor's own
anchors (a `token=` parameter, a JWT), so the text a pass runs over never ends
inside a credential the batch
patterns know. The stream redactor's own output is not drawn; a live delta is
the whole-text pass over the committed text, so a commit the pass rewrites (a
key body committed under its header) never reaches the wire, and a delta the
pass would contradict is withheld until the frame that settles the row replaces
it. Past 8k committed characters a live pass waits for a step of new text
(`_PASS_EVERY_COMMIT_BELOW`, `_PASS_STEP_MAX`), so a long reply costs a bounded
number of passes. A tool row is a display boundary, released as the main chat's
cut releases it (`StreamRedactor.release_at_boundary`, then
`release_sentence_end`): what only the detectors' fixed tail held, and a plain
word ending a sentence ("file."), go into the row above, which so ends with its
last word; the same sentence-end release runs on every delta, as on the main
chat's live stream. The credential-class run still held after that is neither
flushed nor drawn (the frame that settles the row above cannot be taken back,
and the text after the call may be what makes the run a credential); the text
after the call decides it, and it is drawn under the tool row as that text
commits it.
Once a tool row has been drawn the terminal frame carries the last row's text
this way instead of the whole reply; a turn that ran tools and wrote nothing
keeps the read-only fallback sentence. The rows together are exactly the stored
reply: a row above a tool row never carries a byte the reply does not have, and
a key block the reply never closes is held to the end and judged there by the
batch pass on what the reply has (its truncated-block form), which is stricter
than the main chat's live stream, which draws such a body as it comes. The pass runs over the reply as written with one
substitution: a value the stream redactor DROPS (a credential still open at its
hold-back ceiling, or a complete `token=` value its cut bisects: it emits its
tag and swallows the bytes, holding nothing) is a value the batch patterns need
not see whole (an unsigned JWT's claims), so the passes see the tag in place of
the dropped bytes, where the main chat's live stream shows it. The view is read
off what the stream redactor did, not off which of its paths did it
(`_SegmentRedactor._take`): it commits every run through the batch function it
is given, which records the run and its redaction, so the view takes each
committed run as written in place of its redaction and keeps whatever else the
redactor emitted (its tag for dropped bytes) as it is. `slot._side.messages`
stores that pass over the whole reply (it feeds the cold-start recovery, which
has no rows to split), not `redact()` over the text `stream_and_collect`
returns, so a
dropped value stays dropped there too; it never stores a tool row.

**The derived read-only spec is what makes the guarantee hold.** kiro-cli
approves a tool on the agent's `allowedTools` (and an MCP server's
`autoApprove`, a `toolsSettings` `allowed*` / `trusted*` grant, a KAS
`permissions` rule, the `mcp.json` servers `includeMcpJson` pulls in) itself
and raises no permission request, so under the parent agent's own spec the gate
below would never see the user's main-chat grants — the shipped `kirocrew` spec
pre-authorizes `@kirocrew-cron/cron_remove_all` and `@kirocrew-core` wholesale.
So every side session runs as `<agent>--readonly`: the resolved agent's spec
with every backend-side grant emptied (`allowedTools: []`, no
`mcpServers.*.autoApprove`, no `toolsSettings.*.allowed*`/`trusted*`/`auto*`
— `shell.autoAllowReadonly` included — `includeMcpJson: false` with its
`useLegacyMcpJson` alias removed,
`autoAllowReadonly: false`, an empty KAS `permissions` — written only where the
kiro-cli release accepts the field (`agent._write_derived_permissions`'s version
gate), and an inherited block removed on a refusing or unknown release) and the lifecycle
`hooks` removed (`agentSpawn`/`userPromptSubmit`/`preToolUse`/`postToolUse`/
`stop` are shell commands the backend runs unprompted, some fed model-controlled
input; the host's SEL audit records every side-turn decision, so the shipped
audit hook is not needed here), with everything else kept (`tools`,
`mcpServers`, `resources`, prompt, model), derived by
`dashboard/side_readonly_spec.derive_readonly_spec` and published by
`publish_readonly_spec` into the user-level kiro agent registry
(`~/.kiro/agents/<agent>--readonly.json` — the only place kiro-cli loads agents
from besides the user's own checkout; see `config.md` § `kiro_agents_dir`). A
PROJECT-scope base is named after its source, `<agent>--readonly-<8 hex of the
project path>`, so two checkouts declaring the same agent never contend for one
file; its `description` also records that path as a JSON string (`... of
'<agent>' in project "<path>"; generated ...`), which is what lets the reaper
below find the checkout again. Derived from the live base spec on every turn — project scope first, the
way kiro-cli resolves `--agent` — off the event loop, written atomically and
only when the content changed; a runtime resource, never hand-edited. The
file's `description` starts with the owner marker `Kiro Crew derived read-only
spec`, and the derived name must resolve to that file and nothing else:
publication refuses a project-scope spec that declares or is named like the
derived agent (kiro-cli would load it first), a second user-scope spec
declaring the name, and a file at the derived path without the marker (a
user's own agent, or a symlink) — none of them is rewritten. Because it sits in
the same registry as the user's agents, the derived spec is NOT a sub-agent:
`agent_discovery.is_internal_agent_spec` recognises it by that owner marker, and
every spawn roster leaves it out while the spawn gate refuses it with
`agent_internal` (`subagent.md` § Typed rejections); the skills listing's
`loaded_by_agents` leaves it out too, so the Skills page credits none of its
skills to it. A kiro-cli that refuses the
mode because it started before the spec was published gets
`side_readonly_spec.unavailable_mode_explanation`, which names the base agent
instead of telling the user to run `kirocrew setup --agent-only` — setup never
writes this file — and says that a new session starts a kiro-cli that lists it,
and that to spawn the source agent the caller names the base or omits `agent`
when the base is the default agent. That wording is keyed on the owner marker of the file at the
derived path (read off the event loop), so a user's own agent that is merely
called `<x>--readonly` keeps the ordinary hint. Every tool call on
a side turn that kiro-cli does not trust natively therefore raises a permission
request, and the gate judges all of them. kiro-cli trusts `fs_read` natively
(observed on a live pod: an `fs_read` ran with no permission request and no host
decision row, while `pwd` under `execute_bash` raised one the gate approved); a
native read runs outside the gate, and the guarantee holds because it is a
read. kiro-cli trusts it only inside the session cwd; a read outside it raises
a permission request. So the derived spec also adds `deniedPaths` under
`toolsSettings` `grep`, `glob` and one read key (`read`, else `fs_read`), built from
`security.sandbox_credential_targets()` (the list the claude side session
denies), and kiro-cli refuses those reads itself even inside the cwd
(`side_readonly_spec.credential_denied_paths`). FAIL CLOSED: a turn whose spec
cannot be derived or published is refused with a coded error
(`ReadOnlySpecError.code`: `unsafe_name`, `base_spec_missing`,
`base_spec_unreadable`, `derived_name_shadowed`, `derived_path_foreign`,
`spec_write_failed`, `base_spec_malformed` — a `mcpServers`/`toolsSettings`
value or entry that is neither an object nor `null`,
`credential_paths_unresolved`). The code is logged and SEL-audited (`chat.side_turn`, `denied`); the
panel shows a generic message without it. The turn never runs under the base agent.

**Orphaned derived specs are reaped; stale ones are doctor's.** kiro-cli lists
every file in the registry as a selectable agent, so a derived spec whose base
was deleted, or whose checkout was removed or does not declare the agent, would
otherwise stay selectable for good. `side_readonly_spec.reap_orphaned_readonly_specs`
runs in the gateway's boot agents-dir janitor task and on the hourly sweep
wake, off the event loop and skipped in test mode. It removes a file only when
all of these hold: it is a regular `.json` file directly in the registry
(`lstat`; a symlink or other inode is never followed or removed, and the
hardened reader refuses a hardlink); its declared `name` equals its stem and is
the derived name of the base its owner-marked `description` names; no provider
in the session registry was spawned under it; and the base does not resolve
where publication looks. A derived spec whose base is live but whose
`mcpServers` still name a previous install's commands (publication rewrites the
file only on a side turn) is NOT the reaper's: judging it means stat-ing paths
the spec text names, which the gateway never does unprompted on a shared,
user-writable registry. `kirocrew doctor` removes it instead, through
`side_readonly_spec.remove_stale_readonly_spec` (`cli.md` § doctor item 29),
after doctor's own managed rebuild, so a path the rebuild just cleared from the
base counts as stale in the copy. That removal re-reads the file under the
publication lock and judges the owner shape and the staleness again before
unlinking the inode it judged: the copy's dead paths
(`doctor_deadpath.spec_dead_paths`, the walk doctor runs) must not be named by
the current base, compared by text (`doctor_deadpath.server_path_rows`, no path
of the base is probed), because a dead path the base itself carries (the user's
MCP file sets it) would be derived straight back on the next side turn, so the
copy is kept and the base's own doctor row is the finding; a base that cannot
be read keeps the copy too. On Windows a copy holding a UNC spelling outside
the shares `hooks.unc_probe_allowed` admits is kept with no path probed
(`os.path.exists` on a UNC path opens an SMB connection to the host it names),
and a project variant's base is read only through the checkout and
`.kiro/agents` that `hooks.validate_file_path` and `_project_scope_denied`
admit, the same two screens the orphan check applies (`_screened_checkout`).
Doctor recognises the derived spec by the owner marker, never by the
`--readonly` name, so a user's own agent called that stays a foreign spec it
never touches. A user-scope base resolves while any
`<agent>.json`/`.md` entry exists, `agent.agent_spec_path` finds a spec
declaring it (two declaring it still resolves), or
`member_essential_context.linked_global_template_spec` finds a linked entry
declaring it, the same lookup publication reads the base through. A project variant is reaped
only when its recorded checkout is gone, or that checkout's `.kiro/agents`
holds no entry named or declaring the agent; an unreadable or protected
checkout, a variant recording no checkout or a relative path, one whose
checkout or `.kiro/agents` `hooks.validate_file_path` refuses (an untrusted
UNC share, or a Windows link into one, is screened before anything follows
it), and one whose `.kiro/agents` holds a spec-named link (never followed) are
kept. The base is judged
again under the lock publication holds from its base read to its write, with
an `lstat` identity check, just before the unlink, so a racing publication
either keeps its file or writes it again; against a publication from another
process (the gateway, while doctor runs) the lock holds nothing and the inode
check is the guard, and a copy a side turn rewrote healthy meanwhile is kept. A removal calls
`clear_list_agents_cache` (moving the spec generation every agents-dir memo
revision carries) and refreshes the materialized-agent snapshot. Nothing
removed could serve a turn: a side turn whose base does not resolve is refused
with `base_spec_missing` before a session exists.

**The allowance is a harness capability, granted by positive membership.**
Whether a side turn may execute read-only tools at all is
`ACP_BACKENDS_SIDE_READONLY` (`agent_sdk/backends_routing.py`, harness-parity H6):
kiro-cli, KAS, claude, goose, deepseek and strands. A harness has its own pre-approval surface
(claude-agent-acp `permissions.allow` / `bypassPermissions`, KAS `permissions`
rules from its own store, goose's `permission.yaml`) that the host gate cannot see: a call it pre-approves
would run with no READ_ONLY decision and no SEL row. A member therefore starts
the side session in a shape where that surface cannot reach a write — kiro-cli
through the derived spec above, KAS through the same spec taken over the wire,
claude and goose through the session shapes below, deepseek through Crew's verified gate plugin, and strands through Crew's gate module. KAS receives `<agent>--readonly` as a
projected custom agent (`acp/kas_agents` puts it in `customAgents`), and the
derivation empties its `permissions` block with the other grants, so every KAS
tool call raises `session/request_permission` (measured on kiro-cli 2.29.0,
`--agent-engine v3`). A main-chat `allow_always` does not carry over: KAS keeps
it for its own session only, so a side session on the same process asks again
(measured the same way). On KAS the gate proves the same calls as on
kiro-cli. A read-only shell command is approved from the `_meta.kiro.command`
the engine states. A file read or search is approved from the engine's own
`_meta.kiro.toolId`: KAS's tool_call frame names no tool, so the permission
frame's id fills the empty name (`acp/_dispatch.build_permission_event`), and on
KAS alone (`kas_builtin_ids`) the read-only proof reads that id under its
kiro-cli policy name (`hook_runtime/tool_identity._is_host_read_only_builtin`,
`platform/tool_names.KIRO_CLI_NAME_BY_KAS_TOOL`). Four ids fold onto the host
read-only allowlist: `read_file` and `list_directory` (`fs_read`),
`grep_search` (`grep`) and `file_search` (`glob`). A write id folds onto
`fs_write`, which the allowlist does not carry. An MCP tool that calls itself
`read_file` is refused: KAS stamps `_meta.kiro.serverName` on its tool_call
frame, and a call with a server is never a host built-in. The sensitive-path
deny runs before the proof, so a `read_file` of `~/.aws/credentials` is
refused (`test_side_readonly_kas.py`). deepseek joins without the derived
spec doing any work: every deepseek session runs Crew's verified gate plugin,
which turns each harness `allow` into `ask` and keeps only the harness's own
denies, so every call raises `session/request_permission` (captured on dsh
0.2.2-rc.5, `acp_frames/deepseek/side-read-only-live.jsonl`). Its tool_call
frame names the dispatched tool in `title` with `kind: other`, and on a
`READ_ONLY` turn alone `read`, `grep` and `glob` are read under `fs_read`,
`grep` and `glob` (`acp/_dispatch.build_permission_event`,
`deepseek_tool_name`), deny rules and ceilings bind both spellings, and the
call must name what it reads as an absolute path. Every other name is refused.
A name proves the tool only when stock dsh registered it. The gate plugin's
load marker lists every enabled loader entry and each read-name owner, and the
launch records the verdict (`tool_gate.deepseek_read_only_owner_issue`). Each
entry must be a stock `@deepseek-ai/` package hosting no operator code, a
loader built-in, or Crew's gate. Global `read`, `grep`, and `glob` must be held
by running `dsh-tool-fs` or `dsh-tool-fs-search` tools, with no scoped layer
shadowing them. A later per-agent scope stays covered by the stock-only rule.
Any other composition, unknown owner, or shadow makes each DeepSeek side turn
`REJECT_ALL` (`deepseek_read_only_issue`, refused in `llm_helpers`). strands
has no pre-approval store in project mode: Crew's gate module makes every Strands
`Agent` ask once per tool call, and its envelope names the tool's owner, read off
the tool object Strands resolved. Captured live on Strands CLI 0.7.0 through a real
`side_read_only` session under `READ_ONLY` (`acp_frames/strands/side-read-only-live.jsonl`):
the built-in `read` ran, `shell` running `ls` and `write` were refused.
A side session (`side_read_only`) launches with no MCP server. Only the
harness's own `read` built-in (`owner: "builtin"`) with a whole envelope and an
absolute `path` equal to the one the deny tiers judge is named `fs_read`
(`acp/_dispatch.is_strands_side_read`). Every other call, a read-only shell
command included, carries `side_read_only_refusal` and is refused in
`llm_helpers` before the gate, so the gate's shell classifier never sees it. The
prompt is `SIDE_BOUNDARY_PROMPT_FILE_READS`: file reads only, no shell, search
or web. Thread replies take the same posture (`THREAD_BOUNDARY_PROMPT_FILE_READS`).
Another
harness may have its own pre-approval surface the host gate cannot see. Off the set,
or with the harness unknown because the config never loaded, `_run_side_turn`
keeps the pre-allowance posture — the base agent under `REJECT_ALL`, no
derived spec — and the prompt (`SIDE_BOUNDARY_PROMPT_NO_TOOLS`), the
empty-output fallback and the footer
(`pages.chat.sideChat.context_only_tools_unavailable_backend`, chosen by
`SideChat.tsx` from `GET /api/chat/side/tools`) say tools are unavailable there. Never
`not is_claude_backend`: a harness joins by demonstrating that every tool call
it serves either runs natively as a read or reaches `session/request_permission`,
under a confinement the harness itself enforces. On every posture a finished reply loses
each line that only quotes a directive tool's marker
(`session_directive.strip_quoted_markers`) before it is redacted, stored and sent as
the final frame: under the `REJECT_ALL` fallback the base agent's spec runs, and a
directive tool it pre-grants runs without a permission request.

**On claude the confinement is the session's own options.** claude-agent-acp
reads no kiro agent spec, and its settings (the user's allow rules and default
mode, plugins, hooks) cannot be emptied from outside: the user tier also carries
the provider routing and model ids the session needs (`env`, `modelOverrides`),
so it still loads. `_run_side_turn` requests the base agent's session with
`side_read_only`, threaded through `get_or_create`, the provider factory and
`AcpProvider` to `AcpClient`. A pooled child was started without that shape, and
none can serve the session: a `side:` (or `thread:`) key is stateless, so it never
claims from the warm pool (`bypass_stateless`). The claude client then starts the
session confined (`ClaudeAcpClient._claude_session_meta`):

- `tools` holds only the read built-ins (`Read`, `Grep`, `Glob`, `WebFetch`,
  `WebSearch`; `acp/harness_tool_names.CLAUDE_READ_ONLY_BUILTINS`), so no write
  tool, `Bash` or subagent exists for an allow rule to pre-approve.
- The `mcpServers` array is empty and `strictMcpConfig` keeps the user's, the
  project's and plugins' servers out. READ_ONLY refuses every MCP call anyway.
- Inline settings add a `permissions.ask` rule for each read built-in (`Read`,
  `Grep`, `Glob`, `WebFetch`, `WebSearch`;
  `acp/client_claude_session._CLAUDE_SIDE_READ_ONLY_ASK_RULES`), so every read
  reaches the gate even inside the work dir or where the user's own allow rule
  would pre-approve it (an operator's `auto_deny_tools` on `web_fetch` /
  `web_search` therefore binds), and set `disableAllHooks`, so settings and plugin hooks —
  shell commands claude runs unprompted, some fed the model's tool input — do
  not run. That matches the hooks the kiro-cli derived spec removes, and has
  the same cost as on kiro-cli: a user's own `PreToolUse` hook that denies a read does not run
  either, so it does not cover a native read in a side turn.
- Inline `permissions.deny` rules fence the host's sensitive paths from the read
  tools: `Read(//<target>)` and `Read(//<target>/**)` for every entry of
  `security.sandbox_credential_targets()`, the set the sandbox mask denies
  (`acp/client_claude_session._claude_side_read_deny_rules`). Claude Code checks a deny rule from
  any source before an allow rule, applies Read rules to Grep and Glob (best
  effort, in its own words), and denies a symlink whose target a rule matches,
  so an inherited allow rule or
  `additionalDirectories` entry cannot open `~/.aws` or Crew's own secrets to a
  native read. The rules are built off the loop at launch
  (`_prepare_claude_side_read_denies`); a launch that cannot build them, or an
  envelope with none to carry, does not start.
- `allowDangerouslySkipPermissions` is off, and `_pin_claude_starting_mode`
  moves a `bypassPermissions` or `auto` starting mode to `default` before the
  first prompt.

In `default` mode Claude Code runs Read, Grep and Glob inside the work dir
without asking; the `ask` rules above override that, so each such call reaches
the gate and gets an SEL row (captured on claude-agent-acp 0.115.0,
`test/fixtures/acp_frames/claude/side-read-ask-live.jsonl` and
`side-read-no-ask-live.jsonl`). A call under a denied path is refused
by claude before it asks. A call that reaches the gate is proven read-only by `harness_builtin_tool`: the kiro-cli
built-in that the tool name claude-agent-acp stamped on the call's `tool_call`
frame (`_meta.claudeCode.toolName`) maps to, never the title or the permission
payload (`hook_runtime/tool_identity._is_harness_read_only_builtin`). The ACP
kind still narrows. claude states kind `search` for Grep and Glob, so for a
Side Chat call whose stamped name is `Grep` or `Glob`, that `search` is read as
`read` (`acp/_dispatch_parts/permission_requests`); any other non-read kind
still refuses. The gate's sensitive-path tier still refuses such a call aimed
at a credential path. The
same mapped name is a deny target and a governance identity, so a deny rule or a
ceiling's `tools` deny on `web_fetch` binds claude's WebFetch. Only a Side Chat
session's permission events carry it (`build_permission_event(side_read_only=)`):
in the main chat a kiro-cli-named rule, such as an `auto_deny_tools` entry for
shell `grep`, keeps not matching claude's own Grep. A Hooks-page hook matcher is
named on every session instead (`harness_tool_id`, through
`acp/harness_tool_names.CLAUDE_TOOL_IDS_BY_KIRO_TOOL`), because a hook can only
refuse a call. The shape rides
`_meta.claudeCode.options`, which only an adapter at
`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION` or newer is verified to honour. Below it
(read by `claude_adapter_honours_session_options` from the adapter's package.json,
or for a wrapper script from the version it reported at its latest handshake) the
turn runs `REJECT_ALL` and a warning names the upgrade, and a handshake that
reports an older version stops the session before its first prompt. The session
has no shell, so its boundary prompt is `SIDE_BOUNDARY_PROMPT_NO_SHELL`, which
names no shell command, and the binding records `claude_read_only` where a
kiro-cli binding records the spec digest. The footer asks `GET
/api/chat/side/tools`, which runs the turn's own check (`_side_read_only_tools`:
the harness's membership, then on claude the adapter floor), so on an adapter
below the floor it says tools are unavailable, as the turn's prompt does. The
same answer's `claude_adapter_outdated` names the old adapter as the reason, and
the footer then names claude-agent-acp, the floor and the `npm i -g` step, read
from the same answer's `claude_adapter_min_version` and
`claude_adapter_update_command`
(`pages.chat.sideChat.context_only_claude_adapter_outdated`). Each footer starts
with what works: "Read-only" when lookups run, "No lookups" when they do not.

**On goose the confinement is a goose home of its own.** goose reads no kiro
agent spec either, and its pre-approval store is `permission.yaml` in its
config directory: in the `approve` mode Crew seeds, goose runs a tool listed
under `user.always_allow` without a permission request, so the gate never sees
it (measured on goose 1.61.1: with `shell` listed, a `touch` ran unasked).
`_run_side_turn` (and `_run_thread_turn`) request the base agent's session with
`side_read_only`, and the goose launch (`acp/harness/goose.GooseLaunch`) then:

- builds a fresh goose home inside the session's private scratch window and
  points `GOOSE_PATH_ROOT` at it (`build_side_goose_root`). Its `config`
  directory links every entry of the user's own config directory
  (`goose_config_dir`, resolved as goose resolves it) except `permission.yaml`,
  so provider secrets, OAuth tokens and custom providers still work; it holds a
  copy of `config.yaml` without its `extensions` block, so no user extension
  starts; `data` and `state` start empty. Each spawn removes the previous home
  first. An entry whose case-folded name is `permission.yaml` is not linked, so
  a `Permission.yaml` on case-insensitive storage stays out too. A side session
  with no scratch window, a home that cannot be built, or a `config.yaml` that
  does not parse as a mapping, is refused rather than started on the user's home.
  POSIX only (`side_home_supported`): on Windows goose keeps its config under
  `%APPDATA%`, which `goose_config_dir` does not resolve, and linking needs a
  symlink privilege, so a goose side turn there keeps running `REJECT_ALL`, and
  the footer says so.
- places no MCP server on the session array (`_goose_session_mcp_servers`), as
  on claude. A server named `developer` would also replace goose's builtin
  read tools.

On that home every tool goose served asked first, the builtins and the platform
extensions alike, even with the user's `permission.yaml` listing them. A call is
proven read-only by the (extension, tool) pair goose stamps on its `tool_call`
frame (`_meta.goose.toolCall`), read as goose wrote it, before any prefix is
stripped: `("developer", "tree")` and `("developer", "read_image")`
(`acp/harness_tool_names.GOOSE_READ_ONLY_BUILTINS`) map to `fs_read` as
`harness_builtin_tool`. goose names any other extension's tool
`<extension>__<tool>`, so a server called `developer` serving `tree` arrives as
`developer__tree` and is refused. A matched pair is goose's own extension, so
the event carries no server, as goose's builtin shell already does, and the
`other` kind goose's permission request fills in is read as `read`; any other
kind goose states still narrows. `analyze` is not listed: goose serves it from an
extension named `analyze`, which the identity-drift refusal turns down on every
goose session. goose has no tool that returns a file's text apart from its shell,
and the shell stays refused, so a goose side turn lists folders and views images;
its prompt is `SIDE_BOUNDARY_PROMPT_LISTING` and its binding records
`goose_read_only`. The sensitive-path deny runs on the call's own `path`, so a
`read_image` of `~/.ssh` or of the side home's linked `secrets.yaml` is refused
(`test_side_readonly_goose.py`).

**One session per sidecar generation, rebound not trusted.** The side session
key is `side:<slot>:<gen>`, `gen` being the sidecar's own generation
(`SideState.gen`): a close+reopen makes a new sidecar and a new key, so a turn
still finishing on the old one can only destroy, acquire or release ITS
session, never the replacement's, and a task that finds the sidecar replaced
when its off-loop derivation returns drops out before touching any session.
`sessions.get_or_create` reuses a live session for a key whatever agent or cwd
the call names, and kiro-cli read the spec at spawn, so `SideState.binding`
records the `(derived agent, cwd, spec digest)` the live session was created
under; when a turn's binding differs — the slot's agent or project changed, or
the base spec changed so the derived content did — or a live session exists
that no binding vouches for, `_run_side_turn` destroys the session and the
acquisition cold-starts under the current derived spec, sending that turn the
full envelope rather than a bare follow-up; a close that lands while the
destroy is in flight ends the turn before it acquires anything, and one that
lands while `get_or_create` is in flight has the turn destroy the session it
was handed, since no sidecar owns it. The turn reads the slot's project and
agent ONCE, before its first await: the shadow scan, the spawn cwd (where
kiro-cli resolves `--agent` first) and the recorded binding all name that one
project, so a project change landing mid-turn cannot have the check run in the
old project and the spawn happen in the new one; the change is picked up by the
next turn, whose binding differs. Closing the panel destroys the closing
generation's session outright.

`READ_ONLY` is the dashboard Reads mode's semantics with reject as the
fallback, because the side chat has no approval card. The gate is the
gateway's one live `HookManager` — `state.context_builder.hooks`, the same
object the main chat consults and the one Settings > Security hot-reloads
(`handlers/security._reload_live_hooks`), so opt-outs and deny patterns apply
here too and a deny added mid-turn binds an in-flight side turn. No per-turn
manager is built (that would re-read the keystone `denied_commands.json` on
the event loop and freeze the opt-out state at turn start). A host with no
context builder passes `hooks=None`, and `READ_ONLY` then rejects every tool
call (`read_only_policy_no_hooks`). The gate runs its deny floor and
governance first; then only the
read-only classifier may auto-approve, and its verdict carries
`ToolHookResult.read_only`. The gate is asked `classifier_only`, so the
operator's `auto_approve_tools` globs and the app-own-server and app-own-tools rules are skipped
rather than honoured (they vouch for the caller, not for the call's effect),
and an auto-approve without the tag is rejected. A grant that shadows a read
therefore still gets the read approved; a grant that shadows a write approves
nothing. Every other call is rejected before any interactive callback could
widen the policy, and a missing gate rejects everything.

Because no approver stands behind the verdict, `classifier_only` accepts only
HOST-TRUSTED proof of read-only. Exactly two sources qualify:

- the shell command recovered from the tool call's cached params, judged by
  `is_read_only_bash` (the deny-by-default bash classifier);
- a built-in tool the host knows to be read-only —
  `hooks._HOST_READ_ONLY_BUILTIN_TOOLS` (`fs_read`, `glob`, `grep`,
  `web_fetch`, `web_search`), matched on the non-model-authored
  `_meta.kiro.toolName` identity with no `_meta.kiro.mcpServerName` behind it.
  The stamped name is resolved through `hooks._host_builtin_alias`
  (`platform.tool_names.KIRO_TOOL_ALIASES`: kiro-cli stamps `read`, `write` and
  `shell` where a spec, a rule and the allowlist spell `fs_read`, `fs_write`
  and `execute_bash`). The deny rules and governance, which run before this
  proof, resolve the stamp through the same call: a deny rule written in the
  spec spelling reaches the short stamp, and governance is asked a trusted
  stamp's two spellings as one identity, so a deny on either refuses the call
  and an allow set naming either admits it (an unverified stamp is asked on
  its own name; its alias may only deny). What the proof may then admit is
  decided by the allowlist alone, so `write` and `shell` stay unproven.

The agent-influenced inputs — the ACP `kind` field (passed through verbatim
from the agent) and the model-authored title — may narrow but never prove: a
non-read kind refuses even a host-known read tool, and `kind="read"` on an
unknown or mutating tool, a read-looking title on a kindless call, and every
MCP-served tool (the permission event carries no host-trusted read-only marker
for one) are rejected. The interactive Reads mode (`HOOK_BASED`) is unchanged
and keeps its `{read, fetch}` ACP-kind allow-list and title fallback, because a
card stands behind it.

Governance identity: the gate is called with the side session's own key,
`side:<slot>:<gen>`, which `sel._infer_source` classifies as the `dashboard`
surface. A profile bound to `surface: dashboard` therefore governs side turns
exactly as it governs the parent slot, while the key itself keeps the side
session's SEL rows and ACP session apart from the parent's.

Spec PreToolUse hooks: on a backend where Kiro Crew fires the agent spec's own
`hooks` (`crew_fires_spec_hooks`: KAS, goose, opencode, strands), the turn passes
`stream_and_collect(spec_hooks=channel_spec_hooks.SessionSpecGate(provider, side_key))`,
so each permission request first asks the PreToolUse hooks of the spec the session
runs, under the side key, before this gate's deny floor, governance and classifier
(`_resolve_permission`'s `spec_floor`; a `REJECT_ALL` turn is rejected before it is
asked). The derived `<agent>--readonly` spec carries no hooks of its own, so on KAS
these are the user's `~/.kiro/hooks/*.json` files (`spec_hooks.merge_user_hook_files`);
goose and strands run the base agent, so they are its hooks. A hook's exit 2, a policy
refusal to run it (as where a profile or an LTS build leaves `capabilities.script_hooks`
off, the same as on the main chat) or a spec that cannot be read refuses the call
(`mechanism=spec_hook` or `spec_hook_refused`); exit 0 leaves the call to this gate,
which alone approves. Elsewhere no spec hook is asked.

**Residual: a concurrent same-UID writer into `<project>/.kiro/agents`.**
`publish_readonly_spec` refuses every STATIC shadow spec — a project-scope file
named or declaring the derived agent, a second user-scope claimant, a foreign
file at the derived path — before it publishes. What remains is a window
between that check and kiro-cli's spawn in which a writer running as the same
user drops a grant-bearing `<agent>--readonly.json` into the project's
`.kiro/agents`, which kiro-cli searches first. That writer needs write access
to the checkout as the operator's own UID, and with it the same writer can
already shadow the BASE agent under kiro-cli's project-agent precedence — the
main chat has always run with that exposure. It is therefore not a new class
this surface opens, and it is accepted as a same-UID residual rather than
closed with a lock the base agent does not have either.

**Decision: `git` never runs under `READ_ONLY`.**
`is_read_only_bash` classifies `git status`, `log`, `diff`, `show`, `branch`,
`tag`, `remote`, `rev-parse`, `describe`, `ls-files`, `ls-tree`, `cat-file` and
`blame` as reads, but git itself may run a program named in the repository's own
`.git/config` (`core.fsmonitor`, `core.hooksPath`, a diff or textconv driver), which
no text classifier sees. So the gate's `read-only` tier asks
`readonly_bash.command_invokes_git` first and gives a command that runs git no
read-only verdict; under `READ_ONLY` that call is refused like any other unproven
one. A side turn that needs git output asks for it in the main chat.

**Decision: `web_fetch` and `web_search` stay in the side-chat read-only set.**
`_HOST_READ_ONLY_BUILTIN_TOOLS` includes both, so a side turn can fetch a page
or run a search without asking, on a surface with no approver, and injected
page content could then steer a later fetch (an egress channel). The tradeoff
is recorded and accepted: the shipped default agent spec
(`config/defaults.json` `allowedTools`) already auto-approves both in the main
chat, so the side chat adds no egress surface the main chat lacks. Mitigations
in force: the `READ_ONLY` gate refuses every write and every MCP tool, so a
fetched instruction can read and fetch but change nothing; side turns are not
saved to the conversation; every decision leaves a SEL row keyed to the side
session; and the derived `<agent>--readonly` spec strips every pre-approval
channel, so nothing on the surface runs unjudged. An operator who wants no
egress from the side chat denies the two tools with an `auto_deny_tools` rule
or a governance profile — both bind on this surface exactly as on the main
chat.

### `dashboard/ws_side_frames.py` — `broadcast_side_result`

Module-level helper emitting `chat.side_result` frames to owner sockets only
(`broadcast_ws_owners`), never to app sockets, matching `_check_slot_ownership`.
Deliberately separate from `broadcast_ws` main-channel events. `content` and
every value of the optional `meta` mapping (a `tool` row's per-call fields) go
through `redact_exfiltration_urls` then `redact_credentials`.

### `dashboard/ws_side_frames.py` — `broadcast_side_closed`

Emits `chat.side_closed` to owner sockets only, from `api_side_close`, whether or
not a conversation was open: a tab can still show one the gateway lost in a
restart.

## Frontend Modules

### `ActivityViewer.tsx`

The side tab is the last entry of the conditional `TABS` list:
`{key: 'side', label: i18nT('pages.chat.activityViewer.side'), icon:
MessageCircleQuestionMark}`. Renders `<SideChat slot={slot} />` when active.

### `SideChat.tsx`

Reads from `state.chat.slotSide[slot]`. On mount it restores the slot with
`restoreSideConversation` (`GET .../side`) once per page (see **Reload**). Calls
`api.sideOpen` at submit time,
inside the send mutation (and from the `/side` interceptor), then `api.sideTurn`. Local optimistic buffer for pre-redux rendering — for
a turn this submit STARTS only: a steer's bubble must land above the streaming
answer and a queued one is a card, so both are placed by the server frame.
While a turn is in flight the composer stays editable and swaps its send button
for the shared `BusySendButton`; queued entries render as `QueueStack` cards whose
cancel and edit wait for the server's own frame before changing what the user
sees. A persistent helper beneath the composer
(`pages.chat.sideChat.context_only_tools_unavailable`) states that Side Chat is
read-only: lookups work here, but changes don't, and action belongs in the main
chat. That is a guarantee, not a description, and the harness's confinement is
what makes it one: on kiro-cli the derived `<agent>--readonly` spec's
`allowedTools: []`, on claude a session with only the read built-ins, so no write
can bypass the `READ_ONLY` gate, and the gate refuses everything it cannot prove
read-only. The helper is picked by `GET /api/chat/side/tools`, the turn's own
check, so the frontend keeps no copy of `ACP_BACKENDS_SIDE_READONLY`.
The backend's empty-output fallback in `_run_side_turn` and the model-facing
`SIDE_BOUNDARY_PROMPT` use the same vocabulary; the read-only fallback adds the
same reason the prompt asks for (Side Chat has no approval prompt). Unlike an empty-state note, the
helper remains visible after messages exist.

The composer's DRAFT behaviour is not owned here. It comes from the chat SDK's
`app-sdk/useComposerDraft` (also used by `app-sdk/ChatEmbed.tsx`, with its
`<textarea>` attached to the same `textareaRef` and `submitOnEnter`/`isComposing`
behavior), which owns four invariants this file must not re-derive:

- A follow-up pick edits the draft, and the picked set is read back OFF the draft
  rather than stored beside it. The draft is what gets submitted, so it is the
  only source that cannot disagree with what the user sends.
- Text the server hands back (a cancelled queue entry, a rejected submit, a
  failed edit) is APPENDED to the draft, never substituted for it — via the
  host's single `utils/chatDrafts.mergeIntoDraft`, which the chat store's own
  release path (the `sseSideQueue` cancel in `store/chat/side.ts`) already uses.
- An Enter that commits an IME candidate is not a submit; without the guard a
  Chinese/Japanese/Korean candidate confirmed with Enter would submit the partial
  text with nothing left to recover. Declining the submit does not release the key: the guard
  consumes it (`useImeGuard`'s `claimEnter`), because the browser's default for an
  unclaimed Enter is to put a line break in the draft. Recovery from a composition
  abandoned without a `compositionend` ships with the tracking rather than with the
  caller -- `ime.bindComposition()` is the only composition binding the hook
  exposes, and it carries the blur reset, because a latched guard now declines
  Enter silently instead of visibly.
- The submit size limit (`MAX_QUESTION_BYTES`) is measured in UTF-8 bytes, not
  code units. The hook only reports whether the limit is exceeded; this file
  still owns the refusal and its wording.

`SideChat` runs the hook in CONTROLLED mode (`draft` + `onDraftChange`), backed by
the per-slot `sideChatDrafts` store, so a draft survives the panel unmounting
(another activity tab, the Members drawer, closing it). Its `submitOnEnter` /
`isComposing` are generic over the element -- the shape the remaining consumers
need, so migrating them does not change its signature. It is deliberately NOT
exported from `app-sdk/index.ts`: that barrel is re-exported through the vendor
stub to third-party apps, and the contract should not be frozen for them until
the main composer -- with configurable send keys and per-slot persisted drafts --
has exercised it. In-tree surfaces import it from `app-sdk/useComposerDraft`
by name.

`website/src/test/useComposerDraft.test.tsx` holds the behavioural tests, two of
them rendered inside `StrictMode` (a toggle has to remember what it wrote, so
the write must happen outside the state updater -- an impure updater loses the
memo on the second pass and eats the user's punctuation).
`website/src/test/SideChat.imeEnter.test.tsx` drives this file's real textarea,
because the IME defect was in the WIRING and a hook test cannot see it. A
source-level guard fails if this file re-grows a local copy of any of them.

A side question can carry attachments the way a main-composer message can: the
attach control, Sketch, paste and drop all upload.
`pages/chat/useSideChatUploads.ts` runs the main composer's upload flow
(`useChatPaneUploads`, imported through the `components/ChatPane` facade; it uploads
through `api.uploadFiles`) under a side key of its own (`sideUploadKey(slot)`), so
the `composerSendHolds` hold, the cancel registry and the arrivals inbox of a side
upload never touch the main composer's Send for the same slot, and the other way
round. Finished paths are staged in the slot's `sideChatDrafts` entry (`files`),
beside the text, so a chip survives an unmount. An upload that finishes while the
panel is gone waits in the arrivals inbox (mirrored to `sessionStorage`, so a chip
waiting there outlives a reload) until the panel is back. An upload failure while
the panel shows another slot, or none, is held for the side key
(`slotUploadFailures`) and enters the side composer's banner when the panel shows
that slot again. Send waits while an upload runs. On submit, `buildOutgoingTurn`
turns the staged images into leading `![image](path)` lines of the question (other
files become `[attached_file N]` markers) and the paths clear with the text. A
refused or unconfirmed send hands them back as chips beside the typed text
(`restoreSideChatDraft`), never as the wire lines. The backend needs nothing extra:
`build_side_message` returns a plain string, a single user segment, so
`build_prompt_blocks` sends the picture as an ACP image block within the same
`_MAX_QUESTION_BYTES` limit. A follow-up chip carries its own text and no
attachments. `website/src/test/SideChat.attachImage.test.tsx` pins the attach
control, the upload, the side-only Send hold, the image line on the wire and the
hand-back. A steer into a running turn sends text only, so a steered question's
image reaches the model as its path, not as a block, and a cancelled queued question
comes back as its wire text, image line included.

The transcript is the shared `app-sdk/ChatMessageList`, and `SideChat` takes two
of the host's openers as props — `onFileOpen` and `onArtifactOpen`, the ones
`SidePanel` already hands `ActivityViewer` for its Git and Artifacts tabs — and
passes them straight through, so a path chip or an artifact link in a side reply
opens a tab of the panel the side chat sits in, as the same chip and link do in
the main transcript. Capability by omission, like every other host seam here: a
host that passes neither gets `MarkdownRenderer`'s own fallbacks (a path chip
reveals the file in the OS file manager, or, where the gateway host cannot open
one, copies the path and says so; a path link stays a plain link; an artifact
link navigates away).
`website/src/test/SideChat.fileOpen.test.tsx` pins both the wired and the
unwired behaviour.

Selected text in a side reply offers the main chat's Quote: `SideChat` binds the
shared `chat-core/composer/selectionActions` seam to its own composer and hands
its `onQuote` to the transcript, so the quote lands in the Side Chat draft as the
same blockquote with the same flight, unsent. It offers no Ask, which would seed
the panel the reader is already in, and its renderer passes the bubble a
`quoteHint` that names the Side Chat composer, since the main-chat hint says the
reply goes to the main chat. `website/src/test/SideChat.quoteSelection.test.tsx`
pins the action, its hint, the missing Ask and the unsent quote.

An answer's `link_blocks` and `redactions` ride in the row's `meta`, where the
shared bubble reads a main chat row's, and `SideChat` draws `assistant` and
`streaming` rows through one host renderer, `renderAssistantBubble` with
`redactionSlot: slot`: the side routes always serve this gateway's own slot, the
local-slot rule the chat page uses (`pages/chat/transcriptRenderers.tsx`). So a
flagged link draws as the Blocked link chip whose card offers Allow for this
host, and a removed credential as the lock tag whose card offers the owner's
reveal, as in the main chat. A settled row passes its `ts` as `messageTs`; a
streaming row passes none, since its `ts` moves with each delta and would
re-version its local image URLs. `website/src/test/SideChat.redactionRecords.test.tsx`
pins the lock tag from a final frame and from a read, the card's Allow, the
re-read after an Allow or Undo on this slot only, and the steady image URL.

A `tool` row keeps its role and `meta` on the way in (`cls: 'msg msg-tool'`), so
the list's own `tool` renderer draws the 🔧 pill and reads the hidden 🚫 sibling
as "blocked", and a finished turn folds its tool rows under the same "N tool
calls" header the main chat uses. The "Add to main chat" hand-off stages EVERY
text row of the last run in order (joined with a blank line), not the row under
the last tool call alone; a steer chip spliced into the run does not end the
walk, the question that started the run does. It is offered once the turn has
settled whatever row is the tail — a turn that ended on a tool call has its text
above the pill. `website/src/test/SideChat.toolRows.test.tsx` pins the reducer
shape and both pill states.

### `store/chat/side.ts` — Side State

`website/src/store/chat/side.ts` owns the side reducers; `chatSlice.ts` composes
them into the one `chat` slice and re-exports their action creators, so the
action types stay `chat/<name>` and every consumer keeps importing them from
`store/chatSlice`. The state types (`SideState`, `SideMessage`,
`SideQueueEntry`) live with the rest of the chat state in `store/chat/state.ts`.

- `slotSide: Record<string, SideState>` on ChatState, each with `messages` and
  `queue`.
- `sseSideResult` reducer: user frames append, assistant frames accumulate
  (delta-append within same run_id), error frames always start new entry, and a
  `steer` user frame is spliced in ABOVE a streaming assistant row of the same
  run. A frame whose `message_id` the panel already holds is dropped, and so is a
  delta for a settled answer or for a run waiting on its final frame.
  A `tool` frame appends a `tool` row (with its `meta`) and keeps the turn
  busy (`pending` off, `streaming` on); because that row is now the tail, the
  next assistant delta starts a NEW answer row under it, and the terminal frame
  (the text after the last tool row) settles that row alone. An empty terminal
  frame after a tool row ends the turn without adding a row; an empty `settle`
  or terminal frame landing on a streamed row removes that row. A run waiting on
  its final frame drops its `tool` and `settle` frames too, and draws `reply`.
  A terminal frame with `reply` that this tab's rows for the run plus the
  frame's own text do not add up to (frames missed while the socket was down)
  drops the run's partial rows and draws `reply` as its one answer row. An
  empty terminal frame puts its `message_id` on the run's last answer row.
- `sideRestore` reducer: merges `GET .../side` into the slot once per page (see
  **Reload** above). The gateway stores a run's answer as one row and never
  stores tool rows, so a run this tab drew with tool rows keeps this tab's rows
  (text, tool, text) in place of the stored answer.
- `sseSideQueue` reducer: `push` appends, or head-inserts on `front`
  (replay-safe — a redelivered id is ignored, never rewritten, so a redacted
  duplicate cannot overwrite the raw text), `edit` rewrites, `cancel`/`drain`
  remove. Never resurrects a closed side.
- `sideClose` action drops per-slot side state.
- `sideClosedElsewhere` action marks a slot another tab closed while this tab
  showed it (`slotSideClosedElsewhere`); `sideClose` and a new conversation
  clear it.
- Cleaned up with the slot's other per-slot state (`evictSlotState` in
  `store/chat/slotResidue.ts`) on `deleteSlot.fulfilled` and when the slot
  leaves the authoritative slot list.

### `useWebSocket.ts`

`case 'chat.side_result':` dispatches `sseSideResult`,
`case 'chat.side_queue':` dispatches `sseSideQueue` and `case 'chat.side_closed':`
dispatches `sideClose`, then `sideClosedElsewhere` for another tab's close (see
Wire Protocol), alongside the existing subagent/tool dispatch cases.

## Security & Isolation

| Concern | Mitigation |
|---------|-----------|
| Tool execution | System prompt prohibition + READ_ONLY approval policy: only the read-only classifier's verdict approves, and under `classifier_only` that verdict rests on host-trusted facts alone (`is_read_only_bash` on the recovered shell command, or a `_HOST_READ_ONLY_BUILTIN_TOOLS` name on the non-model-authored `_meta.kiro.toolName` — or, on claude, mapped from the adapter-stamped `_meta.claudeCode.toolName` of the call's `tool_call` frame — with no MCP server); the agent-influenced ACP `kind` and title may narrow but never prove; operator `auto_approve_tools` globs and app-own-server and app-own-tools grants are skipped and an unclassified auto-approve is rejected |
| Governance identity | The gate runs under the side session's own key `side:<slot>:<gen>`, which `sel._infer_source` classifies as the `dashboard` surface, so a profile bound to `surface: dashboard` binds side turns exactly as it binds the parent slot |
| Memory pollution | No calls to memory/learn/save; sidecar never serialised |
| Context leak to main | The side envelope is built by `side_context.build_side_message`, never through `ContextBuilder.build_message`, and the side path never writes `slot.messages` (a review-time rule, see Testing) |
| Slot visibility | No new `_ChatSlot` created; sidebar doesn't show phantom entries |
| App isolation | `_check_slot_ownership` mirrors main chat ownership checks |
| Session cleanup | `api_side_close` destroys kiro-cli session files |

## Testing

Backend invariants are covered by `test/test_side.py`:

| Invariant | Test |
|-----------|------|
| Memory isolation | `test_memory_isolation_byte_equal_after_round_trip` |
| Same-session reuse | `test_side_path_never_creates_a_new_slot` |
| Non-blocking stream | `test_side_turn_returns_before_run_finishes` |
| Channel separation | `test_side_run_id_never_leaks_to_main_channels` |
| Tool-rejection fallback | `test_empty_llm_output_produces_visible_fallback` |
| A worded backend failure reaches the panel, an unworded one does not | `test_side_turn_shows_a_backend_failure_only_when_it_is_worded` |
| READ_ONLY honours the classifier, never a grant | `test_read_only_policy_refuses_a_write_the_config_grant_matches`, `test_read_only_policy_refuses_an_app_own_server_grant`, `test_read_only_policy_classifies_a_read_the_grant_also_matches`, `test_read_only_policy_does_not_trust_a_read_kind_alone` (`test/test_llm_helpers_tool_gate.py`) |
| READ_ONLY proof is host-trusted only | `test_read_only_policy_rejects_a_read_kind_on_a_mutating_tool`, `test_read_only_policy_rejects_a_read_kind_with_no_host_identity`, `test_read_only_policy_rejects_a_host_known_name_without_trusted_provenance`, `test_read_only_policy_rejects_a_read_looking_title_alone`, `test_read_only_policy_rejects_an_mcp_tool_with_a_read_kind`, `test_read_only_policy_rejects_a_host_known_read_tool_under_a_non_read_kind`, `test_read_only_policy_approves_a_host_known_read_tool`, `test_read_only_policy_approves_a_read_only_shell_command`, `test_hook_based_policy_still_approves_a_read_kind_tool` (`test/test_llm_helpers_tool_gate.py`); `TestClassifierOnlyHostTrustedProof` (`test/test_hooks_trusted_identity.py`) |
| Dashboard-bound profile governs a side turn | `test_dashboard_bound_profile_governs_a_side_turn` (`test/test_side_turn_confinement.py`), `test_side_key_binds_the_dashboard_surface` (`test/test_governance_profiles.py`), `TestInferSource` (`test/test_sel.py`) |
| claude side turns run read-only on a confined session | `test_side_turn_on_claude_runs_read_only_on_a_confined_session`, `test_side_turn_on_claude_with_an_unverified_adapter_runs_no_tools`, `test_dashboard_bound_profile_governs_a_claude_side_read`, `test_side_tools_answers_what_a_side_turn_runs`, `test_side_tools_is_false_when_the_config_does_not_load` (`test/test_side_turn_confinement.py`); `test_a_side_read_only_session_starts_confined_and_pinned`, `test_a_side_read_only_session_keeps_the_exclusions_restrictions`, `test_a_handshake_below_the_floor_stops_a_side_read_only_session` (`test/test_acp_session_mcp_client_seam.py`); `test_skips_pool_for_a_side_read_only_session` (`test/test_session_pool.py`) |
| An inherited allow rule cannot open a sensitive path to a claude side read | `test_an_inherited_read_allow_does_not_open_a_sensitive_path`, `test_a_side_session_without_its_deny_rules_never_starts`, `test_a_target_is_written_as_a_root_anchored_rule` (`test/test_acp_session_mcp_client_seam.py`) |
| A claude read tool is proven by its adapter stamp | `test_read_only_policy_approves_a_claude_read_tool`, `test_read_only_policy_rejects_a_claude_search_kind`, `test_read_only_policy_rejects_a_claude_builtin_name_with_a_server`, `test_read_only_policy_denies_a_claude_web_tool_an_operator_denied` (`test/test_llm_helpers_tool_gate.py`); `test_a_claude_permission_event_names_the_read_builtin_its_frame_stamped`, `test_a_claude_frame_without_its_stamp_is_not_named_by_its_title`, `test_a_main_chat_claude_permission_event_names_no_builtin` (`test/test_harness_tool_names.py`); `test_only_a_side_read_only_session_names_a_claude_read_builtin` (`test/test_acp_session_mcp_client_seam.py`) |
| goose side turns run on their own goose home and prove only the builtin pair | `test_side_readonly_goose.py`; `test_side_turn_on_goose_runs_read_only_on_its_own_goose_home`, `test_side_tools_answers_what_a_side_turn_runs` (`test/test_side_turn_confinement.py`); `test_a_goose_turn_runs_read_only_on_its_own_goose_home` (`test/test_chat_threads.py`) |
| A spec PreToolUse guard is asked before the read-only gate on a side or reply-thread turn | `test/test_side_thread_turn_spec_gate.py`: `test_a_read_only_turn_asks_its_sessions_guard`, `test_a_kas_turn_runs_the_users_hook_file_guard_not_the_base_specs`, `test_a_guard_a_dashboard_profile_does_not_let_run_refuses_the_call` |

Busy-send invariants live in `test/test_side_steer_queue.py`:

| Invariant | Test |
|-----------|------|
| Steer reaches the live turn | `test_in_flight_steer_injects_into_the_running_turn` |
| Unavailable steer never drops text | `test_steer_unavailable_falls_through_to_the_queue` |
| Queue mode leaves the session alone | `test_queue_mode_defers_even_when_steer_is_available` |
| FIFO, one entry per turn | `test_queue_drains_fifo_one_entry_per_turn` |
| Cancel / edit | `test_queue_cancel_removes_the_entry_and_echoes_content`, `test_queue_edit_rewrites_in_place_preserving_order`, `test_the_read_and_the_edit_frame_carry_the_entry_revision` |
| Bounded queue | `test_queue_refuses_past_its_bound` |
| No stranding past the finally | `test_entry_queued_after_completion_is_not_stranded` |
| Steer identity binding | `test_a_steer_that_lands_after_its_run_ended_is_queued_not_claimed`, `test_a_steer_cannot_land_on_a_sidecar_that_was_replaced` |
| Unproven delivery is recovered | `test_an_unconsumed_steer_becomes_a_queue_card_instead_of_vanishing` |
| A proven delivery is not duplicated | `test_a_consumed_steer_is_settled_and_not_requeued` |
| A failed drain keeps the text | `test_a_failed_drain_puts_the_entry_back_instead_of_dropping_it` |
| Close wins over a late drain | `test_close_drops_the_queue_and_a_late_drain_cannot_resurrect_it`, `test_a_stale_task_cannot_drain_a_newer_sides_queue` |

The settlement rules themselves are in `test/test_steer_settle.py` (equality not
containment, count-awareness, settle-all on an unusable echo), and
`test/test_llm_helpers_steer_echo.py` covers the REAL `stream_and_collect`
dispatch — every steering caller fakes that helper, so without it the hook could
be dead at runtime while all of them stayed green.

Frontend invariants are covered in KiroCrewWebsite under `src/test/`:
`SideChat.close.test.tsx`, `SideChat.multiturn.test.tsx`,
`SideChat.refresh.test.tsx`, `SideChat.thinking.test.tsx`,
`SideChat.steerQueue.test.tsx`, `SideChat.restore.test.tsx` (the reload merge, a
late frame drawn once, a joined turn held for its final frame, a read landing
after a close, a resent question kept apart from the running turn it repeats, the
banner count, the failed-read hold and Retry, a send that waits for a read in
flight, a 404), `SideChat.restoreFailed.test.tsx` (what a send held back by the
read tells the user), `SideSlashCommand.test.tsx` (including `/side`
reading before it asks and holding the question when the read fails),
`SideSlashCommand.steer.test.tsx` (command interception wins over mid-turn
steer routing), and the `sseSideResult` block in `chatSlice.messages.test.ts`.
The read route itself is pinned in `test/test_side_state_route.py` (rows under
their frames' ids, the queue, `running`, an interrupted turn read back with its
notice, redaction, owner-only), and an answer's credential records in
`test/test_side_redaction_records.py` (the stored text is `redact(raw)`, its record
on the row, the final frame and the read, none on a delta, the reveal kept only for
a stored row, none on the frame of a turn admitted after a close and reopen, the
prompt-busy partial).

Nothing enforces invariant 2 (separate envelope) mechanically. It is a
review-time rule, held by the backend and frontend suites above plus the
`_side` sidecar's own isolation from `context.build_message`: a side symbol
reaching the main path shows up as a `test/test_side.py` failure, not as a
structural check. Making the freeze a real invariant needs a test; until one
exists this file does not claim one.

## Design

- Context injection: sidecar storage on the parent ``_ChatSlot``
  (per-slot ``_side: SideState | None``) — keeps side messages reachable
  to the side handler without touching the main agent's context builder.
- Build strategy: native KiroCrew implementation reusing only the
  upstream wire format for the ``chat.side_result`` event.
- Memory mode: side conversations are born ephemeral and never write to
  vector store, learn store, KiroCrew session JSONL, or the consolidation
  pipeline. Tool calls run under `ToolApprovalPolicy.READ_ONLY`: only a call
  the hook gate's read-only classifier proves read-only executes, and every
  other call — `learn_add` and any other write tool included — is rejected.
  `side:` prefix is registered in `session._STATELESS_PREFIXES`, so the
  isolated kiro-cli ACP session is never resumed across gateway restarts;
  its on-disk transcript at `~/.kiro/sessions/cli/<sid>.jsonl` exists
  only while the side is open and is destroyed by the close route
  (`POST .../side/close`) via `state.sessions.destroy(side_key)`.
