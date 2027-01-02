# Session Control Module

## Overview

Session control lets one of the user's chat sessions observe and interrupt
another: open a new session, fork a session so the new one carries a
transcript, stop an in-flight turn, close (archive) a session, and read a
transcript tail.
It exists because a session cannot see what its peers are doing. A session that
has spent an hour on a PR cannot tell whether the session watching the build has
finished, and today the only way to find out is for the human to switch tabs and
look. Session control lets the session ask directly.

The `session_*` tools on `kirocrew-dashboard`, one strict-internal route each, and
two config switches: `agent.session_control` plus the member-dispatch bypass
ceiling. Every route in the Route column is on `_STRICT_INTERNAL_API_PATHS`; an unlisted one is
unreachable in production because the caller's `X-Internal-Secret` is ignored.

| Tool | Route | What it does |
|------|-------|--------------|
| `session_create` | `POST /api/session-control/create` | Open a new session in the caller's workspace, empty unless `message` seeds its first turn through `send_to_target` (the `session_send` path), optionally filed into a sidebar folder at creation and pinned to a `model` / `reasoning_effort` and a `backend` (harness, see below); model or effort omitted is filled from the dispatching Bot's worker pair, else its own pair (a copy made at creation), else the default. Before any gate, a title is refused with `invalid_title` (400) under `session_rename`'s character rules (control, text-direction and non-allowed format characters, U+2800 anywhere, no visible character), then scrubbed with `_scrub_text` and cut to 200 characters; a cut result that shows nothing is refused the same way, and a blank title is no title |
| `session_fork` | `POST /api/session-control/fork` | Open a new session that CARRIES a copy of a source session's transcript — the caller's own by default — the way the dashboard's Fork button does; optionally titled, filed, and cut at a fork point. The title meets `session_create`'s title rules before any gate (`invalid_title`, 400; scrubbed, cut to 200 characters, a cut result that shows nothing refused, a blank title is no title) |
| `session_stop` | `POST /api/session-control/stop` | Stop another session's in-flight turn |
| `session_end_wait` | `POST /api/session-control/end-wait` | Wake a session the caller CREATED from the `wait` tool early, keeping its turn; any other target is refused `not_creator`, for every caller class |
| `session_retry` | `POST /api/session-control/retry` | Re-run a failed last turn through `continue_slot_turn`, the Resume button's path, with `require_interrupted=True` (`turn_not_failed` otherwise) and `authorize_target` re-run synchronously under the slot lock before the continuation is queued. The tool posts once per call (`mcp_session_once`), and a resend of its `request_id` is answered from the first retry (`session_control_replay`), even when the retried turn has failed again by then. When the gateway cannot answer a resend from the first reply (a restart, an older gateway, a full replay table), it runs the retry again and the tool warns that the turn may have been retried twice |
| `session_continue` | `POST /api/session-control/continue` | The same `continue_slot_turn` call without `require_interrupted`, as the Continue button makes it, through the helper `retry_target` shares (`_continue_turn_of_target`); the result's `body` is `resumed` or `continued`, whichever continuation `_is_interrupted` chose, and the allowed audit line records it. Not in any auto-grant: a member or conductor is asked before each call |
| `session_set_model` | `POST /api/session-control/set-model` | Record a pending model and/or reasoning-effort pick on an idle session; `apply_pending_model_pick` commits it at the start of the target's next turn after re-running `authorize_target` in the same synchronous step, and `owe_model_switch` has that turn run it on a new session. While a background job of the live one runs or its result is unread, the pick moves that session in place instead, and a turn that tells such a result still runs on the old model. Each half yields separately to a newer user pick from its own control. A busy target is refused with `target_busy` and keeps its settings. A model the target's harness does not serve is refused with `model_rejected` (`_unserved_model_reason`: another harness's id by `model_scope.pin_applies`, or an id missing from the harness's cached model list under every spelling the cold start folds and unknown to the registry; no cached list, or a Claude Code target, accepts) |
| `session_set_color` | `POST /api/session-control/set-color` | Set the sidebar tint (palette index 0-6, or clear). `authorize_target` (self refused), then a creator fence for every caller: only sessions it created |
| `session_set_note` | `POST /api/session-control/set-note` | Leave a note: the reach of `session_set_color` (`authorize_created_target`), then `chat_handlers.write_slot_note`, the body of `POST /api/chat/slots/{slot}/note`, with nothing suspending between the gate and the write. The visible line, the next-turn context half (source `session_set_note`), the hold while a turn runs, the limits and the reply are that route's. The visible line is an inject row like any `/note` line: history replay carries it, and its hold retires with its committed row ([session](session.md), the held-note table). The context half carries the containment the gate admitted (`containment_meta`, as `admission`, a key only `write_slot_note` sets, so a `/note` or `/context` entry under the same source label is plain context). Before the drain, `drop_session_notes_out_of_reach` finds each waiting half by that key, compares it with the target's containment now and drops the half when a constraint `authorize_target` refuses newly holds (a mirror or link gained, a workspace move), as the queue drain drops a `session_send` message. A half held across a restart keeps its `admission` key with only its admitted workspace (`slot_buffers._sanitize_restored_context`), judged against the all-false floor plus that workspace, and a half whose admission is not an object is dropped. A half the turn keeps has its admission recorded on the turn (`record_audience_admission`), so a channel linked before the reply withholds it. Each drop is a `note_containment_drop` SEL row |
| `session_reload` | `POST /api/session-control/reload` | Relaunch the agent process of an idle session the caller created, through `chat_handlers.reload_slot_session` (shared with the tab menu's Reload session). The transcript is kept and gets one notice naming the caller, then one row once the respawn has ended: the agent is ready, it did not start (with the redacted error), or it starts with the next message (`_report_reload_respawn`). A message still waiting on the respawn gets that row. No row is added once a turn has answered after the reload notice (a reply, tool call or error card follows it): that turn already shows how the agent came back, and a respawn that ended late would put the row after it. Self, remote-crew and busy targets (turn running or starting, queued messages, sub-agents) are refused |
| `session_rename` | `POST /api/session-control/rename` | Set the caller's own title or a target's through `chat_title.apply_manual_title`, the sidebar rename's code, after `authorize_target` with `allow_self`; a scheduled run's own session is still refused as `unattended_target`. The title is final (`_TITLE_ORIGIN_USER`). An empty title, one over 200 characters (before or after `_scrub_text` redaction, which lengthens credential-shaped text into markers), one with no character that renders (only whitespace, characters `terminal_safe._is_invisible` reports such as zero-width, variation-selector and Hangul-filler characters, or the blank Braille pattern U+2800), one containing U+2800 anywhere (scanning normalization keeps it, so it could split a secret past the redactors), or one with a control character or any text-direction control (embeddings, overrides, isolates and the U+200E/U+200F/U+061C marks), or any other `Cf` format character except U+200C/U+200D and the tag characters U+E0020..U+E007F that spell flag subdivisions (`_is_allowed_format_char`; the tag block's other `Cf` character, U+E0001 LANGUAGE TAG, is refused; its unassigned code points are not `Cf`), is refused with `invalid_title`; if the history write fails the live slot keeps and broadcasts the new title (best-effort, like the sidebar and channel renames; the next full save writes it) and the verb answers `title_persist_failed` (500) instead of `ok` |
| `session_generate_title` | `POST /api/session-control/generate-title` | Regenerate a session's title through `chat_title.generate_manual_title` and `chat_title.apply_regenerated_title`, the sidebar "Regenerate title" code: one awaited titling-model call; the result replaces the current title (a hand-set one included) and stays auto. After `authorize_target` (no `allow_self`), the target must be one the caller created (`not_creator`, 403) for every caller class. One admitted call per target per `create_rate_limit.WINDOW_SECS` (300 s) through the shared creation limiter keyed by the target slot, stamped before the model call (`title_rate_limited`, 429). After the model answers, the slot identity and closing flag are checked (`target_replaced`, 409) and `authorize_target` runs again synchronously; then every field is assigned before the first await, as `session_rename` does, and the save only makes that change durable. The save passes `still_current` (slot identity), so `_persist_title` refuses the write under the history lock when the slot left its key, and the verb then answers `target_replaced` (409) rather than overwriting a successor's saved title. A rename that landed during the model call wins (`changed: false`). If the history write fails the live slot keeps the title and the verb answers `title_persist_failed` (500). The sidebar push is skipped when the slot left its key during the save |
| `session_close` | `POST /api/session-control/close` | Close (archive) another session, or the caller itself, as the tab ✕ does — heavier than stop, and recoverable rather than a delete. The route is not replayed: the tool posts once, and a repeat answers `target_not_found` once the first close lands (with `crew`, `crew_target_not_dispatched` once the hub has dropped its dispatch record, or the crew's own `crew_slot_not_found` for a slot an open item still binds). A lost reply (the teardown outlasted the client's wait) is therefore reported with `mcp_session_once.lost_reply_error` as an unknown outcome that tells the caller to look for the target before closing it again, never as a refusal. A target with running background jobs at the close's point of no return answers `background_jobs_running: <n>` too (with `crew`, the count the crew's own `DELETE /api/chat/slots/{slot}` answered), and the tool names that count without claiming the jobs stopped: a tab reopened on the same session keeps them. A target that holds a message the person typed there, still queued or in the running turn, is refused `person_message_open` (409) and nothing is closed (`dashboard/person_message_open.py`, read at the gate and again at the point of no return); a session closing itself is refused only for one that still waits (queued, or a steer its turn has not taken in) |
| `session_revive` | `POST /api/session-control/revive` | Bring an archived session back into the live sidebar, as clicking it in the History tab does — the mirror of close, optionally filing it into a folder |
| `session_history_list` | `GET /api/session-control/history` | List the archived sessions the caller could revive, newest first, optionally narrowed to one folder; every row passes the same containment and ownership fence `session_revive` applies |
| `session_send` | `POST /api/session-control/send` | Deliver a message that another session runs as its next turn, or cut it into the turn already running (`steer`) |
| `session_broadcast` | `POST /api/session-control/broadcast` | Deliver ONE message to the named `targets`, or with `all: true` to every session the caller created, in a required `queue` or `steer` mode, reporting the outcome per target; a call that selects neither, or both, is refused |
| `session_status` | `GET /api/session-control/status` | List the sessions the caller stood up and what each is doing, with the roster taken from the crew log's session tree so a session that is gone still appears; a live row's `activity` names the turn, running or queued sub-agents, workflow, synthesis, preparation, compaction, background job or automation it owns |
| `session_adopt` | `POST /api/session-control/adopt` | Take another session under the caller in the session tree, keeping the parent it had on record; refused when the target is already above the caller |
| `session_handoff` | `POST /api/session-control/handoff` | Make another session the manager of a target the caller manages, so the verbs that run the target answer to the new manager; `_created_by` does not move |
| `session_release` | `POST /api/session-control/release` | Let a session the caller holds, or the caller itself, out from under its parent; the released session keeps its own subtree |
| `session_read_message` | `GET /api/session-control/read` | Read another session's transcript tail + liveness; `running` covers all current session-owned execution and `activity` names which kind, `turn` for the model turn itself. `typed_by_person` marks a row the gateway recorded as a person's (`history.HUMAN_TURN_META_KEY`), and the tool lists those rows above the transcript, because a row's own text proves nothing about who wrote it. A typed row left out of a long reply is named there with the `since` that reads it. A conductor keeps what such a row asked its worker for; that is a prompt rule, not a check |
| `session_summary` | `GET /api/session-control/summary` | Read another session's cached intent summary + the same liveness fields as `session_read_message`, authorized as that verb is; never generates one |
| `work_dispatch` | `POST /api/work-ledger/record`, then `POST /api/session-control/create`, `record` again and `POST /api/session-control/send` | Create a work item, open its worker, bind it and seed it in one call ([rfc-work-dispatch](../../request-for-change/rfc-work-dispatch.md)). No route of its own: the MCP process calls the four routes in order as the caller, sends the seed only after `bind` succeeded and only to the key `create` returned, and on a failure names the step and closes what it made (session, then item). The step-1 create carries `dispatch`; `/api/work-ledger/record` strips it before schema validation and refuses `no_ledger` when the verified caller owns no ledger, so `work_dispatch` never opens one and only `kirocrew-work`'s `work_ledger_record` does (rfc-work-dispatch amendment 2026-10-28); not auto-approved. With `items` (or `retry_unbound`) it is one `POST /api/work-ledger/dispatch` instead (the `items` description states the tool gate's path bound, `tool_paths._TARGET_PATH_MAX_PATHS`, so a batch naming more paths goes in several calls): the gateway creates every item from the `{{name}}` templates as marked dispatch creates, answers with counts and the items not created (and, since the tool always sends the batch's size as `forecast_n`, the agent budget's forecast for the items it created, which the tool prints as one line: a forecast, not a grant), then opens, binds and seeds the sessions in the gateway, up to `BATCH_START_WIDTH` (4) at once across every batch, first come first served (one start lane for the gateway; a conductor at its own live-session cap waits for a seat before it enters that lane, so it holds no other conductor's starts, and checks the seat again inside, counting the seats its starts in flight hold until their create returns: a seat another of its own starts took meanwhile sends it back to wait, up to `SEAT_WAIT_MAX_SECS` (1 h) in each wait, after which the create's own gate decides; `dashboard/work_dispatch_batch.py`, the session-control verbs in-process as the caller, the record route's bind checks bar the ownership check the batch's own create satisfies; one start of an item runs at a time, so a second start of it reads the first one's bind and opens nothing, and the board's start record is appended by one start at a time), and writes a failed start on its item: a `decide` for `note_start` (the start could not be recorded), `session_create` or `bind`, the setup-failure `blocked` report for the seed. A bind answered as refused, or that raised, is read back: bound to its worker means it landed and the seed is sent; else the session is closed (a close that fails is named in the decide, as is a session a stopping gateway could not close). The route reads back a create answered as refused, or that raised, by its minted id: one that landed is counted created and queued; a failed rewrite of the stored plan is logged, never a 500. A read-back that cannot itself be read is not taken as an answer: the bind's session is left open with a decide saying its outcome could not be read, and the create stays in the stored plan (retry_unbound starts it if it exists) and is named not_created with the same words. An item whose report file is in a scratch folder is named not_created too (`acceptance_path_in_scratch`), and the others start. Once the gateway is stopping (`shutdown_event`) the queue starts nothing more and a start that has not bound yet ends not started (no `decide`, its new session closed); the check is the last step before the bind, so only a bind whose own await crosses the stop is started, and that item keeps the seed path above; each of the up to 4 starts in flight when the stop lands ends by that rule. The gateway start's `restart_unstarted` starts the rest again, and its orphan sweep carries on a start a gateway kill cut between its bind and its seed ([learn-cron-dashboard](learn-cron-dashboard.md)). An automated start waits no fixed time: one begins once no person's turn is being built, at most `cpu_lane.THREAD_HOLD_MAX_SECS` (2 s) later (`cpu_lane.background_place`), and the turn each seed queues is admitted by the agent budget and placed by the engine allocator, as every other session's is. A one-item dispatch is the four calls above, made by the `kirocrew-dashboard` MCP server; with the runtime fabric on that server runs under the shared MCP daemon, whose death cuts it between two of them. Its session create therefore carries the seed (`dispatch_seed`, beside `ledger_item_id`), and `dispatch_handover_fabric` looks once, `HANDOVER_SECS` (120 s) later: a worker that still holds no message, on an item still open and still its own or unbound, is bound and sent its seed by the gateway. A dispatch that was only late goes on after that: its bind is refused `worker_already_dispatched`, which its tool takes as bound, and its seed names the item (`ledger_item_id` on the send), so the send route answers the hand-over's own reply with `already_sent` and delivers nothing (`send_own_seed`; both sends hold the worker's lock, so neither depends on which comes first or when). What was sent is kept with the worker's open chat, in memory. The dispatch is also stored as a batch of one, so after a gateway death in that window the restart's passes above carry it on |
| `session_queue` | `POST /api/session-control/queue` | List or move queue entries on a session the caller manages (its creator until `session_handoff` names another manager; with `agent.session_manager_chain` on, any manager up the line); move reaches only entries the caller queued (sender stamp), and a move earlier may pass only the caller's own entries |
| `session_run_queued` | `POST /api/session-control/run-queued` | Run one entry the caller queued on a session it manages now, through the queue card's Run-now path: a running target is stopped cooperatively with the entry promoted and marked chosen (the turn's end drains exactly it, past the sub-agent hold) and the rest of the queue kept; an idle one dispatches it, refused `queue_held` while an edit or teardown hold is on. Same manager fence as `session_queue` and its rule for which entries qualify, but unlike a move it puts the caller's entry ahead of a person's waiting message |

`session_adopt` and `session_release` reshape the session tree, so both go
through `authorize_target` like every other verb and add tree checks of their
own. Adopt refuses 409 `would_cycle` when the target is an ancestor of the
caller, and 409 `tree_unavailable` / `tree_not_ready` when the tree cannot be
read. A reading that is incomplete only because spawns past a cap were evicted
(`TreeReading.spawns_only`), or a whole one marked `spawns_hidden` (a record left
while spares were evicted), still answers when the target, the caller and every
parent up their chains are nodes of the fold; `tree_not_ready` is then for a chain
that names a slot it holds no node for. That is with the runtime fabric on; with it off `_slot_tree_parent` answers as main: any incomplete reading is "tree not known" (`tree_not_ready`), and `spawns_only`, `spawns_hidden` and `_chain_held` play no part. Both also refuse 409 `target_replaced` when the slot under the target
key, compared by object identity after the final authorization, is a
different session from the one captured before the first suspension (a close
plus a same-key reopen); nothing is appended and a retry acts on the current
session. Release waives the self-target refusal (`allow_self=True`), since a
session releasing itself reaches no peer, and refuses 409 `already_root` or 403
`not_parent`. Both wait until the tree append is durable before answering, so a
takeover that never reached the disk is refused rather than reported. Once it
lands, each writes one display-only `notice` row in the target's transcript, as
a handoff does, after the lock and the fence are released: adopt names the
caller and the parent it replaced (that clause omitted when there was no other
parent), release names the parent it left. A verb that answered
`tree_write_pending` still writes the row, in the background, if that append
lands later. While the target runs a turn the row waits for that turn to end,
since a row under its open tool or chunk rows would stop the turn's backward
scans. The row is skipped when the target closed or another session took
its key first, and when a session releases itself (it is mid-turn on that call,
and its tool row records it). Neither
verb is in the conductor or member grant sets (`_CONDUCTOR_DASHBOARD_GRANTS`,
`_MEMBER_DASHBOARD_GRANTS`), and both are in `CHANNEL_AGENT_BLOCKED_TOOLS`.

Each row above is one row of `mcp_dashboard.TABLE` (a `mcp_tools.table.ToolTable`):
the row declares its route, its identity (`"strict"`), its descriptor and its
`_run_session_*` body. The table runs `_session_control_gate` before every strict
row, so a caller that cannot be verified is refused before any request is sent,
and the body finds the verified key in `ctx.caller_key` and sends it on every
session-control request it makes on the caller's authority. When `folder` is
given, or `session_create` looks up a `dashboard:` caller's own folder, the folder-filing reads of `/api/chat/slots` and `/api/chat/folders` carry
the frame's attribution key, and a folder segment the filing creates is written
under the tree-shaping gate's own strictly verified key. The body's dashboard
client refuses a route its row does not declare, so
a row's routes are the complete list of what its tool reaches: the Route column
above, plus, for `session_create`, `session_fork` and `session_revive`, the chat
slot and folder routes that file the new session.
`test_mcp_call_site_auth_coverage.py` checks every declared route against the
internal allowlists. `SESSION_CONTROL_TOOLS` is read off the rows
(`TABLE.names("strict")`), which is what keeps the gate, the channel containment
list and the registration tests' pinned set naming one set. A new session verb is
a new row in `_session_tools()` (`kiro_crew.mcp_dashboard_session_tools`), its body
(`kiro_crew.mcp_dashboard_session_runs`), and its schema in
`MCP_DASHBOARD_SCHEMAS`.

**A conductor's own archived worker is revived on send.** `session_send` from a
Bot's conductor (`mate_worker.is_conductor_execution` on its attested record)
to a session that is not open first runs `session_revive` on it, under revive's
own ownership fence (created by the caller AND named by the gateway-written
lineage) and with the fence the send was admitted under (`_carried_fence`, as on
every route), then sends in the revived conversation
(`session_revive.revive_own_archived_worker`). A send that opened the worker leaves
its caller patrolled, before the delivery and even when the delivery is refused, and
its reply names the patrol outcome ([monitor-architecture](monitor-architecture.md)). A refused revive, and every
other caller, keeps `target_not_found`.

**Two verbs here write into another session's conversation: `session_send` and
`session_broadcast`.** Reading returns a transcript tail, stopping cancels a turn
the way the Stop button does, creating opens an empty session, and sending
delivers a message that the target runs as its next turn. `session_queue` adds
no new content to the target: its `move` arm reorders an entry already in the
target's queue, and the queued transcript row that mirrors it, and only for
entries the caller itself queued, keeping a put-back group whole as the card's
reorder does (`session_control_queue._keep_put_back_runs`: an entry lands after a
group it would split, one of a group moved earlier takes the group along and one
moved later stays with it, and the reply's `position` is where the entry landed).
A group a Run now split stays as its parts, because joining them could carry an
entry past one the `move_blocked` gate never checked.
It has no `cancel`, because a queued send to a
ledger-bound worker can already be the recorded hand-back. `move` takes the queue
card's own path (`PUT .../queue/order`): the change
lands in memory, the same tab frame is broadcast, and the periodic flush saves
it, so the verb makes no durability promise the card does not. Nothing in
`queue_target` suspends between the gate and the reply. `session_run_queued` adds
no content either: it runs an entry the caller queued, and only which entries
qualify is `session_queue`'s rule: unlike a move (`move_blocked`), it puts the
caller's entry ahead of a person's waiting message, by design. It
shares the queue card's Run now steps with `POST /api/chat/slots/{slot}/interrupt`
(`turn_stop._interrupt_claimed_turn`, `_dispatch_run_now_idle`,
`_decline_compacting_interrupt`), so the two cannot drift. On a running target it
marks the promoted entry `RUN_NOW_CHOSEN_KEY` (process-local, on the entry itself);
`_start_next_queued_turn` runs a marked entry first with the sub-agent hold
bypassed, as the idle Run now does, so the turn's end runs exactly that entry and
the mark ends with it. The drain skips the mark while a teardown or edit hold is on
(it applies once the hold lifts) and for an entry a person has since edited
(`queue_entry_is_user_origin`). A person's later Run now on another card of a
RUNNING target clears the mark (`clear_run_now_choice`), so their choice runs
first. On an idle target the verb refuses `queue_held` under either hold, because
the shared dispatch passes both only for a person's own Run now. A compaction that commits after the probe leaves the entry
at the front unmarked and answers `compacting`, as the route does. Delivery is the
sharpest verb and is bounded accordingly: the body is redacted through
`sanitize_outbound` before it is persisted, it is prefixed with a `[sent by
session <caller> via <verb>]` envelope so the target's transcript can never
render it as something the person typed, and channel agents are blocked from it
outright.

**What a turn sends takes no more of the target's Trust or YOLO than the turn itself
does.** A turn that follows no chat mode (a Dashboard card's, an app's, a messaging
channel's, another dashboard user's, or one such text was steered into) hands that on,
and so does a Slack reply's turn on a scheduled job's session; the owner's own turn in a
Discord or Telegram direct message does not:
the turn its message starts, or steers, in the target follows none either
(`dashboard/outside_text.sender_is_outside`, carried as `session_deliver.Origin.outside_text`).
`send_to_target` reads it once, before its first await, and `broadcast_to_targets` once for
the whole audience, so the sender's next turn cannot answer for this one; every arm then
says it: the started turn, the queue entry (`OUTSIDE_TEXT_META_KEY`), the steer, a steer held
for a tool boundary, and the queued copy of a steer that could not be delivered. An idle
chat, a scheduled job and the owner's own turn send as the crew. Only text the calling
session's turn wrote is read this way (`_TURN_WRITTEN_VIAS`): a workflow script's send
belongs to its run, whose caller passes `outside_text` itself.

A send from a work-ledger conductor to the worker it bound also hands that
worker's waiting item back (`work_ledger.read_send_handback` before delivery,
`stamp_send_handback` after). It writes only when the target's binding resolves
to the caller, the item is `blocked`, `question` or `done` with no `reason` (a
report with `approval` / `needs_human` waits on a person), and no `decide` has
answered its last report yet. A `done` also needs no standing `ask` record and a
verdict other than `pending`, since either one means it is waiting on a person or
an evaluation and there is no fix to steer. `done` is included because the
`decision` event lets the worker's next `done` pass `ledger_wake.repeats_status`
and wake the conductor that steered it. Under the board lock it re-reads the item and writes only
if that report is unchanged, so a report filed while the message was in flight
stays the conductor's move. The decision is the message redacted through
`safe_work_fields`, clipped to `MAX_DECISION_CHARS` with a marker, and recorded
through the same `decide` pipeline as `work_ledger_record`. The stamp is
best-effort: a skip or failure never fails a delivered send.
`session_broadcast` makes the same hand-back for each target: read right before
that target's delivery and stamped only after it succeeded, so a fleet relay after
`done` lets each worker's next `done` wake the conductor as a `session_send` does.
Each waits at most one per-target allowance inside the delivery budget below: a
read leaves the delivery its whole allowance, and a stamp still writing when its
wait ends finishes in the background.

`session_broadcast` is not a second delivery path. It resolves an audience and
then calls `send_to_target` once per target, so every bound above holds per
delivery unchanged — the same gate, the same containment snapshot, the same
queue-drain re-check — and a broadcast can reach nothing a sequence of
`session_send` calls could not. What it adds is the audience rule and the
reporting contract: the `all: true` audience is the caller's OWN created sessions
(`broadcast_audience` reads the same `_created_by` field the ownership fence
reads, so it is a subset of what the fence admits by construction), deliveries
are SEQUENTIAL rather than gathered, one target's refusal is COLLECTED as a row
instead of aborting the rest, and the audience is capped at
`input_bounds.max_broadcast_targets()`: `MAX_BROADCAST_TARGETS` (50) with the runtime fabric off, `FABRIC_MAX_BROADCAST_TARGETS` (256; the worst-case request budget is 256 x 5 s + 10 s) with it on. The `targets` schema is built at import, before the switch is frozen, so it carries 256; off, `fabric_fields.narrowed` bounds it at 50, so the tool refuses a 51st target before any request, as on main. The route and `broadcast_to_targets` refuse past the bound in force, before any delivery. An over-cap request is refused rather than
truncated — a silently-cut broadcast is one the caller believes reached everyone.
That cap sits at `MAX_SLOTS_PER_CREATOR`, the default per-creator slot cap, and
must never fall below it: the `all: true` audience is bounded by the per-creator
slot cap and by nothing else, so a lower broadcast cap would make that path refuse
an audience the caller never chose. An owner who raises `session.max_per_creator`
above the broadcast cap accepts that refusal for a creator holding more sessions
than it: `all: true` then answers `too_many_targets`, whose message tells the
caller to send to a named subset, and `targets` lists of up to
`MAX_BROADCAST_TARGETS` each still reach every session. Reaching the whole set always takes an explicit `all: true`: a `targets`
that is absent, `null` or empty selects nobody, because Kiro CLI drops an empty
list from a tool call and the server cannot tell it from an omission. A call with
neither `targets` nor `all: true` is refused `target_required`, and one with both is
refused `audience_conflict`, each before anything is sent. The tool runner
refuses a call that names neither before it sends a request, because a gateway
older than the tool reads a body without `targets` as every created session; an
explicit `targets: []` is forwarded as given, since that older gateway refuses it.
A session that still holds the old tool text is refused once and told to pass
`all: true`. An explicit list is
bounded at the ROUTE — both its length and each element's — before any name is
resolved, because resolution is per-name work and
the MCP schema's `maxItems` does not bind a caller that reaches the route itself.
The `mode` argument (`queue` | `steer`) is required with no default, because the
two are different instructions and defaulting either way silently substitutes one
for the other across a whole fleet.

Sequential delivery is what makes a per-delivery bound part of the contract
rather than a refinement of it: one target that never answers is one target that
starves every target behind it, and the steer arm suspends on the kiro-cli RPC
with no ceiling beneath it, so a wedged session can outlast any request budget.
Each delivery therefore runs under `BROADCAST_TARGET_ALLOWANCE_SECS` and is
cancelled on expiry, yielding a `delivery_timeout` row and continuing.

The bound wraps the whole `send_to_target` call. Cancellation can therefore land
at `await asyncio.to_thread(sel)` or `await prewarm_enabled_check()` before
`authorize_target`, as well as at the hand-over await: the steer RPC after the
text was registered, or the plain send that may drain the target's queue and
start the text itself.
The delivery records its own progress across the cancellation boundary with ONE
marker: that it entered the hand-over await, set before any later await can run. The
timeout handler combines that fact with the original slot:

- Cancellation before authorization never reaches the marker, so the delivery
  provably did not reach hand-over and re-sending the same text is safe.
- Cancellation once the marker is set is ambiguous: inside the hand-over await and
  after it returned are indistinguishable, and a second marker for the return
  could only be set once this one already was, so it would separate nothing. Both
  rows say the outcome is unknown and warn that re-sending
  could execute the instruction twice.
- A matching `_pending_steers` or queue entry remains useful evidence that the text
  may still run, but empty containers cannot distinguish a never-started delivery
  from one whose consumed state was cleared as it progressed.
- A missing or replaced original slot cannot be inspected safely. The row says
  the outcome is unknown and gives no re-send advice.

No timeout row claims that the message was delivered or that it certainly ran.
The target-level `cancelled` audit remains limited to an authorized delivery;
cancellation at either earlier await records no target permission decision.

A cancelled delivery leaves the pre-RPC audience fence on the slot unpopped,
which withholds that turn's cross-surface reply legs for its remainder:
fail-closed, and the correct
direction for a delivery whose authorization stopped being re-checkable.

A full audience of slow targets takes `MAX_BROADCAST_TARGETS` x
`BROADCAST_TARGET_ALLOWANCE_SECS` (250 s), longer than kiro-cli lets one MCP tool
call run (`KIRO_CLI_MCP_TIMEOUT_MS`, 120 s). A call cut off there returns no
report, so its caller's retry would deliver to every target again. The backend
therefore runs the fan-out inside `BROADCAST_DELIVERY_BUDGET_SECS` (that deadline
less two `BROADCAST_RESPONSE_MARGIN_SECS`, both in `validation_parts.input_bounds`)
and starts a target only while a whole per-target allowance is left in it. Each
target it does not start gets a `broadcast_out_of_time` row with `not_sent: true`,
saying nothing was handed to it and sending to it again is safe. The MCP tool waits
for the budget plus one margin, and its reply names those targets so a retry goes
to just them.

`session_status` is read-only and is the roster half of the same picture. It
answers a question no source can answer alone: live slots know what is RUNNING
but forget a session the moment it is closed or lost with its process; the crew
log's session tree (`session_tree_projection`, an in-memory fold, no I/O) is
DURABLE and gateway-attested, and receives a created child's edge
(`session/spawned` on the creator's log) before the child's birth record is
written (one of a create or fork that then fails is taken back: a second entry marked
`withdrawn`, `fabric_session_create.take_back_edge`); persisted transcript metadata records `created_by` at birth, but is a
weaker, agent-editable source. The union is the
answer, and every row names the sources that placed it (`crew_log`, `history`,
`live`, joined with `+`). The history source skips a birth record with no title
and no message, the never-used test Older Sessions applies
(`history_search._has_user_content`): such a session is listed only while a live
slot or a crew log edge places it.

A live row also carries `process`: `live` while the session manager holds its
process (`SessionManager.has_session` on the slot's effective key), `released`
when it holds none (the idle sweep stopped it, or it never started); the
conversation resumes on the next send either way (`session_status.process_state`).
The MCP tool writes `released` on an `idle` or `queued` row's line, never on a
`working` one: a turn admitted to a released worker reads `working` before its
process exists.

The row's `status` separates `working` / `queued` / `idle` / `closed` / `lost` /
`unknown`. For a live row, `running` means the session still owns current execution,
not only a model turn: `activity` is a closed list naming `turn`, `admission`,
`subagents`, `subagents_queued`, `workflow`, `synthesis`, `preparing`, `compaction`,
`background_job`, `automation`, or `unknown`; `turn` is the actual model-turn fact,
and admission reads `admission`, never `turn`. `background_job` is a running KAS
task of the session in the background-task record (`BackgroundTaskStore.running_for_key`):
a KAS job keeps running between turns, so a worker parked on one is working, not
stale on the side board and to the work-ledger stall wake. It counts every job of the
session, also one started for an earlier item the session was bound to; attributing
jobs across a rebind is a follow-up.
With the Runtime Fabric on, the record also keeps its sessions by chat
(`agent_sdk/background_tasks_fabric.py`): a session moves where it is bound to a chat and
leaves where the record drops it. An answer about one chat then reads that chat's own
jobs, where the walk goes through every session the gateway holds a record of, and a look
over a board asks once per item. Whether a job runs is read from the job when it is asked,
so the count is the walk's in every state (`test_background_tasks_by_chat_fabric.py`).
A slot row's `running` (the sidebar's stalled count) and a peer crew's item copy
read the turn only, as they do for sub-agents and a workflow.
`subagents` includes actual outer run tasks through task completion, including
the inner done-to-report gap and remote or late cleanup after report settlement,
live follow-up watchers and unfinished owned terminal reports, even after the
completed run record is evicted or the run-id task index is cleared
(`SubagentManager.has_current_execution_for`, synchronous and loop-safe).
Parked spawn approvals do not count as execution: the outer task registers
ownership only once approval and start admission have finished, and the dashboard
excludes public rows marked `awaitingSpawnApproval` from its running-row probe.
`subagents_queued` reads only the manager's last published queue depth, independently
of execution: queued-only reads `queued` with `running: false`, and queued work
beside finalizing reports names both activity kinds and remains `working`.
`automation` alone remains idle with
`looping: true`, because the loop is between checks; every other activity kind is
working, and `unknown` fails closed to working for the status reader. The work
ledger uses the stricter positive-evidence half: known execution and queued
sub-agents suppress a false stale verdict, `unknown` does not, and only
the worker slot's model turn (`slot.turn_running`) can clear an unanswered
`needs_human` report. `session_read_message`
and `session_summary` return the same status fields as `session_status`. The slot
read (`GET /api/chat/slots/<key>`, `chat_api/slot_detail.py`) carries the same
`activity` list, read with `session_activity` on the event loop before its
off-loop render, for a caller that polls one session without these tools (an app
through `get_slot_history`).
`queued` means an entry will start on its own: a queue holding only
cards restored after a restart (`is_held_queue_entry`) reads `idle`, since those
wait for a person. A tree-backed row absent from the dashboard is `closed` or `lost`: the
roster records that a session the dashboard no longer holds still existed, and
its folded lifecycle says which fate it met. `closed` (carrying `closed_at`) is
the DELIBERATE tab close -- the worker finished and its tab was closed
(`session/closed` with reason `removed`, written by `_close_slot`); nothing is there to re-dispatch. `lost` is
the fail-safe default: a session gone with a turn still open, or whose newest completed turn did not end
cleanly (a deliberate mid-turn close cancels the running turn, whose `turn/completed`
carries an abnormal `stop_reason` and clears `turn_open`), unless the session closed
itself (`session/closed` carries `by: self`) and that turn ended by the close's own
cancel (`failed` with `CancelledError`, or `cancelled`): that turn is the one that asked
for the close, so the row reads `closed`; any other failed or errored last turn still
reads `lost`. A row is also `lost` whose only close
edge came from a process recycle (`reset`) or a `destroy`, or whose fold could
not be read -- the state a patrol re-dispatches. A history-only row is `unknown`:
its metadata proves the session was created, but does not claim whether it
finished or was lost. Splitting `closed` from `lost` is what resolves the
completed-versus-lost conflation; the split reads the lifecycle the
status fold already projects, adding only the optional `by` field. The persisted
field is already read by the member ownership boundary in
session-control authorization, so using it for an informational roster row asks
no more trust of it than the existing fence. It does not become crew-log lineage,
and its distinct `source` keeps that visible.

The response reports each durable read independently. `tree` is only the crew-log
fold's quality (`readable` / `incomplete` / `unreadable`); `history` is the
transcript metadata scan's quality under the same three values. Neither field
claims the combined roster is complete when the other source is degraded. An
`incomplete` scan makes its contribution a floor, while `unreadable` means it
contributed no rows. `history_omitted` counts transcript rows the scan itself
dropped at its bound. The UNION's own cut is a third, separate fact with a third
field: when the three sources together exceed `MAX_SESSION_STATUS_ROWS`,
`roster_omitted` carries the exact number of rows dropped, and it is zero when the
union was retained whole. The cut keeps the sessions open now first, then the
`lost` and `unknown` rows, then the `closed` ones, each group in key order, so a
closed, lost or unknown row is never kept in place of an open session and a
closed row is never kept in place of a lost or unknown one. The closed/lost fold
runs over every tree-attested gone slot before the cut so the cut can rank on it.
The cut must never be reported by degrading a source's
quality instead — that blames a read which completed and, since no source omitted
anything, reports nothing cut while rows are missing. The ownership fence applies to all rows and not merely to
the verb: a history candidate is admitted only when its persisted `created_by`
exactly equals the caller, and the workspace boundary is re-applied before its
title is exposed. A session created by another caller is absent. For an
ownership-fenced caller the persisted field is only a claim (a sandboxed shell can
write the line), so the candidate is kept on the creation-record terms
`session_revive` applies: only when the crew log's creation record
(`caller_access._creation_parent`) names the caller. A record naming another creator drops it;
no record to check it against (the crew log off or unseeded, or a session it does
not cover) drops it and makes `history` `incomplete`, because the caller may have
created it. The person's own tab is not fenced and lists the claim as
before.

**Delivery has two authorization moments, and both are enforced.** An idle target
with an empty queue runs the prompt immediately, under the authorization that
admitted it. An idle target whose queue already holds entries queues the prompt
behind them and starts the queue's drain, so it never runs ahead of an older entry;
the reply reads `started: true` only when the drain started this prompt. A busy
target QUEUES it, and the queue entry carries the containment that held at
admission (`containment_meta`); the drain recomputes those constraints and drops
any entry for which one is newly held (`newly_held_constraints`), so a target that
gains a channel mirror between enqueue and drain never broadcasts the delivered
text. The mirror half of that snapshot is an identity, not a boolean (a mirror
retargeted A→B keeps "mirrored" true while substituting the audience), and it is
composed from BOTH store accessors the delivery legs read — `get_mirror_link` and
`get_slack_link` — because the first shadows the second: it answers the explicit
`mirror` row alone, while the dashboard's slack-link binds its thread onto a
channel-born slot's own session key without touching that row. Read through the
mirror alone, a thread bound while an entry waited would leave the identity
unchanged and the drain would post into a room the admission never saw; the
composed identity reports it as `mirror_retarget`. That identity is a set of
rooms (`mirror_audience`), and the drain compares it as one: a room the admission
never saw — a retargeted mirror, a thread bound beside it — drops, while a room
that has since gone away (the thread unlinked, the mirror cleared) is a narrowing
that admits, because every room the delivery can still reach was admitted. The re-check is not specific to this module — a human-typed message into a
busy session drains through the same path — which is why it lives at the drain
rather than in each caller.

**A dropped queued delivery is reported to its SENDER, not only its target.**
`session_send` answers `started: false` when a busy target queues the message,
which on its own says the message will run later; every signal of a later drop —
the retracted queue card, the visible notice, the broadcast — lands on the
target's transcript, which the sender does not read. So the queue entry also
carries the sending slot (`send_origin_meta`, stamped at admission beside the
containment snapshot), and the drop appends a notice to the sender's own
transcript naming the target, the constraint that changed and an excerpt of the
dropped text (`notify_send_origin_dropped`); the SEL row names the sender as the
drop's `origin`. The stamp rides `meta` rather than a consumption callback
because `meta` is one of the keys a queued prompt is persisted with while a
callback-carrying entry is excluded from that write, so a callback would trade
the relay's survival across a restart for a notice that cannot survive one
either. A requeued steer keeps the stamp because the requeue copies the
admission dict onto the new entry's meta. Five cases deliberately produce no
notice: a human-typed entry carries no sender; a session that queued onto itself
already reads the target's own notice; a sender closed while the message waited
has no transcript left, and the SEL row is what keeps that outcome recoverable;
a reused slot key now holding a DIFFERENT occupant (`origin_tab` does not match
the slot's `_tab_id`) is treated as the sender being gone; and a structurally
exempt entry is never dropped at all. The report is
best-effort and does not gate the drop — withholding the message is the
authorization decision, and it must not depend on the notice landing.

**A deliberate discard reports to the sender too.** The drain is not the only
place a stamped entry leaves the queue unrun: a person cancelling its queue card
(`api_chat_slot_queue_cancel`) and a hard stop clearing the queue
(`stop_slot_turn`'s escalated branch) discard it as well, and the sender's last
word is still the `started: false` receipt. Both sites read the entry's stamp and
call `notify_send_origin_discarded` with their cause (`SEND_DISCARD_QUEUE_CANCEL`,
`SEND_DISCARD_HARD_STOP`), which appends a notice to the sender naming the target,
what discarded the message and an excerpt, and saying it will not run. The wording
names the discard rather than a constraint, because neither discard changes an
authorization. The recipient is resolved by the same check as the drop notice
(`_send_origin_recipient`), so the same four cases write nothing: no stamp, a
self-send, a closed sender, and a reused key held by a different tab. The hard
stop reports exactly the entries it takes off the queue, before the settle can
suspend; a send that lands during the settle stays queued and is not reported,
because it will still run. The same hard stop drops the turn's pending steers.
While `agent.peer_steer_loss_recovery` is on, the sender of a pending peer steer
that answered `steered` or requeued gets `SEND_DISCARD_HARD_STOP_STEER`: the
notice says the steer may not have run, since the turn may already have read it,
and that it will not be queued to run later. That covers a steer the key
admitted, which waits for its turn's clean end, and a peer's kiro-cli or KAS
steer its turn has not read yet. A steer still in its RPC is skipped, because it
answers unavailable and its sender queues it. With the key off a hard stop drops
every pending steer without a notice. Best-effort here too: the discard was
already decided by the person or the stop. An Edit of an earlier message
(`api_chat_slot_rewind`) discards the queue with the suffix it cuts, and its
commit reports each entry it takes off the queue with `SEND_DISCARD_QUEUE_CANCEL`,
the card's own cause; an entry queued after the rewind began is kept and not
reported.

**The stamp names a session, not a key, and does not survive a restart.** It
carries the sender's `_tab_id` beside its slot key and is omitted unless both are
present, because a slot key does not identify a session: a plain
`get_or_create_slot(name)` mints a fresh slot object on a free key and the
explicitly-named keys are deterministic (`cron-{job.id}`, `workflow-{run_id}`, a
channel's own), so a closed sender's key is handed to the next occupant, whose
link scope and audience are declared per creation. The notice therefore requires
the live slot's tab to equal the stamped one and otherwise treats the sender as
gone, which it is. `sanitize_restored_queue` strips the whole stamp, joining the
containment snapshot and the turn actor: those are read, but this one names a
WRITE TARGET, so a stamp carried back off the metadata line would append the
entry's own text to a session the editor does not own, with nothing that retracts
it. A delivery that outlives a restart and is then dropped reports to nobody while
the delivery itself still survives, which is the price of the stamp living in
`meta`. The channel counterpart, `CHANNEL_RECIPIENT_META_KEY`
(`channel_recipient_meta` / `channel_recipient_of` / `notify_channel_recipient_dropped`,
stamped by `dashboard/channel_handoff.py` for a message a channel conversation
queued into a resumed dashboard session), is stripped for the same reason with a
wider blast radius — it names a conversation on a network surface — and its notice
re-runs the outbound recipient check with the principal the channel authorized on
inbound before anything is sent (see [messaging](messaging.md#a-busy-resumed-dashboard-session-takes-the-slots-own-machinery)).

A send whose caller is the target's own creator (`_created_by` equals the
caller's slot key) also sets the target's in-memory `_reports_to_creator`. With
`_lineage_minted` it is the live witness the Bot worker report reads
([crew-mode](crew-mode.md), "A worker reports back on its own"): a child
restored after a restart reports to its Bot again once that Bot sends
it something. It is never persisted and grants no access.

**`steer: true` asks for a third outcome on a busy target.** Instead of waiting
for the running turn, the message cuts into it (`steer_into_running_turn`, the
same path the dashboard composer's mid-turn steer uses), so a caller watching a
worker go the wrong way can say so while the work is still in flight rather than
after it lands. The result names the outcome: `steered` for an injection,
`started` for a turn begun, and neither for a queued message.

A harness that can drop a steer it accepted (`steer_needs_loss_recovery`:
codex, claude, goose, pi and opencode) takes a peer's steer only when
`agent.peer_steer_loss_recovery` is on; otherwise the send-time steer arm answers
unavailable and the gateway holds the message as a pending steer
(`dashboard/deferred_steer.py`). The stream loop retries it at each tool boundary
of the same turn; the held attempt skips the key's refusal, marks the steer
delivered before the injection (`slot._deferred_steer_delivered`), and the turn's
teardown requeue skips a marked steer. A marked steer the Claude Code client only
buffered behind an open tool call, then dropped unwritten or had refused, or sent as a
queued prompt that ended with no receipt and is shown to have run no tool
(`held_steers_unsent`), loses its mark when the turn releases its client: the
teardown queues it and its receipt reads `queued@<time>`, and a hard stop tells its
sender it will not run. A queued prompt that nothing shows ran no tool, the default,
keeps its mark and its sender is told it may not have run; a person's is queued with a
note that tells Claude to check first what was done. That is the steer Claude works on
in a turn that ran a Workflow, one never answered, and one with a tool call among the
frames a failed turn reads after its end. On the Claude Code and Codex paths it is
therefore injected at most once and never queued back; on the Goose, request and
concurrent-prompt (Pi, OpenCode) paths a steer the adapter took just as its turn
ended is reported False and can run once more from the queue. A turn that ends
first hands the unmarked held steers to the queue, and the next turn starts in the
same hand-off, unless that hand-off holds the queue (a failed setup, the sign-in
hold, the sub-agent hold); the steers then wait there, and a later plain send, a
heartbeat prompt or an automation wake to the idle target starts the queue's drain
and never runs ahead of them. They join the HEAD of the queue, ahead of messages queued meanwhile and
in send order, as an unconsumed steer does; a held steer that a boundary of a later
turn finds is queued at the head too. A held steer that a later re-check
refuses, at a boundary (the gate refuses the sender, or the key resolves to another
session) or when its turn ends and the queue fallback refuses it, reads
`refused@<time>`, and its sender gets one `SEND_DISCARD_REFUSED_STEER` notice that
it was not delivered and will not run; a steer a hard stop discarded first keeps the
stop's one notice. With the key on, the peer's steer is held
as the composer's is: it counts as delivered only when its turn ends cleanly,
and the turn's teardown otherwise requeues it as a queue card that runs as the
next turn, so it can run twice.

While the key is off, a held peer steer injected into one of those harnesses can
still be dropped by the harness: its sender is told it may not have run and its
receipt reads `unconfirmed@<time>`, and the delivered mark
that stops a second run also stops a retry. A save writes each held steer that
is not marked delivered into the saved queue (`deferred_steer.saved_queue_entries`)
as the plain queued peer send the teardown would make of it, at the head in send
order, so a gateway restart hands it back as that queue card; a marked steer is
left out, so a restart never runs it twice. The held steers spend the saved queue's
count cap and byte budget (`MAX_DURABLE_QUEUE_BYTES`) ahead of the queue, so a
steer past them is left out of the save and logged. The live slot keeps its held list, and
a hold starts the queue write as a queued send does. Admission
closes at the start of each turn hand-off, so a steer sent while a turn ends is
queued for the next turn instead of held. A running target whose client cannot
steer (`supports_steer` false) queues the steer as a plain send; a target whose
turn has published no client yet holds it.

Two properties keep the steer arm from being a hole in the queued arm's checks.
The delivery happens NOW rather than later, which removes the queue's waiting
window and replaces it with a narrower one: the steer RPC suspends on
`stdin.drain()`, and containment can move under that suspension.

- **Containment.** The drain re-check exists because a queued prompt runs later
  than the moment it was authorized. Nothing suspends between `authorize_target`
  and the steer call, so the text is committed against the containment the gate
  cleared. Each of the three outcomes then closes the RPC's own window in the only
  way still available to it. A steer that could not be injected re-runs the gate
  before falling back to the queue, and a target that resolves to a different slot
  OBJECT is refused (`target_moved`) — by identity, not by key string, because a
  session closed and resumed under the same name compares equal while the delivery
  would land on the replaced object. A requeued steer becomes an ordinary queued
  entry and faces the drain's re-check, unexempted (see Provenance), and its
  admission stamp comes from the SEND's gate rather than from reading the slot at
  teardown. That distinction is the whole protection: the teardown runs past the
  RPC's suspension, so a slot read there folds a mirror linked during the
  suspension into the baseline, and the drain then reads the widened audience as
  one the authorization saw. A SUCCESSFUL
  steer cannot be recalled — kiro-cli has acknowledged consumption — so instead the
  containment holding at admission is compared against the containment holding
  after the RPC, and if a constraint newly holds, the turn is stopped. That is a
  cooperative cancel with `escalate=False`: one automatic decision, not a person
  who watched a stop fail to take. It matters because
  `_deliver_cross_surface_reply` resolves the mirror LIVE at reply-delivery time,
  so a mirror linked mid-turn is a real audience and not one fixed at turn start.
  The delivery is still reported as successful — it happened, and an `ok: false`
  would invite a retry that double-sends — with the constraint names recorded in
  the audit trail under `steer_stopped_on`.

  The stop alone would not be enough, because it reacts and the turn can finish
  first: `_deliver_cross_surface_reply` runs from the turn's own completion path and
  resolves the mirror LIVE, so a turn that completes inside the RPC's suspension
  publishes before any post-RPC check resumes, and a sent reply cannot be recalled.
  So the send also RECORDS the containment it was admitted under on the slot, before
  the RPC and synchronously with the authorization, and that record stays for the
  whole turn. The publisher then judges the fence at delivery -- the Slack legs
  through `cross_surface_withheld`, the channel-neutral leg on the one row it
  delivers to (`publication_withheld`, below): it
  compares the containment holding THEN against each recorded admission and withholds
  the cross-surface leg when a constraint newly holds.

  The decision lives with the publisher because that is the only moment it cannot go
  stale. A check the sender runs when its RPC returns says nothing about a mirror
  bound between then and the reply, and the reply is what reaches the channel. So the
  sender records and, on what it can see, stops the turn; whether the reply may be
  published is the publisher's question, answered in the same synchronous moment it
  publishes. A channel conversation resumed into the session records the same fence
  for a mid-turn steer of its own (`dashboard/channel_handoff.py`), without the stop —
  a human's own message clears no containment gate for a stop to narrow — so the
  publisher's question has one answer whoever cut into the turn. Its records are
  keyed by audience and capped at `MAX_PENDING_STEERS` (one per distinct
  containment snapshot per turn, never one per message; at the cap no fence is
  evicted and the message takes the slot's queue instead, refused only when that
  queue is itself full), where a peer delivery's
  are one random token each, popped by the sender on every outcome but a landed
  steer and a cancellation.

  Two consequences worth stating. An ordinary steer costs the channel audience
  nothing: the comparison is exact rather than precautionary, so a turn nobody
  interfered with publishes normally. And the record is TURN-SCOPED -- the teardown
  empties it unconditionally -- so one turn's withheld reply never judges the next by
  an authorization that was never about it.

  The record has a second writer, for the opposite direction. The caller-side
  admission gates -- `refuse_caller_surface`, which every targeted session-control
  verb passes, `_refuse_ineligible_creator`, which a creation (and a fork of the
  caller's own transcript, neither of which passes `authorize_target`) passes, and
  the work ledger's `_caller_key`, which every ledger route passes --
  stamp the CALLER's own containment on the caller's slot the moment they admit it
  (`record_audience_admission`), because what those verbs return -- a peer's
  transcript, the roster of created sessions and their titles, a brief or a ledger
  -- becomes part of the caller's reply and the same publisher resolves the
  caller's mirror live at delivery: a mirror gained, retargeted, or widened by a
  Slack thread between the admission and the publication would hand privately-read
  content to an audience the admission never saw, and a sent reply cannot be
  recalled. Written at the gates and never per verb, so a read path cannot be added
  without it. What is stamped is the containment of the very row the gate JUDGED:
  the owner-DM predicate answers a verdict (`judge_owner_dm` -> `OwnerDmVerdict`)
  whose `admission` is built from the one read its clauses evaluated, and
  `record_audience_admission` takes that object and has no read of its own -- a
  record built from a second read would describe whatever row was live at that
  second read, so a retarget landing between validation and record would be
  recorded as the admitted audience without having been judged, and the publisher
  would find live and recorded equal and publish the private read into the new
  room. Written only INSIDE a dashboard-runner turn -- under the identity the
  turn's admission phase (`_turn_admit`, in `dashboard/chat_turn/turn_admission.py`)
  publishes on the slot at turn start (`_active_turn_session_key`) and `_run_chat`'s
  `finally` retires in the same teardown that empties this record -- because that
  teardown is the only thing that clears it: a channel-born session's own turns
  run in the messaging driver, which sets no such marker and runs no such
  teardown, so an owner-DM conductor calling these tools from its channel turn
  would otherwise leave an entry nothing clears, and a later mirror change would
  make the publisher withhold the mirror leg of an unrelated dashboard reply on
  that slot. Nothing is lost by not recording there: the dispatcher publishes its
  own replies to the conversation the turn came from, and the runner's publisher
  is this record's only reader. ONE entry per distinct audience per turn: the key is the snapshot
  itself (`AUDIENCE_ADMISSION_KEY_PREFIX` + the containment snapshot), so a
  conductor polling a worker every few seconds re-records the same audience as a
  no-op and the record holds one entry per distinct containment state the turn
  passed through -- each a real change the publisher must see -- never one per
  call; there is deliberately no cap, because evicting an admission would turn the
  fail-closed publication gate fail-open. The publisher's question is unchanged --
  the containment holding at delivery is compared against every recorded
  admission, steer or gate, and the cross-surface legs are withheld when a
  constraint newly holds (`mirrored`, `mirror_retarget`, `linked`, ...), while
  the transcript keeps the reply -- but the channel-neutral leg asks it of the ONE
  row it delivers to: `_deliver_cross_surface_reply` reads the binding once
  (`_read_mirror_binding`), judges that row against the record
  (`publication_withheld`, the same comparison) and resolves its transport from the
  same row. Decided on one read and delivered from another, a retarget landing
  between the two -- the mirror-link writer runs off the loop, in
  `asyncio.to_thread`, so nothing orders it against two reads on the loop -- would
  be judged as the admitted DM and sent to the room that replaced it. The Slack
  legs keep asking `cross_surface_withheld` synchronously with their own sends,
  and each also judges the thread it CACHED at turn start as the room it is
  (`slack_publication_withheld`, the same comparison over a binding naming only
  that thread): the cached destination is not the live binding, so a thread
  unlinked mid-turn -- before a read whose admission therefore names no Slack
  room -- is in neither side of the live comparison while still receiving the
  reply; judged as a room no admission saw, it is withheld.
  Same exactness (a mirror that did not move,
  or moved back, publishes), same turn scope. A retarget is also refused outright
  at the caller's NEXT call, since every gate judges the current row; the record
  closes the window between the last admitted call and the reply it fed. It covers
  the newly admitted owner-DM mirror (retarget to a room) and the ordinary
  unmirrored tab (a mirror gained mid-turn) alike. Pinned in
  `test/test_session_control_owner_dm.py`
  (`test_a_read_records_the_readers_audience_so_a_retarget_before_publication_withholds`,
  `test_a_read_by_an_unmirrored_tab_withholds_a_mirror_gained_before_publication`,
  `test_every_admission_gate_records_the_audience_not_only_the_transcript_read`,
  `test_polling_records_one_audience_entry_per_turn_not_one_per_call`,
  `test_a_retarget_landing_during_publication_never_reaches_the_new_room`,
  `test_the_slack_legs_judge_the_thread_they_cached_not_the_live_binding`,
  `test_a_binding_that_moves_after_turn_start_is_judged_per_destination`).
- **Provenance.** Both arms hand over the same text: redacted through
  `sanitize_outbound` and prefixed with the
  `[sent by session <caller> via <verb>]` envelope, where `<verb>` is the tool
  that sent it. So an injected steer can no more pose as human typing than a
  queued delivery can, and a worker can tell a fleet-wide instruction from one
  aimed at it alone -- the same sentence means different things in those two
  cases. This is the
  property the composer's own gate protects by keeping app-authenticated sends
  off the steer path; here an explicit envelope answers it. A body opener
  shaped like the envelope (matched after NFKC with every `Cf` char dropped,
  behind any `Ps` bracket) is rewritten to `[quoted: sent by session`, so only
  the real envelope opens with the marker
  (`test_send_body_cannot_forge_a_second_provenance_envelope`,
  `test_neutralize_send_provenance_folds_invisible_chars_and_any_opening_bracket`).
  The gateway also captures the request's server-derived author before delivery and
  carries it through the direct, queued and steered rows. A turn changing state never
  changes a relay row's `meta.author`, a steer requeue keeps the same stamp, and a held
  steer persists it in the restart-safe queue entry.

  It reaches one level further down. `directive_user_origin` exempts a queue entry
  from the drain's LINKED drop because "the author typed into the session's own
  surface", and deriving that from the slot would be wrong because
  `steer_into_running_turn` has more than one caller (`session_send` is one).
  Provenance is REPORTED by the caller
  (`user_origin`) and recorded per in-flight steer, defaulting to false so a future
  caller cannot acquire the human's exemption by saying nothing. The composer keeps
  it; a peer's steer does not.

A steer is a delivery MODE, not a permission: `authorize_target` decides who may
send, unchanged, and a relay archive (`executor == "remote"`) stays refused with `relay_archive_read_only`
before either arm is reached. `steer` is strictly typed at both entry points (the
tool schema and the HTTP handler) and defaults false, so a caller that omits it
keeps the queue-or-run behaviour.

`session_create` earns its place on its own, not as the front half of a delivery
design: an agent that has just worked out that a job needs its own session can
open it pre-named and bound to the right agent, in the caller's workspace, and
hand the person a key they can read and stop. Without it the person does that by
hand -- new tab, retype the title, pick the agent -- and the two observation verbs
have nothing to point at that the agent itself put there. An optional `message`
seeds the first turn in the same call, through `send_to_target` -- the same
target gate, size limit, provenance and audit as `session_send` -- so a caller
never sends to a key it has not read back. A message `session_send` would refuse
is refused before anything is created; a delivery failure after the create is
returned next to the key, and the session is kept. A message never skips the
prompt `session_send` would get: when the user-level spec of the caller's runtime
template (never a project checkout's copy, which a cloned repository could plant)
auto-approves
`session_create` but not `session_send` (the conductors), through `allowedTools`
or `autoApprove`, or the spec cannot be read, it is refused with `message_needs_send_approval` (403) before any create.
A project-only template has no user-level spec, so it is refused the same way and
creates, then calls `session_send`. `session_create` is read with the
over-matching `mcp_refs.entry_reaches` (reading more refuses more), and
`session_send` with the strict `mcp_refs.entry_grants`: only the exact ref, `*`,
a bare `@kirocrew-dashboard`, or `@kirocrew-dashboard/<glob>` (case-sensitive,
`*` and `?` only) count as granting send. A bare `session_send`, `*_send` or `@*`
does not, since kiro-cli still prompts for them.

That reading is one function, `agent_specs.creates_without_send`, and it has two
callers: the refusal above, and the spec writer. Every spec written through
`auto_approve.write_governed_spec` (the conductors, the team lead, the worker and
the other service agents; not the default `kirocrew.json` or the heartbeat spec,
which hold neither grant) passes `auto_approve.govern_spec`, which after
filtering the grants appends one line to the prompt of a spec the function is true of
(`auto_approve.SEED_AFTER_CREATE_RULE`): "`session_create`'s `message` is refused
for this agent (`message_needs_send_approval`): create, then `session_send`."
So a conductor or team lead is told before its first dispatch, no charter
restates the rule, and a spec that gains `session_send` (a user entry) or loses
`session_create` (a ceiling) stops carrying the line on its next write. A fork is
the user's file and is not edited, and neither is a prompt kept in a file, an
empty prompt, or the managed prompt stub, which is matched by equality. An
agent outside the generated specs that auto-approves the create alone has the
tool's own description to go by: it states the condition once, with the code.
The server's `instructions` say the same: seed with `message` unless the prompt
carries that line.

`session_create` also takes an optional `folder` — a folder id or `/`-separated
human path, resolved with `chat_folder_create`'s `parent` semantics (missing
segments created, behind the same tree-shaping gate) — and files the slot as
part of creation. A path starting `./` resolves below the caller's own folder
(the top level for an unfiled caller), with the same mkdir -p walk and dry-run
preflight, so a conductor groups a task's workers in `<its folder>/<task>`
without knowing its own path. `/` names the top level. Both apply to
`session_create` and `work_dispatch` only: `session_fork` and `session_revive`
read `./` and `/` as any other path, as before. With `folder` omitted, the MCP tool files
the child in the folder the caller's own session is filed in, read off the
caller's `/api/chat/slots` row (`_inherited_caller_folder` in
`mcp_dashboard_caller_scope.py`), the way a fork lands beside its source; an
unfiled caller, a caller with no `dashboard:` row, a conductor mode tree and an
app-scoped caller inherit nothing, and a failed slot or folder read inherits
nothing too, so the create still opens the child at the top level. As for a fork,
an inherited folder deleted before the create reads it, or inside a Bot's home the
caller may not write into, files the child nowhere instead of refusing the create. A Bot's
conductor still files through its home rule: an inherited folder inside its home
is kept, any other gives way to the home. The create reply carries the
`folder_id` the child was filed in, and the tool names the folder only when it is
the one it sent. `work_dispatch` creates through the same
path. The routes keep their filing rules: a code channel's conductor and a Bot conductor
still get their own filing rule from the create route, and the person's own
New chat never reaches this tool. No dispatcher spec grants a folder verb or
passes `folder`: conductor and Bot guidance creates workers without it
(rfc-crewmate-workers-under-the-crewmate.md, Design 6). Filing is
part of creation rather than a second call (`chat_folder_move_session`), because a
folder deleted between two calls would leave the session unfiled with the create
already done. The handler assigns `folder_id` inside the same synchronous window
that configures the slot, holds `suspend_slots_push` across the whole
allocation-to-persist span (so the slot's first broadcast frame already shows it
filed, and a slot whose birth write fails is never broadcast at all), and
carries the placement in the persist-at-birth metadata, so no caller or client
ever observes an unfiled session and the placement survives a restart.
An unresolvable folder refuses the whole create — nothing exists yet, so refusal
loses nothing — existence is confirmed read-only under the folder-store lock
(`read_folders`) before the allocation, and the move path's Model-B un-hide runs
only after the filing has landed, so a refused create leaves no folder-tree
mutation behind.

Filing into a folder also gives the child that folder's nearest inherited project
directory as its project, as dashboard-native creation does; the workspace and
memory boundary stay the caller's. Without a folder project the child takes the
caller's own project, re-validated (absolute, existing, not a sensitive path),
and the workspace default when the caller has none
(`_inherited_project_dir` in `session_create.py`). An invalid folder project refuses the create
with 400 `folder_project_invalid`, and a folder whose project changes while the
creation is in flight refuses with 409 `folder_target_changed`.

A folder the child INHERITED only files it. When `session_create` names no
`folder` and files the child in the caller's own folder, the MCP tool sends
`folder_inherited: true` with that `folder_id` (a non-boolean is refused 400
`invalid_field_type`), and the route takes the project directory from no folder:
the child keeps the caller's project, as a create with no folder always did, so
a conductor that switched to a worktree still sends its workers there, and an
invalid project on the inherited folder refuses nothing
(`session_create_folder.py`). If a Bot conductor's home filing re-files the
child home, the home supplies the project, as before. A code channel's conductor
keeps its channel rule. A folder the caller names, the caller's own included,
still supplies its project.

A caller inside a conductor mode tree — a chat that turned conductor mode on, or a session
such a chat dispatched (`crew_mode.slot_in_turned_on_tree`, the rule the slot
list stamps; see [crew-mode](crew-mode.md) § conductor mode) — files nothing: the
chat is the person's one entry for the whole crew. `session_create` with a
`folder` still resolves it (an unknown or ambiguous reference is refused, no
path segment is created), gives the child that folder's project directory, and
leaves the child unfiled; the reply carries `folder_ignored: "crew_mode"` when
a folder was named and `crew_mode: true` whenever the caller is in such a tree.
`session_fork` from such a caller clears even the folder the source transcript
carried before the child's first save and answers the same two fields.
The MCP tools' replies say "unfiled (this chat is in conductor mode)"
so the agent does not report a filing that did not happen.

`session_create` also takes an optional `agent_kind`, with one value: `template`.
It is the selection namespace for `agent`, and it exists for the one case a bare
`agent` cannot express: a shared template that a crew member of the same name
shadows. Name-first resolution (the kind omitted) selects the member, and a
caller that may not bind that member's private store is refused
`memory_delegation_denied` even when it wanted only the template. The stock
`kirocrew-worker` is such a name on installs where the pre-0.8 enrol-on-mount
agent sync registered it as a crew member with its own V2 store (a binding that
is immutable by design, so no setting undoes it): a conductor running as a crew
member's DM thread on the shared store, or a child a parent conductor created,
could not dispatch it. `agent_kind: "template"` resolves the template in
`resolve_agent_bindings(selection_kind="template")`, so the child takes the
caller's own store exactly as an unshadowed template child does (see "A created
worker receives one execution identity"). On an install with no shadowing member
the template kind resolves exactly what the bare name resolves — the resolver
skips only the alias lookup — so the goal conductor's charter and the
goal-conductor skill always pass it when they dispatch `kirocrew-worker`. The
route does not rely on the caller remembering: a bare `agent: "kirocrew-worker"`
with no kind is read as `agent_kind: "template"` (`_STOCK_WORKER_AGENT` in
`session_create.py`), so a model that drops the kind still gets the template on
its own store instead of the refusal. That default covers the stock worker's
name only; every other crew member named bare still resolves name-first. There is no `member` kind on this route: a bare
name already selects the member, so the value would only restate that
resolution. The kind is selection input, never authority, and every gate on this
route still applies. A stated kind requires `agent` (`agent_kind_requires_agent`,
400), any value other than `template` is refused `invalid_agent_kind` (400), and a
kind that does not resolve is refused `agent_unresolved` naming the namespace
rather than falling back to whoever answers by default. When a kind was stated,
the slot records the namespace the pick resolved in (`agent_kind`), and the
persist-at-birth metadata carries it, so an idle template child of a shadowed
name rehydrates in its namespace instead of re-resolving the bare name
member-first. The MCP tool's reply to a `memory_delegation_denied` refusal names
the two real remedies — re-send with `agent_kind: "template"`, or the owner's own
tab — and says the binding is not a setting, because the refusal's deliberate
terseness had left callers inventing a Settings control that does not exist.

The path walk itself never leaves an empty or duplicate folder behind. When the
`folder` path still has segments to create, `session_create` first posts the
same create with `dry_run: true` against the deepest folder that already
exists. `create_session(dry_run=True)` runs every gate up to the allocation,
including both slot ceilings, and returns `{"dry_run": true}` without minting a
slot or spending a rate-limit token. A refusal there is returned before any
segment exists. The rate window itself: with the runtime fabric off (`edition_locks.runtime_fabric_on`)
it is main's, 20 creates per caller per 300 s (`dashboard.session_create_rate` is not
read): a create past it, and a dry run that finds it full, is refused
`create_rate_limited` at the rate guard, and a create for the caller's own ledger item
counts like any other (`fabric_session_create.spend_create_rate` is not called then). With the
fabric on, a create past the window waits for room instead (it looks again at least
every second, so it takes a place given back within that) and an own-ledger dispatch
is not counted, once per item. The `session_create` route waits at most
`create_rate_limit_fabric.TOOL_CALL_WAIT_SECS` (60 s): room that would come later than
that is refused `create_rate_limited` at once, so no session opens after the tool call
that asked for it has ended; a dry run is refused then too, before the path walk writes
a folder. It does not queue behind a create of the same caller that may
wait longer. A batch start and a workflow have no such call and wait on. The place is taken before the create's own checks, so a
create refused before the rate guard (where main spends it) gives it back through the
route's and a batch start's refusal path (`release_ledger_exempt`), under the caller
key it was taken under, so a caller whose tab closed meanwhile gets it back; a workflow's
`open_session` refused that early does not. The folder endpoint refuses an agent caller (the internal
transport) a sibling whose trimmed, case-folded name is already taken under the
same parent, tested under the folder-store lock (`folder_name_exists`, 409). `PATCH /api/chat/folders/{id}` applies the same test, under the same lock, to an agent rename and to an agent reparent (`chat_folder_move` sends a `parent_id`-only PATCH), comparing the folder's resulting name with the destination's children; a write that changes neither the name nor the parent is not tested.
When the one colliding sibling belongs to the caller's own principal, the
endpoint returns it instead (200, `"reused": true` on the response only), so a
lost race resolves to the winner's folder in the same request. A twin owned by
anyone else is refused; the walk re-reads the tree once and then refuses rather
than forking a same-name twin. The browser keeps a person's freedom to name two
folders alike.

An app or crew-member agent may nest a new folder directly under the folder its
OWN calling session is filed in (`chat_folders.caller_home_slot`), even when the
person owns that folder, so a conductor the person filed in `Ops` puts its
workers in `Ops/<agent>`. The slot must be the caller's: an app's `_app` must
match, and a member's principal must be the one the chat gate stamped from this
request's verified key. The slot's `folder_id` is read under the folder-store
lock. The new folder is owned by the agent. Nowhere else in the person's tree
opens, and renaming, moving or deleting the person's folders stays refused. A
member's folder list adds that home folder and its ancestors, the path its own
`[FOLDER]` line already shows, so the walk resolves `Ops` instead of missing it.

A Bot is the exception, and keeps everything it creates in ONE folder of its
own (`dashboard/mate_folders.py`). Its home folder is a top-level folder
owned by `member:<store>` and marked `mate_home`; it is created on first use under
the folder-store lock (one per store, however many creates race), named with the
Bot's display name, and renamed when that changes: by the agent-update route on
a saved `display_name`, and by the next `ensure_mate_home` for any other writer.
The store is the link, so a rename never re-points it. Only a member identity
(an execution with a `member_id`) has a home; a legacy selection without one
files where it asks, as before. A folder a member caller
creates (`api_chat_folder_create`) at the top level, or under any folder outside
that home, is filed under the home instead (`home_parent_for_create`); one inside
the home keeps its parent. A create filed home out of an existing person's folder
with no `project_dir` of its own takes the project that folder inherits
(`home_create_target`), the same rule a conductor's re-filed session follows, and the
MCP folder-path walk reaches it through this route. A session a Bot's conductor chat opens
(`session_create`, `mate_home_filing`; the conductor is told by
`_conducts_for_a_worker`, the worker hand-off's own test, run off the loop
so it never schedules an installed-agents rescan) is filed in the folder it named when that
folder is inside the home, else in the home itself. A person's folder it named
still supplies the child's project directory, as in conductor mode (filing dropped,
project kept), and the late folder re-check compares that folder's project; a
named folder that does not exist, or one in another Bot's home, supplies
nothing and the home is used for both. Any other caller naming a
folder in a Bot's home is refused `mate_home_locked` (403), unless it runs on
that Bot's store (one of the Bot's own workers). Moves are fenced the same
way, refused `mate_folder_scope` (403) rather than redirected: a member caller
may not re-parent its home folder, re-parent any folder to outside the home,
move a folder from outside the home into it, since a person's chats filed there
would be locked in too (`api_chat_folder_update`), or file a chat outside it
(`api_chat_slot_folder`).
The home is also closed to everyone else, the person included, refused
`mate_home_locked` (403): the home itself takes only `collapsed` and `order`
(no rename, move, recolor, project or delete, from anyone), and nothing outside
the Bot may create a folder or chat in its subtree, file a chat into it or out of it, move a
folder into it, or edit or delete a folder inside it (`home_owner_of`,
`refuses_write_into`). The one exception is the person's delete of an EMPTY
folder inside the home, never the home itself (`delete_empty_bot_subfolder`), from the person's browser only: no child folder, no live session and
no saved cron job filing into it, checked inside the folder-store callback that
removes the row, and no archived session, counted first; anything else is
`folder_not_empty` (409). A cron store that cannot be read (503 `cron_unreadable`), or a
session store not listed in full whose listed chats show none there (503
`history_unreadable`), leaves the folder: its jobs or closed chats are unknown. An app or member caller, and any internal request (an
agent tool call, even in the person's own session), is still `mate_home_locked`.
The sidebar offers Delete folder on such a folder only while it shows it empty. Every writer of the folder tree applies this: the shared
create (`create_folder_record`, so the folder scaffold too) refuses it under the
folder-store lock (`FolderMateHomeLockedError`), the empty-folder cleanup never
lists a home, and lists a folder inside one only when it holds no live and no
archived session and carries no `project_dir` (the next worker filed there
runs in that repository), without the rest of the setting rule, since only the
Bot writes settings there, and only to the person's browser and never for a
`root` scope inside a home; any other caller keeps every folder in
a home (`removable_folder_ids`, `is_person_browser`), `session_fork`
and `session_revive` refuse a named folder in another Bot's home
(`refuse_foreign_home_filing`), a fork that would inherit its parent's folder
in a Bot's home the forker does not own (the person's Fork, or `session_fork`
by anyone but that Bot) is left unfiled (`inherited_folder`), a scheduled job
is saved with a chat folder there only when it runs on that Bot's store (the
cron create and update routes refuse it `mate_home_locked` (403), the `cron_add` /
`cron_update` tools refuse it the same way, and each records the
denial in the security event log, the Schedule form offers such a folder only
for a job that runs as that Bot, and the tab placement re-checks it at run time and records a refusal
the same way), and the name lookups that adopt an existing
folder (a channel's `session_folder`, the import arrival folder, Code Review
Sage's follow-up folder) never adopt one. Every route that refiles an EXISTING
chat checks both ends of the move with one rule (`refuses_refile`): the slot
folder PATCH (`api_chat_slot_folder`), a slot create that names an open slot
(`api_chat_slot_create`), `session_revive` against the archived record's folder,
and the cron update route against the job's current chat folder (with
`move_cron_job_tab` re-checking it), so none of them moves a chat out of a Bot's
home it may not write. Deleting the Bot releases its home:
after the delete succeeds, the agent-delete route drops the `mate_home` marker
from the home of the retired store's principal (`release_mate_home`, best-effort), so it becomes
an ordinary folder the person may rename, move or delete. Agent sync does the
same for each V2 store it retires (`installed_agents`). Nothing else unlocks a
home; a config read that finds no Bot never does. Accepted gap: a Bot removed
by hand-editing `config.json` leaves its home locked. The sidebar draws the subtree
the same way: no write in its menu, no new-chat control, no rename, no drag, no
drop (`isMateManaged`). The home and every folder inside it other than an empty
one open a menu, by right-click or ⋯, holding one item that opens the Bot on the
Bots page (`MateFolderOpenItem`). The item is disabled while no roster row names
the Bot, and in the IDE's embedded Sessions pane. Folders a Bot
made before this rule are left where they are. Pinned in
`test/test_mate_folders.py`.

`session_create` also takes an optional `model` — the model the child starts
on, pinned as the person's own pick in the model dropdown would be (same
pick-generation bump) and judged as `session_set_model` judges a pick
(`_child_model_pin`): the `_model_rejected_reason` guard, then a Kiro CLI alias is
stored as the harness's own id (`acp_id_correction`), then `_unserved_model_reason`
refuses an id the child's harness does not serve (no cached list, a registry id,
or a Claude Code child passes; an id the account cannot run is still withheld by
the first turn's cold start) — and an optional
`reasoning_effort`, one of the five canonical levels `session_set_model` takes,
pinned through the slot's effort setter and applied by the first turn's cold
start exactly as the effort dropdown's value is. An id the guard refuses fails
the whole create with `model_rejected`; a level outside the five fails it with
`effort_rejected`; both are checked before anything is allocated, and both ride
the birth metadata line (`model`, `reasoning_effort`) so an idle newborn keeps
them across a restart.

**Omitted, each takes the dispatching Bot's matching explicit pin.** A
Bot with a model or effort pin passes that value to a worker it opens unless
the worker fields say otherwise. The value is copied at creation and pinned on
the worker's slot the way an explicit one is, so a later edit to the Bot's
profile does not reach a worker already open. An empty Bot pin leaves that
half unpinned, so the worker's selected agent or the global default decides.
`create_session` resolves the caller's member record
(`_dispatching_crewmate`: the caller's protected execution record when it names
a `member` — by persisted id, else by selection name; a slot with no record is
no Bot, whatever its slot agent names) and fills
what the call left unsaid from `worker_session_defaults(record)`: the record's
`worker_model` / `worker_reasoning_effort` when set, else its own `model` /
`reasoning_effort`. `worker_model` is read raw, so `"auto"` is a real pin there
(workers on the backend default while the Bot stays on a costly model),
where the Bot's own `model` folds it to inherit. The Bot's own effort
carries over only while the workers run the Bot's own model: with
`worker_model` set, or a `model` named on the call, the only effort a worker
takes is `worker_reasoning_effort`, so a `max` chosen for an opus conductor never
reaches an `auto`, haiku or explicitly named worker model. With none pinned the
child's first turn resolves its effort as any session does
(`resolve_session_effort`: the child's own crew pin when it runs as a Bot,
else `agent.reasoning_effort`, else the model default), which is what the profile
card's "No level set" names. An inherited pin is also dropped when it cannot
follow the worker onto its harness (`_inherited_pin_foreign_to_child`): the
Bot's thread runs on `agent.member_acp_backend` and its own `model` was
validated there, while a child that is not the Bot's own worker runs on
`agent.acp_backend`, so that pin is dropped when the two harnesses disagree on
model-id namespace. The Bot's own worker runs on the Bot's backend
(`mate_worker.crewmate_worker_backend`; crew-mode.md, "The worker runs on its
Bot's backend"), so its pins are judged there; the profile's explicit
`worker_model` is validated for that harness (`PUT /api/agents/{name}`) and
crosses freely. A conductor's hand-off whose worker backend cannot carry the
worker's kit is refused `capability_harness_unsupported` before anything is
allocated. A slot with no execution record is no conductor, so its child
resolves as any other caller's does. Either pin is dropped when the child's
namespace advertises a list it is not on while another harness claims it;
`"auto"` always passes. When the
Bot's own model is dropped, the Bot's own effort that rode along for
it is dropped too; an explicit `worker_reasoning_effort` stays. A caller whose record is a
template — a dispatched worker running on its Bot's store — is not a
Bot and its own children inherit nothing (an id-less member's worker keeps
`member` as its selection, so there the template, read against
`member_template_id`, is what tells it apart); a caller that is not a Bot,
or a Bot with nothing set, leaves the slot on the agent's or the global
default, exactly as before. Nor does a child that is itself a Bot inherit:
an explicit `agent` that selects a member runs that member's own profile through
the crew-pin tier, and a copied pin would outrank it as a per-session pick. An
explicit argument always wins. An inherited model runs the same guard an
explicit one does (`_child_model_pin`), but a refusal there
is DROPPED rather than raised: a profile pin goes stale (delisted, display-only,
outside the account's entitlement, or an id only the Bot's own harness serves) without
anyone looking at it, and a hard failure would stop every worker the Bot
opens until someone edited the profile or named a model on every call. The child
then starts on the default, the reply carries `inherited_model_dropped: true`
(the tool reply says so in words), and the SEL record names the refused id. An
explicit model the guard refuses still fails the create with `model_rejected`.
The reply names which of the two were copied from the profile (`inherited`), as
does the create's SEL record; the tool reply calls them copied at creation, not
inherited, since the worker does not follow later profile edits. The decision is
[rfc-worker-model-inheritance](../../request-for-change/rfc-worker-model-inheritance.md).

The pair is set from the Bot's Profile card (**Worker model** / **Worker
reasoning effort**, `CrewProfileSettings`), written through
`PUT /api/agents/{name}` under the crew pin's own validators and shipped on
`GET /api/members` (not on `GET /api/agents`: the crew editor never shows them).

`session_create` also takes an optional `autocompact_pct`: the compaction
threshold the child starts with, set as the same per-session override the
context meter's "Auto-compact at" slider sets. It is checked before anything is
allocated, and before the dry-run return, so the folder preflight refuses it too.
The finite and range check is the slider route's own (`parse_autocompact_pct`):
a value outside `AUTOCOMPACT_PCT_MIN` to `AUTOCOMPACT_PCT_MAX`, infinity
included, fails the whole create with `pct_out_of_range`, NaN or an integer too
large for a float with `pct_not_finite`, and a non-number with
`invalid_field_type`. An accepted value is set on the slot and rides the birth
metadata line, which restore reads to re-seed the live gate. The session
manager's override map is seeded once that write lands, and only while the slot
is still the live one under its key. The write and the seed both run under the
slider's per-transcript `_autocompact_txn_lock`, so a slider move on the newborn
orders after them. Omitted, the child follows its agent's default, else the
global `session.autocompact_pct`.

`session_create` and `work_dispatch` also take an optional `backend`: the
harness the child runs on, spelled as `spawn_run(backend=...)` spells it
(`kiro`, `claude`, `codex`, ...), so a conductor can start each worker on the
harness that suits its task. The HTTP route checks it before anything else with
the spawn endpoint's own check (`messaging_api/spawn.py` `_requested_backend`),
so a pick that is unknown, not selectable under governance, not installed, or
installed after the gateway started is refused with that endpoint's codes
(`unknown_backend`, `backend_not_installed`, `backend_restart_required`, each
listing the backends that can start), and with no session made. A `kiro`
pick runs on KAS where a Bot's Kiro CLI pin would ([harness-parity](harness-parity.md)
H1). An enabled
`agent.acp_failover` chain may move it to a later member, and the reply says so
(`failover_from`). With `crew` (or a hub-placed `work_item`) it is refused with
`backend_with_crew`. `model` is judged against the pick (`model_rejected`), an
inherited Bot worker pin is dropped when it does not apply to the pick, and a
Bot's own worker is refused a pick that cannot carry its kit
(`capability_harness_unsupported`).

An accepted pick is stored on the slot (`slot.backend`, the stored spelling),
rides the birth metadata line and is restored with the slot, and is published to
`members.session_backend_pick`, an in-memory table by slot key. There is no
second selection gate: every allocation passes it to `select_provider_backend`
as `backend_override` (`chat_turn/model_fallback.py`
`_slot_backend_allocation_kwargs`, at the turn's claim and the eager start),
reset and compaction successors keep it through `allocation_identity`, and each
reader that works out a session's harness before it exists (selection
capabilities, the model checks, slash commands, the app-agent host check, the
autocompact hint, the warm brief wake, request_server, session transfer) passes
the same pick. A live session found on another harness at turn start
(`_live_session_off_slot_backend`) is reset onto the pick, and one that runs
another agent than the turn resolved (its agent twin,
`_live_session_off_slot_agent`, both in `chat_turn/model_fallback.py`) is reset
onto that agent: both arm `arm_model_switch_reset`, so an idle live session is
replaced before the claim and the conversation resumes, while a busy one, or one
with attached sub-agent runs, serves this turn and the armed retry replaces it
at the next idle point. The agent twin leaves alone a turn that resolved no agent, a
live session whose provider names no agent, and a crew member's session, whose
provider names the template `prepare_runtime` picked. The precedence is
the gate's: `spawn_run(backend=...)` > this pick > the Bot's own harness pin
(`agents.<crew>.acp_backend`) > the member-DM route > `agent.acp_backend`. A
`spawn_run` from such a session with no `backend` of its own, and not selecting
another Bot with `crew`, takes the pick as its own `backend` at admission, so a
queued run replayed after a restart and a `spawn_continue` keep it. The pick is
set only at creation; there is no verb that changes it later. A fork inherits
it: `_shape_fork_child` copies the parent's pick onto the child and publishes
it, and `_withdraw_fork_child` takes it out of the table when the fork fails.

The choice is behind the `session_harness` feature preview
(`dashboard.feature_previews.session_harness`, default off,
`session_harness_preview.py`), read per call. Off, `tools/list` drops `backend`
from `session_create` and `work_dispatch`, both tools refuse a non-empty one
before any write (`work_dispatch` before it creates the item), and the HTTP
route refuses a body carrying one with `session_harness_preview_off` (403)
before any other check, so nothing is created. Only creation is gated: a slot
already carrying a pick keeps running on it and hands it to its spawns and
forks, and `spawn_run(backend=...)` and a Bot's own harness pin work either way.

A new chat's backend is also judged against its agent's own file
(`session_control_parts/session_create_guards.py`, the reader a sub-agent run
uses: `subagent_backend_guards.start_guards`, which reads a Bot's own worker as
that Bot's merged worker spec). The agent judged is the one the new chat's turns
start: `requested_start_agent.requested_start_agent` of the agent its execution record runs
(`session_agent_selection.chat_record_agent`, a member record mapped as its turns map
it) and the slot's own agent, the same call its turns make. A record copied from a
caller with an empty template is judged as the slot's agent. When the backend does
not run a guard the file sets (a `preToolUse` hook, a tool limit) and
configuration does not give that backend (what the configured default, the member
route or a bot's own pin gives the asking chat, or the one the new chat gets when
the call names none; a backend the asking chat was itself created on is not one),
the create is
refused `backend_guards_unapplied` (409) before anything is created; the message
names the guards and the way forward. This path has no approval card. On a
configured backend the chat opens and one notice row says which guards do not
run, once per agent, backend and set of guards: in the asking chat when it has a
tab, else in the new chat. An agent with no such guard opens as before.

`session_create` and `work_dispatch` also take an optional `skills`: up to 32
skill keys whose triggers may fire in the new worker
(`kiro_crew.worker_trigger_skills`). Only `kirocrew-worker` and a Bot's own worker
take one; any other child is refused `skills_not_for_agent`. Each key is checked
before the dry-run return against the scope the child will have
(`worker_skills.trigger_skills_for_child`, through `child_skill_globs`, which
reads a Bot's worker from that Bot's kit by member id). While that scope's catalog
is still loading, validation refuses `skills_catalog_building` (503) and asks the
caller to retry shortly, with nothing created. Once complete, an unknown key is
refused `unknown_skills`, naming it, with nothing created. With no explicit
`backend` the scope is read as on a harness that lends no inherited skill trees,
so an unmapped Bot worker that runs on Kiro CLI can accept a key it cannot load;
that key never triggers. An empty list, a non-list and an over-long key are
refused (`invalid_skills`, `invalid_field_type`). An accepted list is set on the
slot (`slot.trigger_skills`) and rides the birth metadata line as
`trigger_skills`, a codec row that is set once and never cleared, like `backend`,
so restore brings it back, and a fork inherits it beside the pick
(`_shape_fork_child`). With `crew` the remote create refuses it as a
local-only field. What the list does at each turn is in
[context-management](../../architecture/context-management.md).

`session_create` and `work_dispatch` also take an optional `mcp_servers`: the MCP
server names the child may use (`kiro_crew.worker_mcp_selection`, checked by
`fabric_worker_mcp_servers.mcp_selection_for_child` before the dry-run return, so a refusal
creates nothing; `work_dispatch` then closes the item it opened). The rules:

- **Only narrows.** Each name must be one the child's spec gives
  (`worker_mcp_selection.offer`: `mate_capability_catalog.callable_servers` over the
  spec `automated_mcp_scope.read_child_spec` reads, which on KAS is the order KAS
  runs: a user-level spec of that name with only the switch-off keys of a checkout
  spec of the same name (`agent_sdk.worker_session_spec`), a Bot's worker over its own kit,
  narrowed by the caller's own selection), less any server an MCP config scope
  switches off. Names are exact: another case, a server the spec switches off, or a
  name it lacks is refused `unknown_mcp_server`, naming the valid ones. A named list
  on an agent whose derived spec cannot be verified is refused `worker_spec_stale`
  (on `session_create`, `work_dispatch`, `work_grant_mcp`, `spawn_run`,
  `spawn_continue` and `POST /api/taskrunner`; `worker_capabilities` answers 409
  with the same code).
  Duplicates are dropped. Nothing is ever added.
- **One list, everywhere it is shown.** `offer` is also what the conductor's
  `[WORKER MCP]` block, a narrowed child's not-given block, the reply's
  `mcp_servers_left_out` and `worker_capabilities` list, each over the spec its
  dispatch would read (so a server the config gained or lost by any route, even a
  hand edit with no rebuild, is listed as dispatch answers), and a grant
  (`mcp_grant_record.grant`) checks against it. Each is cut by the scope of the
  session that can give the names: the caller's own selection without its grants
  (`starter_scope`) for the block, `worker_capabilities`, dispatch and a grant; for
  the not-given block, the session's starter (`starter_ceiling`): the session that
  created a worker (`created_by`), a run's recorded parent, the run caller of any
  workflow session (`wf:`, `wf-pool:`, `wf-unpooled:`, `wf-worker:`, `wf-author:`).
  With no starter recorded (a session nobody created) the not-given block lists the
  session's whole offer. A task-runner step lists it too: its run persists the step's
  own record, not the caller's, so a run started by a narrowed session lists servers
  that session cannot name, and a re-run naming one is refused with the reason (a
  known limit). Known limit: after a handoff or an
  adopt the item's conductor is another session, so a worker's block still follows
  its creator while a grant is fenced by the conductor that sends it. A name is shown only as it is
  (`shown_names`: the catalog's plain character set, at most 128 characters, not an
  instruction); any other is counted, never shown cut, because a cut name is one
  dispatch refuses. A count past a cap says how to look one up
  (`worker_capabilities` with a query word) where the reader is a conductor.
- **Always kept: what a worker needs to talk to its conductor**
  (`CONDUCTOR_CHANNEL_SERVERS`: `kirocrew-work`, which carries `work_brief` and
  `work_report`, and `kirocrew-core`, which carries `skill_search`, `wait` and the
  rest a worker's prompt and briefs use). They are not names the list takes, and a
  Crew name of them in the list is accepted and dropped. Kiro Crew's other servers
  (`kirocrew-cron`, `-guide`, `-mate`, `-computer`, and the opt-in ones when a spec
  carries them) are named at dispatch or granted like any other, so `[WORKER MCP]`
  and the not-given block list them. `mcp_servers: []` leaves `kirocrew-core` and
  `kirocrew-work`. The kept set is by kind, in one place (`always_kept(agent)`): a
  goal conductor child (`CONDUCTOR_AGENTS`) also keeps `kirocrew-dashboard`, which
  carries the `session_create` and `work_dispatch` it exists to call. Nothing else
  needs the others mounted: the worker prompt names
  only `kirocrew-work` and `kirocrew-core` tools, `CONTROL_PLANE_SERVERS`' managed
  re-add in `session_mcp_servers` is filtered by the same switch-off set, and the
  worker spec on disk (its heartbeat freshness check and its cron grant rule) is
  unchanged.
- **Backends.** Allowed only on `SELECTION_BACKENDS`, an alias of
  `ACP_BACKENDS_MATE_WORKER_KIT` (kas, claude, codex, pi), whose per-session worker
  spec is captured live. Elsewhere a list is refused `mcp_selection_unsupported`,
  naming the backend and the ones that can carry it.
- **Where it lives.** The validated names are the child's execution record's
  `mcp_selection` (`ExecutionContext`; the record omits the key when there is
  none). Every reader narrows from it: KAS's projection (`narrowed_for_session` on
  the agent's spec, `narrowed_batch_with` on its engine sub-agent targets) and the array
  hosts' `session_mcp_crewmate._crewmate_worker_spec`. A withheld server's entry
  stays as `disabled: true` and its `@server` refs leave `tools` and `allowedTools`,
  so every projection withholds it as it withholds a person's switch-off; no grant,
  allowed tool or auto-approve is added.
- **Inherited.** `derive_execution` keeps it for a sub-agent run, a crew member
  target included; a narrowed caller's `session_create` child keeps it, and a list
  it names is checked against its own narrowed set. A narrowed session's sub-agent
  run, or a child it dispatches, on a backend outside the set is refused
  `mcp_selection_unsupported` (`worker_mcp_selection.run_refusal`, in
  `subagent_manager/run_turn.py`).
- **No list.** `DEFAULT_SELECTION` (`()`: the always-kept servers only) applies when
  any session opens `kirocrew-worker` (`DEFAULT_TEMPLATES`, decided by
  `worker_mcp_selection.takes_default`): a goal conductor's worker (`work_dispatch`
  included), a Bot conductor's worker on the template, and a worker any other agent
  opens; and to a Bot's own worker (`kirocrew-mate-worker`), so it mounts what a
  plain worker mounts and its claim is priced as a plain worker's
  (`LEAN_TEMPLATES`). A Bot's own worker is checked against that Bot's own kit
  (`mate_worker.member_worker_spec`), never another Bot's: its Bot names the kit
  servers a task needs in `mcp_servers` or grants one with `work_grant_mcp` when the
  worker's `question` carries `mcp_request`. A kit that cannot be read leaves the
  default to the worker's own start, which refuses it; a list on it is refused at
  create. A capability card adds a server to the kit: it is offered, not mounted.
  A Bot's conducting worker (`members.conducting_worker_session`) also keeps
  `kirocrew-dashboard` under any selection (`session_scope` adds
  `CONDUCTOR_KEPT_SERVERS`), so it dispatches as before; a Bot's worker that does not
  conduct does not. A worker a narrowed session opens keeps that session's narrowing
  instead, a Bot's included, and never a grant of it. A child on any other
  template, and every session nothing opens (a person's chat, a cron run) take none,
  and with no selection every reader returns the object it read (the owner's decision: [2026-12-13](../../decisions/2026-12-13-with-the-runtime-fabric-on-a-worker-starts-with-only-the-crew-servers-it-reports-through.md)). Sub-agent runs and workflow and task steps follow their own
  kinds' defaults (`automated_mcp_scope`). On claude, codex and pi, where a sub-agent's
  or step's default does not hold, one a narrowed session starts with nothing named
  keeps that narrowing. On the default agent or the worker mirror, not for a Bot or
  a member, its `mcp_servers_note` then names the Kiro Crew servers it carries
  (`worker_mcp_selection.inherited_note`), never "every MCP server kept"; any other
  agent's child gets no note. On a backend outside the set the default
  cannot hold: the worker keeps every server, and the reply's `mcp_servers_note`
  (one line in the tool's reply) says so; a list it names is still refused there.

A narrowed worker knows what it lacks, by name only: the reply's
`mcp_servers_left_out` lists the valid names its selection left out that may be
shown, and `mcp_servers_left_out_more` counts the rest (the tool's reply spells out
30 and counts the rest), its context carries a `[WORKER MCP]`
block naming them once per context window
([context-management](../../architecture/context-management.md)), and Crew's gate
refuses a call to one with `mcp_server_not_given`, naming the server and how its
conductor grants it (the `mcp-not-given` row,
[memory-skills-hooks](memory-skills-hooks.md)). A session that runs in a remote
workspace is never refused the servers it reaches it by (`workspace`,
`connected-computer-*`): the start adds them after the selection and takes the local
file and shell tools away.

With `crew` or `work_item` the remote create refuses it (`mcp_servers_with_crew`).

**On the Runtime Fabric line.** The gateway reads the selection once per KAS start
and carries it on `kas_projection.ProjectionRequest.mcp_scope`, read on the event
loop before the projection's worker thread runs. A
withheld server's HTTP front entry (`mcp_gateway.http_session.http_element`) keeps
its stub's name, so the withdrawn names drop it from the session array as they drop
the stub, before `kas_mcp_session_scope.scope_stdio_servers` hands the remaining
stdio servers to the lazy launcher.
`work_dispatch_batch` takes `mcp_servers` as a template field, handed to every
item's create.

**What it is not.** Narrowing is a memory and start-time measure, not a permission fence. A worker that rewrites its own record gets at most what every worker has on main today. The record sits in the session's own metadata
line, which code in the worker's sandbox can write. A missing record is no selection. A
record that exists but cannot be read is no selection either for a session not known to
carry one, such as a person's own chat, because only automation gives a session one;
every reader then answers as with the switch off. For a session that may carry one
(`worker_mcp_selection.may_carry_selection`, told without the record: a `subagent:`,
workflow or `taskrunner:` key, or a session whose record this process read carrying a
selection, as a start or a turn reads it first) it is an unknown selection, never no selection
(`session_scope` and `starter_scope` raise `SelectionUnreadable`, code
`mcp_selection_unreadable`, logged), so every reader refuses: the gate row refuses each
call that names a server, a KAS start is refused (`AcpAgentUnavailable`), an array host
refuses a worker's start and mounts no server from any other session's spec
(`client_mcp_array`), both grant routes refuse with 503, `worker_capabilities`
answers 409 `memory_unavailable`, and the turn shows no `[WORKER MCP]` block. Known
limit: a session whose record this process has not read yet, or read so long ago that
newer ones pushed it out (`_MAX_SEEN_SELECTED`), is not known to carry one; a dashboard
turn's admission fails on a record it cannot read. Permissions stay `POLICY ∩ PROFILE` at the gate,
unchanged.

`work_grant_mcp` (`kirocrew-dashboard`, `mcp_work_grant_mcp.py`; route
`POST /api/work-ledger/grant-mcp`, `dashboard/handlers/work_grant_mcp.py`; its fence and
record write are `mcp_grant_record.grant`, shared with `spawn_continue(mcp_servers=...)`) adds
servers to a running narrowed worker. It is listed, like every `mcp_servers` argument
and `work_dispatch`'s batch, only with the Runtime Fabric on (`mcp.md`, "With the
Runtime Fabric off"). It names an item, never a session. Its fence,
in order, each refusal writing nothing: a caller that is not a code channel's
conductor (`code_channel`, 403, before anything is read, since such a caller is answered
with published fields only), the caller's own ledger (`no_ledger`), the
item on it (`item_not_found`, also for another conductor's item), open
(`item_not_open`) and bound to an open local session (`item_not_bound`); no open ask
(`item_asked`, since the answer's `decide` would clear the person's ask); then, in the
record write, the backend in `SELECTION_BACKENDS` (`mcp_selection_unsupported`) and
each name one the worker's own spec gives, narrowed by the conductor's own selection
without its grants (`starter_scope`, the list dispatch and `[WORKER MCP]` read), so a
grant never passes on (`unknown_mcp_server`, the dispatch check). Only then do names
already held answer `already_granted`, writing nothing. It then appends the names to
the record's `mcp_granted` (`selection_of` reads selection plus grants), with the
item they are for in `mcp_granted_for` (`item_ref`: the conductor's key and the item id;
names recorded for another item are replaced, not kept) and the
record read as the compare-and-set base. That write IS the grant: the record is the one
place that says which servers a worker was granted, and nothing takes the write back
because a later step failed. Grants on one item run one at a time under a per-item
lock, so the second of two never loses the compare-and-set and each notice is told once.
After the write the worker is told (below), the audit row is written, and one
best-effort `decide` answers the worker's question on the item, through the record
route's one commit-and-record path (`_record_conductor_write`: the board lock and the
crew-log entry). Its `before_write` skips it (`item_changed`) when the item closed,
holds an ask, was decided, reported on or rebound since the grant read it, so no answer
replaces a person's ask or a newer decision, or marks a newer report answered. A report
is seen by every field a report writes (the report route's `_WORKER_REPORT_FIELDS`, plus
`verdict` and `received_at`) against the grant's read; the report route writes under the same board lock, so none lands between that
check and the `decide`. A report the worker makes after the grant's own notice reached
it skips the answer too, when it lands before the answer takes the board lock; the
question, if one is open, then stays the conductor's. A skipped or refused answer (`crew_log_off`,
`cache_dirty`, a store error, the size refusals) leaves the grant standing: 200 with a
`note` that the servers were granted and the answer was not recorded, and why. A lost
answer (a refusal, a cancel or a crash between the record write and the answer) leaves
the worker's question open, and the conductor answers it with its own `decide`; a
repeat grant call for names already held answers `already_granted` and writes nothing,
so it never answers a question the worker asked since.
A board flagged dirty is refused (`cache_dirty`) under the board lock before the
record write, as every write on it is, and nothing is written. The grant's `ok` audit
row is written with the record write, in the same drained step, so a cancel that lets
the write land does not skip it.
Limit: `last_report_at` has seconds precision, so only a report equal to the one the
grant read in every report field, in the same second, is not seen and reads answered
by the grant's `decide`.
Limit: a `spawn_continue(mcp_servers=)` cancelled while its grant is being written keeps
the added servers on the run's record (the cancel skips the put-back); they stay for
the rest of the conversation, as a granted continue's names do, until `spawn_release`
or prune ends it (`continue_mcp_grant` module doc), and every name is one the parent's
own set gives.
Delivery is at a turn boundary: KAS marks the provider
(`mark_mcp_config_changed`, applied by `apply_pending_mcp_reinjection` at the next
turn), claude, codex and pi go through `crewmate_worker_reload.reload_if_idle`. The
re-injection closes the session, which ends every command it runs in the background, so
on KAS a grant, or its withdrawal, to a busy worker is owed instead
(`agent_sdk/grant_reinject_fabric.py`): it becomes main's mark at the first turn that finds no
background command running, no turn that reports one still to come and no turn the agent
started that nobody read yet. A settings change in between is applied as main does it (one
that only adds servers waits as well) and pays the grant too. The worker's notice waits
with it (`_tell_when_free`), so no turn is told of servers it does not have, not even while a
turn is still loading them (`grant_reinject_fabric.loading`), and ends once a
turn has loaded them, whatever command that turn left running; a worker
left with only a background command is told once that the servers wait for it, since that
command may be one it runs for as long as it works. `spawn_continue(mcp_servers=)` waits
the same way, and its `mcp_note` says this run continues without the servers. A
fixed automation notice built from the names is queued and an idle worker is
drained (on those three the holder keeps one callback per slot, so `deliver` keeps the
notices still owed per slot on the state, `_work_grant_owed_notices`, told once by
whichever callback survives; a withdrawal drops them unsaid, a `gone` answer drops only that call's own
notice, or the key's whole list when the slot under the key is no longer this one; a slot that
leaves with no `gone` answer keeps its list until the next `deliver` call, and a new slot
that takes the same key first is told what is still owed under it), so it holds without the conductor sending anything. The table stays: a notice queued before the
reload makes `reload_if_idle` read the worker as busy (`_is_busy` counts the queue), so
the told turn would run on the process without the servers. A delivery that raises
answers 200 with `delivery: not_delivered` and a `note` that the grant
stands and the notice was not delivered, never a 500. On KAS the answer also names, in
`needs_sign_in` and its `note`, each granted remote server nobody signed in to: the
MCP Servers page's probe of it answers `needs_auth`, the vault holds no grant for its
url, and no session on the worker's engine reports it connected. It waits at most
`SIGN_IN_CHECK_SECS` for that, and a check that fails or is late names nothing. No
`allowedTools` or `autoApprove` entry is added. Closing the item clears `mcp_granted`, and so does
binding a new item to the session, which covers a retire, a destroy, a revived slot
and a failed clear (`drop_grants`, called from the record route; never for an item bound
to a peer's slot, whose key can equal a local worker's); the session is
brought back the same way, and on claude, codex and pi its reload row says servers
were removed (`WITHDRAWN_ROW`), where a grant's says they were added (`GRANTED_ROW`).
A close or bind holds the board lock only, and its `drop_grants` takes no grant lock.
The clear writes on a fresh read, and once more on another when that fails. When both
fail, the close or bind still answers 200 and the names stay on the record, but they give
nothing: a worker's grant is honoured, by the tool gate and by a session start, only while
the worker's binding names an open item (`worker_mcp_selection._grant_stands`; a binding
or item that cannot be read gives nothing), and only when that item is the one in
`mcp_granted_for`: a close or bind made with the Runtime Fabric off drops no grant, so
the record can still name one of an earlier item. A record without `mcp_granted_for`,
written before the field, is judged by the open item alone (`spawn_continue`'s grant, on a
`subagent:` record, has no item and lasts for its conversation). A loaded session keeps
the server mounted until its next start. The trace is a warning log line and an `error`
audit row naming `grants_not_dropped` and the record's key. A grant or a clear that lands
while the worker's session is starting marks the session that start registers
(`_mark_once_started`), since that start may have read the record before the change.
The check that the item is still open and bound to the same worker, and the record
write, run as one step under the board lock a close and a bind hold (after the item
lock, never the other way): a close or bind lands either before it, and the grant is
refused `item_changed` with nothing written, or after it, and its own `drop_grants`
clears the grant.
An item that closes while its worker has no slot is cleared under
`slot_transcript_key` of the worker key. A record that close misses may carry
`mcp_granted` until a revive: a History resume or `revive` drops it before the slot is
published unless the revived chat's binding names an open item, the grant's own when the
record names it (`drop_closed_grant`).
A check that cannot read the binding or the item, or raises, drops it too. A drop whose
write fails is tried once more on a fresh read; one whose write fails twice is logged,
the resume goes on, and the grant stays on the record until the next revive, which
tries again. A chat revived under a name other than the worker's has no binding of its
own, so its grant goes even while the item is open; that chat is not the item's bound
worker, which reports `not_bound`. A worker's record cannot sit under a channel key:
nothing links a worker tab to a channel after it started, and a channel-linked tab
cannot be bound, because no creation stamps it (`worker_not_owned`) and a handoff
refuses it as a target (`linked_session_target`), so the grant route, which needs a
bound worker, never writes there. The one linked tab that can show a worker's record is
the workflow result tab (`workflow-<run>`, `workflow_inject`), linked to the key of the
closed chat that started the run: for a worker that is its own key, so the record stays
under that key and a close with no slot still reaches it.
So a session a channel starts on its own key carries only the selection it was created
with, never a grant. A child the worker opens (`mcp_selection_for_child`)
and a fork of it (`chat_fork._bind_fork_execution`) take its `mcp_selection`
without the grants. So does a sub-agent run it spawns: `derive_execution` copies
both, and the run's start selection (`automated_mcp_scope.child_selection`) drops
the grants. The verb is in `_CONDUCTOR_DASHBOARD_GRANTS`.

What each side is told (`agent_parts/spec_prompts.py`, the goal-conductor skill's
`references/dispatch.md` and `references/tools-and-evaluator.md`): the conductor's
`dispatch_mcp_servers` section says a worker starts with Crew's own servers and to
name the ones an item calls; its `act_by_status` rule answers a `question` carrying
`mcp_request` with `work_grant_mcp`; the conductor's `[WORKER MCP]` block ends by
saying a worker starts with none of the listed servers. The worker's prompt
(`all_tools`) and its not-given block give the ask: `question` with `artifacts`
`mcp_request` (names, comma-separated) and `mcp_request_why`.

`session_create` also takes `include_memory` and `include_lessons`, the two
switches `spawn_run` has under the same names (`kiro_crew.session_context_scope`).
Only a literal `false` leaves a group out; an absent switch, `true` and `null` keep
it, and any other value is refused `invalid_field_type` with nothing created. The
MCP tool sends only a `false`, so a call that names neither switch posts the body
it always posted. The groups left out are set on the slot (`slot.context_withheld`)
and ride the birth metadata line as `context_withheld`, a codec row that is set
once and never cleared, like `backend`, so restore brings them back. The reply
names them (`context_withheld`). With `crew` the remote create refuses either
switch as a local-only field, and `work_dispatch` does not take them. One
difference from `spawn_run`: an unset `include_memory` keeps memory here, where
`spawn_run` hands it to `agent.subagent_memory`, a setting about sub-agent runs.
What the switches do at each turn is in
[context-management](../../architecture/context-management.md).

### A conductor's ready worker

A conductor records its goal, then dispatches. When a goal write is recorded
(`POST /api/work-ledger/record`, `action=goal`) the gateway opens one
`kirocrew-worker` session for that conductor in the background and starts it with
no wait, so the session's start overlaps the conductor's next model step
(`dashboard/ready_worker.py`). The conductor's next create on
`POST /api/session-control/create`, which is `work_dispatch`'s second step, takes
that session when it asks for exactly the same create: `kirocrew-worker` with
`agent_kind: "template"`, no other field, and the conductor still in the workspace
and project it was in. It then gets the create's title, its edge in the
conductor's crew log, the patrol arm and the dispatch notice, as any created
session does. Any other create closes the ready worker and opens its own.

A ready worker has run nothing, holds no work item and does not count against
its creator's session cap until taken. The bound that follows: while one is
open, a fork, revive or handoff can leave its creator one session over
`session.max_per_creator`, and never more than one. It is handed over once,
and only while it has no message, no turn and no bound item. Until then it is in
no session list, the Board does not show or count it, the open-tab snapshot
leaves it out so a restart does not reopen it, and it closes with its conductor.
Its conductor's `session_status` has no row for it either, while it is open and
after it is closed untaken: it leaves no transcript, no crew log edge,
and the live source leaves it out.
The create's gates are asked again at the take, as a dry run, so a paused crew
or a switched-off surface refuses the dispatch as before. The conductor's
workspace and project are compared after those gates, right before the claim,
so a switch that lands while they wait closes the ready worker too.

None is opened when pre-starts are off (`session.eager_spawn` off, or fair
admission on a Shared Crew), with the runtime fabric on (a worker's session there starts
with its item's server selection, which a session opened before the item cannot carry),
for a code channel's conductor, or for a caller the
record route cannot verify as the owner or a Global session: a Bot's creates are
judged by the session-control gate, which that route does not run. A Bot's thread
gets none on any store. None is opened either unless the caller's own
`session_create` would run right now with no prompt
(`ready_worker._creates_unprompted`, two halves that both fail closed): its spec
surely grants the verb (`agent_sdk.mcp_refs.entry_grants` over the grants
`_caller_auto_approvals` reads), and the current verdict lets that grant skip the
gate (`governance.may_skip_gate_now`, which folds in the ceiling,
`hooks.confirm_tools` and `hooks.auto_deny_tools`). A spec that cannot be read,
or an error while asking, opens none. Where the create asks a person first or is
refused, no session is opened ahead of it. One opened while allowed stays until
its conductor's next create takes or closes it, its conductor closes, or the
session idle sweep ends it, whichever a later rule leaves reachable. The next create closes it
too when the signed-in account or an MCP server has changed since it started
(`SessionManager.prestart_stamp`). When it is closed or the gateway stops, the transcript of one
that nobody used is deleted (`ready_worker.forget`), so it is no session to revive. The notice
that a changed MCP server needs a new chat goes into no ready worker. A taken one is in the lists
at once and can get it before the create's answer: it is then closed too, and the create opens its
own, unless somebody has used it. A broadcast to all of a conductor's sessions leaves an
untaken ready worker out, a model picked for all chats passes it over, and its
title names nothing. A host short
of memory refuses the early start itself, and the dispatch then starts the
session as before.

### `session_fork`: a created child that carries a transcript

`session_create` opens an empty session, and the case it cannot serve is the
one that produced this verb: an agent that has spent a long investigation in one
session and now wants to split the follow-up into several, each of which should
START with what was found. Writing the findings to disk and seeding each child
with a pointer is the workaround; the dashboard's own Fork button already does
the right thing for a person, and `session_fork` is that button reachable from
the MCP surface.

**One fork core, two entry points.** `chat_fork.api_chat_slot_fork` (the human
route, `POST /api/chat/slots/{slot}/fork`) is a thin wrapper — slot lookup, slot
cap, App Kit ownership, body parsing — around two shared coroutines:
`resolve_fork_source`, which freezes the parent's memory identity and refuses a
parent whose persisted mode is unrecognised, and `fork_slot`, which does
everything from the transcript snapshot (taken under `_fork_lock` through
`transcript_snapshot.read_consistent_transcript` with the `FORK` rules, the
pending-rewrite flush being the fork's own save; then the rotated-archive rebuild)
through the child's mint, message copy, save and the deleted-source rollback. The
session-control verb calls the same two, so what an agent's fork copies and what
it inherits — agent, model, memory store and mode bound at birth, project,
folder, tags, sidebar color, `forked_from`, the harness pick (`slot.backend`), a
worker's trigger list (`slot.trigger_skills`) —
is by construction what a person's
fork copies and inherits, except the sidebar pin (last table row) and the folder of a
conductor mode caller's child, which is cleared (§ `session_create`'s conductor mode
filing rule). The human route's behaviour is unchanged by the split; the core
takes the request-derived facts as arguments (`request_app`, `origin`,
`count_user_session`, `jev_route_allowed`, the SEL caller and operation) and the
two routes answer them differently:

| Fact | Human route | `session_fork` |
|---|---|---|
| `origin` | `request_slot_origin(request_app)` | The caller's authority, as `create_session` derives it: `CRON` for a cron caller or a cron's descendant, else `USER` |
| `count_user_session` | `True` — a human request-layer session for the pulse survey | `False` — an agent-made session is not one (`test_session_pulse_session_count` sweeps for the literal, so the core takes it as a parameter and the only literal `True` stays in `chat_fork.py`) |
| `jev_route_allowed` | `is_owner_dashboard_request` | `False` — arming a second routed session is the owner's own click, which no agent caller made; the child keeps the parent's pinned `model` |
| SEL operation | `chat.slot_fork` | `session_control.fork`, on the core's rows and on this module's own `_audit` row (`session_fork`), so the two entry points stay distinguishable |
| Sidebar pin (`stamp`) | `_inherit_pin(source.slot)` copies the parent's `pinned` onto the child before its birth save, so the fork stays beside its parent in the pinned group; the response carries `pinned`. With `dashboard.fork_inherits_pin` off (default on), no stamp is passed and the fork starts unpinned | Never pinned: `pinned` marks a session as human-owned |

The core's refusals are `web.json_response` objects — that is the module's
refusal shape and its coded sites are what the error-code ratchet
(`test_chat_fork_error_codes`) pins, so the split did not re-type them.
`fork_session` reads the `{error, code}` body back into a `SessionControlError`
(`_fork_refusal`), so a caller sees `value_out_of_range`,
`no_messages_to_fork`, `fork_snapshot_unstable` and the rest under the same
codes the human route reports.

**Authorization is the union of two existing rules, not a third.** A fork
manufactures a session the caller then owns, so the caller must be an eligible
CREATOR: `_refuse_ineligible_creator` runs on entry and again adjacent to the
allocation, exactly as in `create_session`, plus the same switch, unattended
and identification gates in the same order. Copying a source's transcript is a
READ of it, so a `source` that is not the caller goes through `authorize_target`
with operation `fork` — the same verb-level requirement, fence and refusal
codes `read_messages` has (`ephemeral_target`, `workspace_mismatch`,
`linked_session_target`, `not_creator`, and so on; the fork tests assert the
codes match read's, case for case). Those decisions are re-asserted at the act,
not only at admission: `fork_session` hands `fork_slot` a synchronous `recheck`
that it runs immediately before minting the child and again after the memory
bind, before any row is copied. The recheck re-runs the caller's eligibility,
the source's liveness, `authorize_target` for a peer source (so a source that
gained a channel mirror or moved workspace mid-fork refuses with read's own
code), the folder's existence against the committed folder list (so a folder
deleted mid-fork refuses `folder_not_found` rather than filing the child under a
dangling id), and both slot ceilings (so two forks in flight cannot each pass the
entry check and both land over the cap). The caller's trust posture is read
inside the stamp, in the same synchronous window, so a grant revoked while the
transcript was being read is not reapplied to the child. Behind that, the source's workspace is part of the identity
`resolve_fork_source` freezes and `fork_slot` re-compares, which is what catches
a workspace move on the caller's OWN transcript, where no target check runs
(`store_unavailable`, retryable). The caller's own session is the one target
`authorize_target` cannot admit (`self_target`), and it is the DEFAULT source
here: a session copying its own transcript crosses no boundary, so an omitted
`source`, and a `source` that resolves to the caller, both take the self path
and skip the target guard while keeping the creator gates.

**What the child gets on top of the human fork**, applied by a `stamp` callback
`fork_slot` runs on the child before its birth save, so it lands in the same
metadata line as the transcript and is on disk before the slot is broadcast (no
second persistence window; a failed save withdraws the whole child): `title` (a final, user-origin name; else the fork's `↳ Fork of <parent>`, which `refresh_forked_title` renames when a person sends the child its first message and the parent's title was auto; the new name is made from that message and the copied turns before it, the child's newest title window),
`folder_id` (else the parent's folder, which the human fork inherits; an
unknown folder refuses the whole fork before any copy, confirmed read-only under
the folder-store lock like `create_session`, and the Model-B un-hide runs only
after the filing has landed), creator attribution (`created_by` = the caller,
plus `_created_by_sid` / `_lineage_minted` as at a create, so the other verbs
reach the child and the per-creator ceiling counts it), and the caller's
session posture — `_trust` and `_trust_reads`, with `_trusted_patterns` and
`_trust_scope` excluded for the reasons "What a created child inherits" gives.
A fork that conducts (a Bot's thread forking its own worker while the Bot's
`worker_conducts` switch is on, `mate_worker_conducts.thread_fork_conducts`)
carries neither: like a created worker it is seeded from its Bot's Profile
Permissions once its record is bound (`crewmate_approval.seed_new_worker`).
A fork spends the `session_create` rate budget and is bounded by the same live
and per-creator slot ceilings; it is a session the caller manufactured, whatever
it starts with.

**The per-creator ceiling is a setting.** With the Runtime Fabric off it is main's
`session.max_per_creator` cap (50 unless the owner raised it). With the fabric on it
is a memory guard, lifted by default (`limits_off.SESSIONS_PER_CREATOR`).
`session.max_per_creator` (10-450) is how many live slots one creator may be
charged, and with nothing stored the number depends on the placement. Where the
gateway shares engines there is no per-creator cap unless the owner set one
(`limits_off.lifted_unless_set`). Where a session is refused a shared engine for
a structural reason (`limits_off.STRUCTURAL_REFUSALS`), the count lift stays and
the session pays the own-engine price. Anywhere else (`limits_off.unless_unshared`:
the operator's switch off, a default backend outside the sharing set) it is
`DEFAULT_MAX_PER_CREATOR`, 50. A number the owner stored wins in every state.
Create, fork, revive and handoff all decide through one function,
`creator_slot_cap_refusal` (`dashboard/state_parts/slot_directory.py`), so they
refuse at the same number with the same sentence: how many sessions the creator
holds, the limit, and where the owner changes it (Settings > Chat > Sessions >
Sessions per creator). `max_slots_per_creator` reads the value on every call, from
the config watcher's snapshot when one is armed and through the loader otherwise,
so a saved change applies to the next create with no restart; a config that cannot
be read answers the default, never a refusal. The highest setting is
`MAX_LIVE_SLOTS` minus `CREATOR_CAP_RESERVE` (50), so one creator can never hold
every live slot, and the global ceiling is still tested first. The setting is the
owner's: the Settings write goes through the owner-only
`PATCH /api/config/kirocrew`, `config.json` is a read-only leaf inside the sandbox,
an agent's `setting.change` card that raises the value is labelled `widen` and
waits for the owner's Apply, and a hand-edited value above the range is clamped at
load (`_SECURITY_BOUNDED_FIELDS`) with a SEL `config_bounds_clamped` event.

**A Bot's own worker cap.** `agents.<name>.max_workers` (default 0 = no limit,
else 1-32, `BOT_MAX_WORKERS_MAX` in `config/sections_session.py`) bounds how many
sessions that run as one Bot, and that a session-control verb opened, are live at
once.
The Bot's `worker_conducts` switch does not change it: 0 sets no limit while
the switch is on too
([decision](../../decisions/2026-12-22-conducting-bot-no-fixed-worker-cap.md)).
`session_create` (from the Bot's chat, a worker, or any session those opened),
`session_revive` and `session_fork` ask `worker_cap_refusal`
(`dashboard/state_parts/bot_worker_cap.py`) with the execution record the
new slot will run under, for any record that carries a member id. A create past it is
refused `bot_worker_cap_reached` (409) with nothing minted; a handoff opens nothing
and is not asked. A slot counts while it is live in `state._slots` and its key is
one of the Bot's own workers (`members.crewmate_worker_member_id`, unchanged: that
registry also picks the worker's harness) or in `bot_worker_cap._BOT_SESSIONS`,
which `note_new_worker` writes at the mint of every slot one of those verbs opened
under a record carrying the Bot's member id, whatever its `selection_kind`: a
`template` child on any template, and a `member` selection such as a worker's
`session_create(agent="<its own Bot>")`. It counts from its mint (so two parallel
creates cannot both pass) until it is closed; a fork child `_withdraw_fork_child`
pops stops counting with it. The Bot's own thread and the chats a person opens are
not minted by those verbs and are not counted, nor is a session with no member id.
A person's agent selection that rewrites a counted slot's record refreshes its
entry (`refresh_bot_session`), so a session moved onto a record with no member id
frees its seat. After a restart `count_restored_workers` reads, off the loop and one
record at a time, the saved record of each live slot on the worker template, or
that a verb opened (a non-empty `_created_by`, `UNVERIFIED_CREATOR` included, but
not the `cron:<job id>` stamp a script cron's chat carries, which no verb wrote) on a
non-default memory store, that is in neither registry and not read yet; a record
carrying a member id enters the count, a record read is never read again, and an
unreadable or absent one leaves only that slot uncounted and is read again at the
next pass. Each pass first prunes both tables to the live keys, and a pass that makes
a slot a teammate's session sends the slot rows once, as their `teammate_session` flag
changed. `fork_slot` hands its post-bind `recheck` the minted child, and
`session_tree`'s recheck leaves that key out of the count (`exclude`), so a fork one
below the limit is not refused by its own child. Runs a session starts with
`spawn_run` / `spawn_sub_agents` are not counted; `agent.max_subagents` (a spawn past
it waits in the queue) and the spawn depth limit bound them. The owner sets it
on the Bot's settings page (**Workers at once**); no Bot tool writes it, and an
unreadable value never refuses.

**Deliberately not offered.** No `agent`, `model` or `mode` override: a
transcript belongs to the memory boundary it was written in, and `chat_fork`
binds the child's execution identity from the parent's for exactly that reason.
No tail fork (`direction` is fixed to `head`); the human route keeps it behind
`dashboard.tail_fork_enabled`. No `prompt`: the child starts idle, and seeding
it is `session_send`'s job — the same split that keeps `session_create` from
being the front half of a delivery.

**A parent with no recorded execution identity.** A legacy slot saved before
execution carriers were recorded has only its `agent` name and `agent_kind`
stamp. `chat_fork._fork_execution_context` rebuilds the child's carrier the way
`resolve_session_agent_bindings` resolves the parent's own turns: a stored
skill-view name is first mapped back to its source agent with `_source_of_view`,
then `resolve_agent_identity(cfg, agent, selection_kind=agent_kind)` decides
whether the name is a Bot alias. An alias gets the member carrier
`resolve_member_execution` writes for an owner's create, with that Bot's
template, model pin and store, so `default` launches `kirocrew` rather than a
template called `default`. Any other name, and any slot stamped `template`, gets
a template carrier under the name as written, and an empty name falls back to
`kirocrew`. The fork is refused with `store_unavailable` when the recorded store
or the Bot's resolved store is private V2 memory, because no carrier proves
the parent ran on it, and when the resolved store differs from a store the
parent recorded. `agent_kind` is one of the identity fields the fork re-reads
to detect a parent changed mid-fork.

### What a created child inherits

Creation copies two different kinds of state, and the split is deliberate.

**Identity** — the child is created in the caller's workspace (the memory
boundary; a child left in `default` would be both a boundary crossing and
unaddressable by its own creator), inherits the caller's agent when none is
named -- except a Bot's own chat running on the Bot conductor, whose
child is always its WORKER whatever `agent` it passes, opened as the template
`kirocrew-mate-worker` on the Bot's own workspace, store and member
identity (`_hands_off_to_own_worker` over `_conducts_for_a_worker`, read from
the caller's execution record through `_dispatching_crewmate`; the one
exception is a name-first `agent` naming another `config.agents` row, which
keeps its own resolution and so stays refused as a cross-workspace peer; a
worker it already opened is a template
selection, so the worker's own unnamed children inherit the worker, unless that
worker conducts: when the Bot's thread opened the worker and its session started
with the session-control mount (the Bot's owner had `worker_conducts` on at that
start), `_dispatching_crewmate` answers the Bot's record for it too
(`mate_worker_conducts.holds_conducting_kit`, the caller slot's thread-born mark and
its live provider's `member_dispatch_mounted`, never the live switch), so until
that session next starts its child is forced onto the Bot's worker exactly as the
thread's is, and that child, created by a `chat-` key, is never a conductor itself; see
crew-mode.md, "Conductor and worker") -- takes that workspace's project directory as its cwd, and is attributed to
the caller via `created_by` so the per-creator slot ceiling is countable. The
caller's ACP session id is also frozen onto the child at this mint
(`_created_by_sid`), from the live caller handle, so the child's `session/opened`
lineage cites the creator that was live when it was made rather than a
replacement that may take the creator's slot before the child's first turn. The
id is backend-authored, so it is bounded where it is retained: one past
`MAX_ACP_SESSION_ID_LEN` (`kiro_crew/validation_parts/input_bounds.py`, the constant every store of a
backend session id shares) is dropped at mint, never truncated -- the sid
is optional and absent is a legal record. The mint also sets `_lineage_minted`, the
in-memory witness that THIS process stamped both fields; neither the witness nor
the sid is written to the transcript, which an agent's file tools can edit, so a
metadata edit cannot forge the gateway-authored lineage the fenced crew log
records (see `crew-log-emitter.md`).

**Approval posture** — the caller's `_trust` (a Crew Mode card trust included) and `_trust_reads` transfer, so a
trusted operator's dispatched worker does not stall on a prompt nobody is
watching. This is the posture `parent_trusted` already gives a `spawn_run`
subagent, which reads the parent's stored `"auto"` policy, so the same delegation
behaves the same whether or not it gets a sidebar tab. A Bot's own
worker (the conductor's hand-off, `_hands_off_to_own_worker`) takes its
posture from the Bot's record instead: the Profile Permissions
`approval_mode`, seeded through `crewmate_approval.seed_for_turn`, whatever the
thread itself holds at that moment. It is read once the child's record is on
disk (`seed_new_worker`), so a Profile change made during the create reaches it.
No session-store write happens at creation: the child has no ACP session yet
(`set_approval_policy` stores no policy on a missing session), and `chat_runner`
already derives the persistable policy from `_trust` on every session
create/resume, so the subagent spawn gate sees it from the child's first turn.

Two grants are excluded, and the exclusions are load-bearing:

| Not inherited | Why |
|---|---|
| `_trusted_patterns` | Per-command grants ("`npm test` is fine"), not a posture. A pattern is judged against the session the operator was LOOKING at, while a dispatched worker runs model-authored work they have not seen, so the same glob can admit a command the grant was never asked about. Inheriting them also pays for itself in neither direction: with `_trust` set the child already auto-approves via `_slot_is_trusted`, so the list is dead weight, and because `chat_runner` matches patterns independently of `_trust` it changes an outcome only when the operator withheld session trust and approved single commands instead — the case that must keep asking |
| `_trust_scope` | A TTL-bounded, SEL-audited `SafetyOverride` scope, re-checked on every approval. Forking the key would hand a second session a credential whose revocation this path cannot observe, so the child would keep auto-approving after the scope that justified it is gone. An unattended worker that needs one gets its own, from whatever owns its lifecycle |

The posture that transfers is the one held at **allocation**, read off the
re-resolved caller in the synchronous window after the last gate — not the one
read on entry. Creation awaits project and agent resolution, execution identity
validation and optional folder confirmation before the slot exists.
An operator selecting `normal` in any of those windows would otherwise have a revoked posture resurrected by a
create already in flight. Revoking mid-call yields an untrusted child.

Nothing about trust is persisted at birth. The birth metadata carries
`tab_id`, `origin`, `created_at`, `workspace`, `agent`, `project`, `title`,
`memory_mode`, `model` (`""` when none was pinned, as every save writes it: a
line with no `model` key restores as a legacy line, pinned to the agent spec's
model), and `folder_id` / `created_by` / `reasoning_effort` when set — no trust
field — so a restart returns the child to interactive along with
its creator. A Bot's conductor chat and its workers are the exception: they
are seeded again from the Bot's record at the start of their next turn
(see crew-mode.md, "Conductor and worker").

The create's SEL record carries `agent`, `folder_id`, `model` and
`reasoning_effort` (each empty when none was pinned), `inherited` (which of the
two the dispatching Bot's profile supplied, `""` when neither),
`inherited_model_dropped` (the profile model the guard refused and the create
dropped, redacted, `""` when none), and what the
child was born with: `inherited_trust` and `inherited_trust_reads`, present on both
outcomes so `"false"` is positive evidence the posture did not transfer. That is
what makes an auto-approved tool call in a dispatched session traceable to the
creator's posture rather than unexplained.

**A later mode change follows the creation tree** (`approval_inheritance`).
Inheritance is transitive (a trusted child is itself an eligible creator). A child
made by `session_create` or `session_fork`, or revived by its own creator, is
marked `_posture_inherited` (a fork that conducts is not: its Profile seeds it),
and so is every restored child with a `created_by`:
no mode a person set survives a restart. When one slot is set to Normal, Reads
or Trust, `apply_approval_mode` walks `_created_by` below it, and every
descendant still marked inherited takes exactly what that slot now carries,
audited as `mode_change:inherited`. Lowering follows any recorded edge. Raising
needs a gateway-authored edge (`_lineage_minted` with `_created_by` set at mint,
or the crew log's `creator_of`), a descendant alone on its session with no
`linked_session_key`, and a person's change (a Bot's Profile write counts as
one): an app, cron or workflow only lowers. A descendant raised to Trust has its
open prompts answered. The walk stops at a descendant whose own mode a person
set (an explicit override) and at one it may not raise; nothing below either
moves. A Bot's own worker is skipped: its Profile decides. Descendants are
the creation tree, not the sidebar tree `session_adopt` rearranges. The picker's
`reads_desc` and `trust_desc` name this scope.

`kirocrew-dashboard` rather than `kirocrew-core`, because these tools are not a
capability every session should carry. That server is an **assignable set**: it
is absent from the default agent's spec unless the owner mounts it from Settings >
Developer > Agent MCP servers (a mount-only record, `template_mcp_additions.py`),
and otherwise loads only for an agent whose own spec references it, so an ordinary
session spends no context on tools it will
never call. The set already holds the chat-folder tools, and the two classes are
granted together on purpose — an agent given the job of organizing sessions is
the same agent that should be able to see what they are doing. A test pins that
bundling so neither half can leave the set unnoticed.

Discovery is not new: `list_sessions` already enumerates the caller's sessions,
and its keys are what `target` accepts.

## Authorization

Deny-by-default, and checked in **one** place — `authorize_target` — for every
verb that takes a target (`stop`, `send`, `close`, `read`, and `fork` when its
`source` is another session), so a guard cannot be
present on one and missing on another. (`session_create` has no target to
authorize; it checks the caller's own eligibility with the same refusals, and
`session_fork` applies both: the creator eligibility for the caller, and the
target guard for a source that is not the caller itself.) Every refusal is recorded in the SEL as
`session_control.<op>` with `outcome=denied`, so an attempt to reach a session
that is out of bounds is visible after the fact even though nothing happened.

| Refusal | Status | Why |
|---------|--------|-----|
| Config switch off (`agent.session_control` explicitly `false`) | 403 | Operator withdrew the capability from every agent at once. Defaults to true — the agent's `kirocrew-dashboard` mount is the grant. **Exception:** a crew member bypasses this switch while `agent.member_dispatch` is true (its default) — recognised either as a `member-*` DM caller key OR as a chat slot bound to that member's private V2 store; see "Member callers" below. The Conductor in the owner's own dashboard tab bypasses it under the same ceiling; see "The owner's Conductor" below |
| Caller session cannot be identified | 403 | An unidentifiable caller makes the self-target guard blind |
| Caller is an unattended session (`workflow-*`) | 403 | A `workflow-<run_id>` slot exists only once its originating tab is gone, so there is no owning session to fence it to. **Exception:** a cron slot (`cron-*` caller key) is admitted and fenced by creator ownership instead — see "Cron callers" below |
| Caller is itself incognito, temporary, or app-scoped | 403 | Caller-side isolation — the direction the target-side checks cannot see |
| Caller runs a turn of the owner's remote credential (`remote_turn.is_turn`) | 403 | `remote_credential_caller`. A worker it opened and a peer it drove would run on in their own mode after a revoke. See "Remote owner credential" in [dashboard-token-auth](dashboard-token-auth.md) |
| Caller is an APP-owned cron (`created_by` starts `app:`), a cron whose job cannot be found, or a cron whose authoring session is no longer open and was not recorded as a person's tab under its current `session_key` | 403 | `app_owned_cron_caller` / `cron_owner_unverifiable`. A cron tab is minted without `app=`, so the `_app` check above cannot see an app's own scheduled job; ownership is read from the JOB instead, and an unverifiable owner fails closed — see "Cron callers" below |
| Caller is channel-linked (`linked_session_key` set) | 403 | The exfiltration direction: a linked caller's conversation IS a channel thread, so a read would hand a private dashboard transcript to that channel's readers. `CHANNEL_AGENT_BLOCKED_TOOLS` keys on the agent identity; a linked slot is a second route to the same surface. **Two exceptions:** a `cron:<job_id>` link, which names the job's own run transcript and republishes to nobody; and a 1:1 DM whose only human is the configured owner (`owner_dm_refusal` answering `""`) — see "Owner-DM channel callers" below |
| Caller's own session is no longer open | 403 | Nothing to attribute the operation to |
| Caller changed workspace while a creation was in flight | 403 | Creation resolves the workspace's project directory off-loop, so it suspends between authorizing the caller and allocating the slot. Both decisions that read the caller's workspace -- the memory boundary the child inherits, and whether the answering agent is bound to that workspace -- are invalidated by a move, and re-deciding the binding here is not available: it needs a config load, which must not run on the event loop |
| Agent that would answer is bound to another workspace | 403 | `agent_workspace_mismatch`. The child runs in the caller's workspace, so an agent whose own binding names a different one would carry that workspace's memory into it. Checked on whatever answers, an omitted agent included (it resolves to the default template). **One inheritance:** an explicitly named TEMPLATE (`ResolvedBindings.selection_kind == "template"`, a passthrough or the default template, never a `config.agents` row) passes when the caller has an execution record and is the crew member whose own declared workspace (`config.workspaces`) is the caller slot's workspace (`_caller_member_workspace`), or whose own store the caller runs on: a Bot's worker, a template record that keeps the Bot's id and store (`_store_s_crewmate`), so its own child runs where it does. A template has no workspace binding -- `resolve_agent_bindings` files every template session under `default_workspace` -- and the template arm already binds the child to the caller's own store, so the child runs on the caller's workspace, project directory and store, under the template persona. Without it every crew member created on its own `member-<slug>` workspace would be refused `agent_workspace_mismatch` for `agent="kirocrew-worker"`, while members on workspace `default` would not. Still refused: a crew MEMBER bound elsewhere (its store would cross), a caller with no record (the child would fall to the default store), and any non-member caller, whose template child has no store of its own in that workspace |
| Named agent does not resolve to a configured one | 403 | The resolver falls back to the default agent, which passes the workspace check because it is the caller's own default -- so no boundary is crossed, but the created session would store and advertise a name that is not what answers. `ResolvedBindings.requested_resolved` states that contract for callers that store the requested name. Refused rather than rewritten to the effective agent: nothing exists yet, so a corrected name costs one retry, whereas an existing slot keeps its stored name verbatim so a momentarily stale resolution cannot permanently rebind it |
| Caller may not bind a child to the selected member's private store | 403 | `memory_delegation_denied`; one check, on the route every branch of agent resolution has already produced, before slot allocation. Two admissions: the store is the caller's OWN, which requires this process's vouched identity and the caller's durable record to agree, or the caller's delegation lineage is not fenced (`_delegation_lineage_fenced`: an owner-rooted chain is admitted; a cron-, channel- or member-rooted chain, or a broken one, is fenced). Same-store workers remain allowed; unfenced global callers retain member assignment. See "A created worker receives one execution identity" |
| Caller changes history key, agent or memory store during creation | 400 | `caller_memory_changed`; the live caller must still match the identity checked before awaited preparation |
| Target is the caller | 403 | A session controlling itself has no exit |
| Target is unattended (`cron-*`, `workflow-*`) | 403 | A `workflow-<run_id>` slot is display-only and a cron's turns are driven by a schedule. Not exempted for a cron CALLER: a cron may create and drive its own children, never another job's tab |
| Target is incognito or temporary | 403 | Never addressable, matching `list_sessions` |
| Target is app-scoped | 403 | App sessions are the app's, not a peer's. **Exception:** see "App sessions the owner's chats may reach" below |
| Target is channel-linked (`linked_session_key` set) | 403 | Its conversation is mirrored to Slack/Telegram, so reaching it crosses a surface boundary both ways — and its stop cannot be honoured, because the stop path addresses `dashboard:<slot>` while a linked slot's turns run under its linked key |
| Target or caller has an outbound channel mirror (`get_mirror_link`) | 403 | The same boundary reached by the other mechanism. `linked_session_key` marks a channel-BORN slot; a dashboard-born slot given a mirror link republishes its turns to a channel just as surely, and the link lives in the session store rather than on the slot, so the slot-side check reads empty on exactly the session that mirrors. **Caller-side exception, two shapes:** an owner DM whose mirror IS its own conversation, and a dashboard-born caller whose outbound mirror IS the owner's own 1:1 DM (the conductor tab the operator linked to their phone) — the same audience either way, established by `owner_dm_refusal` before either caller-side channel refusal runs; the threadless Slack row every unlinked channel session carries reads as no mirror from the store itself (`SessionMap.get_mirror_link` never synthesizes a Slack mirror without a thread), and a Slack thread bound beside the mirror row (`get_slack_link`) counts as a second audience. **A paused mirror refuses exactly like a live one.** `_has_channel_mirror` reads the binding, never `mirror_paused`: the dashboard's Disconnect row mutes outbound delivery and keeps the binding, inbound from that conversation still routes into the session (`SessionBinder.resolve_inbound` does not read the flag either), and one click on the same row resumes delivery — so a paused binding is a latent audience that returns without any further authorization, and admitting the session while it stands would let a session control peers between two clicks of the same toggle. Fail-closed here means the way back into session control is to **sever** the binding: the menu's `Unlink from X` item (`mirror-unlink` / `slack-unlink`) or an in-channel `/unlink`, both of which drop the row and the pause flag with it (pinned in `test_session_control_boundaries.py::test_a_paused_mirror_still_refuses`). The exemption reads the binding the same way, so a paused mirror to the owner's own DM is admitted exactly as a live one is — the audience did not change. A dashboard-born session mirroring to the owner's OWN DM is that contained audience, on the same clauses, with the peer read off the transport's own record of the DM (see "Owner-DM channel callers" below) |
| Target is in another workspace | 403 | Workspaces are the memory boundary. When the ownership fence also refuses the caller, the one refusal names the fence's reason too, and the code stays `workspace_mismatch`: a workspace fix cannot clear the fence |
| Target names no open session | 404 | A mistake, not an authorization failure. The reason (`_not_open_reason`, also the revive path's live re-check) adds one next step, the same for every target: find a closed session with session_history_list and reopen it with session_revive, and a closed session needs no session_close. It never says whether this target was closed, mistyped or out of reach, so the 404 is no existence oracle; session_history_list lists only what session_revive would accept for the caller |
| Title matches more than one session | 409 | Guessing means acting on the wrong conversation |

### App sessions the owner's chats may reach

An app that runs one chat session per work item can let the owner's general chats read
those sessions and send them follow-ups. It declares the verbs in
`permissions.reachableByUserSessions` (`"read"`, `"send"`; `apps/user_session_reach.py`).
Each verb is an entry of a staged grant family: an install approves what it declares,
an update that adds a verb holds it back until the owner approves it on the app's page,
and a stored set from before the family existed approves nothing, so the owner's
approval and every update start the family from nothing too. Before each read,
summary and send gate (the steer and queue re-gates and the autonudge read included),
`prewarm_app_reach` reads the live manifest, that approval and the record's `enabled` in
a worker thread for the app of every live app session. `authorize_target` reads only
that verdict, so it does no disk read on the event loop. A verdict older than 30 s
allows nothing, so a gate that no prime precedes fails closed. Each verdict is stamped
before its read, and a prime that read earlier never replaces a later one, so a slow
read from before a disable cannot undo the refusal.

`authorize_target` lifts `app_scoped_target` for one call only when all of these hold
(`session_control_parts/app_reach.py`):

1. The app allows the verb the operation needs: `read` for `read` and `summary`, `send`
   for `send` (a broadcast's per-target delivery and the steer re-gate included).
2. The caller is one of the owner's own chats: a `chat-` tab with origin `user` (or none,
   on an older record), no `_created_by`, no `_app`, persistent memory, not a remote
   executor, no channel or cron link, not channel-born, no outbound mirror, and not a
   crew member's session. The owner-DM exemption does not apply. This runs after
   `refuse_caller_surface`, so a caller it refuses keeps that refusal's code.

Every other clause still runs: the target's own unattended, ephemeral, link and mirror
refusals (the app clause is the only one skipped), the workspace compare and the
ownership fence. Every other verb keeps `app_scoped_target`. `stop` ends a turn the app
started and may still be waiting on, and `close` archives a session the app still holds
by key, so neither is offered. `revive` keeps refusing an archived app session for the
second reason. A sent message carries the usual `meta.relay` sender, so the transcript
shows which chat sent it. The peer turn on an app session no person drives runs outside
the background-turn cap, like a send to any of the owner's sessions. A queued send is not
checked against the grant again at drain, so one queued before a withdrawal still runs.

### Handoff: the manager a fenced caller is checked against

The ownership fence below admits a fenced caller to the sessions it CREATED. A lead that
opens a conductor and its workers cannot put the workers under the conductor that way,
because the conductor created none of them. `session_handoff` names a MANAGER for a
session, and for the verbs that run a session (`HANDOFF_WIDENED_OPERATIONS`: `send`,
`read`, `summary`, `queue`, `run_queued`, `stop`, `close`, `adopt`, `release`,
`handoff`) the fence
checks the manager instead of the creator (`_outside_reach`). Every other verb, `fork`,
`rename` and `set_model` among them, and `session_create`'s delegation lineage, still
read `_created_by`, which a handoff never rewrites. So a manager runs the sessions it was
handed and cannot fork them or open sessions against the creator's memory.

The reach moves: once a session is handed on, a fenced giver is refused the widened
verbs on it, unless `agent.session_manager_chain` is on and the giver still manages
the new manager (see the chain paragraph below). Both sides of a handoff go through `authorize_target` with the `handoff`
operation, so only the current manager can hand a session on, and the recipient must
be a session the caller manages too. A fenced caller that fails either check is
refused there with 403 `not_creator`, the ownership fence's code, so a fenced caller
never sees `not_manager`. The verb then holds EVERY caller, fenced or not, to that
manager rule (403 `not_manager`), and for an unfenced caller this is the only check
that applies: an unfenced agent in one of the person's own tabs (not the Conductor
while `agent.session_control` is off, which is fenced) cannot hand another
of the person's tabs, which has no manager, to a fenced session. Refusals of its own,
all 409: `self_manager` (the
recipient is the target), `already_manager`, and `would_cycle` (the target manages the
recipient, directly or up the line). A write that fails is 500 `handoff_write_failed`
with nothing changed.

The same reach rule bounds `session_adopt` and sets what a handoff can and cannot
undo, for a fenced caller (every agent-created session, Bot, cron and channel
session, and the owner's Conductor while `agent.session_control` is off, see
`_conductor_fenced`). Probed with the real gate:

- `adopt` succeeds only on a session the caller manages: the manager of record (the
  creator until a handoff names another) and, with the chain switch on, a session
  above that manager. A third conductor, or a conductor adopting another
  conductor's worker, gets 403 `not_creator`, with the switch off or on. A session
  whose manager is no longer open can be adopted by no fenced caller; only an
  unfenced agent in a person's own tab, or the person, reaches it.
- There is no hand-back by the new manager. The recipient must be a session the
  caller manages, and the giver is the caller's own manager, so the call is refused
  `not_creator` with the switch off or on. With the switch on, the giver can take the
  session back by handing it to itself while it still manages the new manager; with
  it off, no fenced caller can.
- `bind: true` also moves the right to bind the session to ledger items: the record
  carries `"bind": true` and `_refuse_unowned_worker` admits only
  `session_managers.bind_holder`. Only its current holder may pass it (403
  `not_bind_holder`); a session that conducts moves only under a ledger at least one
  level above its own (409 `depth_exceeded`, also at the bind). The caller's own open
  item for it closes `abandoned` on the caller's board unless it waits on a person
  (an open `ask`, or the Board's `names_person`: a `blocked`/`question` report naming
  a person-wait reason that no `decide` or steer has answered since), judged again
  under the board lock in `release_on_handoff`'s `before_write`, so a report that
  lands during the handoff keeps it open. A bind holds `HANDOFF_LOCK` through its
  write, and so does a `goal` or `create` that opens the caller's first ledger,
  whose depth comes from the binding such a bind rewrites; each takes it before
  any board lock. The depth check reads ledgers by slot key, which names the same
  ledger as the slot's `effective_session_key` for every slot a handoff admits: a
  channel-linked target or recipient is refused `linked_session_target` first. A
  plain handoff, a chain take-back or a hand-back on close writes no flag, so the
  right returns to the creator.
- A fenced caller adopting a Bot's DM slot is refused `not_creator`, since no
  fenced caller created it; an unfenced agent in a person's own tab can adopt it.

The manager lives in `session_managers.json` under the data home's `crew-log` root
(`src/kiro_crew/dashboard/session_managers.py`), keyed by slot key, holding the manager
key and the tab identity of the session the record was written for. The `crew-log`
root is hidden from sandboxed processes and fenced from the file tools, so a giver
cannot delete or rewrite the record. The file is read once per process and cached;
every write replaces it atomically and then publishes a new snapshot, so the
synchronous fence never reads the disk after the first read, never waits on a writer,
and a handoff survives a restart. `session_managers.holder(slot)` answers:

- the creator, when no record names the slot, or when the file is missing or cannot be
  read or parsed;
- the recorded manager, when the record's tab is the slot's `_tab_id`;
- `""` when a record names the slot but is malformed or its tab is another session's.
  `""` matches no caller, so only the person reaches that session. This is the case a
  giver reaches by editing the tab id on its transcript line to win a session back:
  the record stops matching, and a record that does not match withholds reach rather
  than falling back to the creator.

After the record is saved, the handoff moves the target under the recipient in the
session tree with the same `session/adopted` entry `session_adopt` appends (skipped,
with the handoff standing, when the tree is not recorded or not readable or the move
would loop), and writes one display-only `notice` row in the target's transcript naming
the new manager and the one it replaced. Neither can undo the handoff.

With `agent.session_manager_chain` on (off by default), `_outside_reach` also walks up
the manager line from the target's manager, so a lead reaches the workers it handed to
its conductor. The switch is read off the loop by `prewarm_enabled_check` and published as an
in-memory value (`manager_chain_snapshot`), so the synchronous gate, including
`close_target`'s no-suspension re-check, never loads config for it. The walk is live
and bounded by `MAX_MANAGER_CHAIN`; a manager that is
not open, an undecided record, or a loop withholds reach. When a manager closes,
`close_slot` calls `hand_back_on_close`, which gives each session the closed one
managed (handed to it, or created by it and never handed elsewhere) to the closed one's
own manager, or back to its creator when it had none. With
the switch off a closed manager's sessions keep naming it, and only the person reaches
them.

### Member callers: switch bypass, bounded by creator ownership

A crew member is a **conductor by design**: it dispatches work into worker
sessions it creates, patrols them, and reports back, with no operator
configuration. A member runs in TWO kinds of slot, and both are that operating
model rather than an optional capability, so both are recognised as a member
caller (`_member_caller`, the single predicate the switch bypass and the
ownership fence both read):

- **(a) its pinned DM slot** (caller key prefixed `member-`, created only by
  `POST /api/members/{slug}/thread`); and
- **(b) an ORDINARY dashboard chat slot** (`chat-<n>-<ts>`) whose bound memory
  store is that member's private V2 store — the store a DM slot would be bound
  to. A member agent (e.g. `kirocrew-conductor`) also runs in an ordinary chat
  slot bound to its V2 store, and its whole operating model (`session_create` /
  `session_send` / `session_read_message` / `session_stop` / `session_close` /
  `session_revive`) runs from there, so refusing it in a chat slot would leave the member
  chat-only in the surface it exists to drive. The identity here is the STORE,
  not the key: a store counts iff its config record carries a non-empty
  `owner_member` AND `memory_version == 2` AND that owner is still an active
  agent bound to exactly this store (`_store_is_member_owned`, read from the
  loaded config record — never the on-disk manifest, which would be blocking IO
  at the synchronous fence — and **failing closed** on an unreadable or degraded
  `memory_stores` section). Admission never widens to a private V2 caller whose
  store is not a crew member's. The gate carries the admission it made into the
  inner fence rather than letting the fence re-read the record later — see "A
  member-created worker stays inside its own private memory" below.

Two rules give a member caller its shape:

- **The `agent.session_control` switch does not gate a member caller.** Members
  work out of the box — this is the zero-configuration contract, and it is a
  deliberate trade-off: an operator who turned session control off has NOT
  thereby disabled member dispatch. The operator ceiling on that bypass is
  `agent.member_dispatch` (bool, default **true**). Left at its default it
  reproduces this exactly — the member bypasses the switch. Set to `false`, a
  member caller stops bypassing and falls back under `agent.session_control`
  like any ordinary caller, so an operator who withdrew session control can
  keep member DM threads chat-only without disabling the member itself. The
  ceiling is read at the switch gate (`member_dispatch_enabled()`) and, like
  the switch, **fails closed** — an unreadable config withdraws the bypass
  rather than granting it.
- **A member caller may only act on sessions it created.** Slot creation records
  `created_by` (the creator's caller key) in the slot's birth metadata; it is
  persisted with the session and rehydrated on restart (both restore paths). A
  sandboxed shell can write that line, so a restart keeps a creator only when the
  crew log's creation records name the same one (`metadata_codec._read_created_by`;
  the restore prefetch folds the tree first, `restore_inputs._seed_session_tree`).
  Otherwise the slot comes back as `unverified:creator`: fenced and matching no
  caller. So, with the Runtime Fabric on, the edge is committed BEFORE the birth record
  (`fabric_session_create.birth_and_edge`: `checked_edge` ahead of the birth write in
  `session_create`, and `fork_slot`'s `before_birth` for `session_fork`), one unit a
  cancel waits out, and the birth's two refusals
  (`caller_memory_changed`, `UnknownMemoryStore`) are asked before the edge as well
  as at the write: a crash never leaves a child whose claim the crew log cannot
  confirm. The edge goes into the log of the creator's session: its live handle's
  while its turn runs, else the id the session map holds for the key its turns run
  on (`fabric_session_create.creator_sid_at_mint`), so a create the gateway runs between the
  creator's turns (a batch `work_dispatch`'s starts) records it too. A creator with
  neither has no log: no edge, and the create's SEL row says `lineage_recorded:
  "false"` (with the runtime fabric off, main's answer: `_record_spawn` reports
  `True` with nothing written, so the row says `"true"`). With the fabric off the order
  is main's: the birth record first, then the edge (`spawn_edge._record_spawn`), each a
  plain await a cancel ends. A birth write that still fails after its edge leaves the edge, since no
  record withdraws one: the creator's `workers` fold and Crew panel show that child
  (`starting`, or closed) the way they show an unseeded child the creator closed,
  and no cap, admission, revive or posture walk counts it. That sentinel is never written over a claim the line holds (whichever
  path set it: this restore, a revive, a History reopen), so the next restore
  judges the claim again. A cron's `cron:<job id>` stamp names no session and is
  kept as written, except on a slot under a name the gateway gives its own tabs
  (`cron-`, `workflow-`): no cron's chat route opens one there, so that claim is
  fenced the same way and the tab stays its job's or run's.
  `authorize_target` refuses a member caller whose key does not match the
  target's `created_by` (`not_creator`, 403) — and this ownership boundary binds
  **even when the global switch is enabled**, so a member never widens to the
  ordinary caller's reach. It binds identically for case (b): the chat-slot
  member is fenced to the workers it created, never the user's own sessions.
  Every other refusal in the table above still applies to member callers
  unchanged.

Ordinary (non-member) callers other than the owner's Conductor (next section)
are untouched: they still require the switch.
The exceptions are `session_end_wait`, whose own creator fence (below, "Ending
a wait early") binds every caller class, owner sessions included,
`session_reload`, whose creator fence binds every caller class the same way,
and `session_set_color` and `session_set_note`, whose creator fences also bind
every caller class.

#### The owner's Conductor: the same bypass, the same fence

The shipped Conductor (`kirocrew-conductor`, and its deprecated alias
`kirocrew-ledger-conductor`) exists to open and drive worker sessions. When the
person starts it in their own dashboard tab, it gets the member bypass on the
member's terms, so conductor mode works on an install whose stored
`agent.session_control` is `false`:

- **Who.** `_owner_tab_conductor` reads positive identity off the caller's own
  slot: a `chat-` key; an agent in `CONDUCTOR_AGENTS`; no `_created_by` (only
  `create_session` writes it, so an empty value means a person opened the tab);
  no channel or cron link and not channel-born; not app-scoped and no non-user
  origin; and not a crew member, which keeps its own bypass. A cron tab, a
  channel-linked or channel-born session, a member's chat, and every session any
  agent created (the Conductor's own workers included) answer false at any depth.
- **The ceiling.** `_conductor_bypass` is that predicate AND
  `member_dispatch_enabled()`. One ceiling covers both dispatching callers, so an
  operator who sets `agent.member_dispatch` to `false` withdraws the Conductor's
  bypass too, and an unreadable or degraded `agent` section withdraws it exactly
  as it does a member's. `_dispatch_bypass` (member OR Conductor) is what the
  `session_create`, `session_fork` and `authorize_target` switch gates read.
- **The fence.** While the bypass is what admits it (`agent.session_control`
  off, read through `session_control_enabled()`, so an unreadable config counts
  as off), the Conductor is creator-fenced (`_conductor_fenced`, one more
  population of `_caller_is_ownership_fenced`). It reaches the sessions it created
  and nothing else: the person's other tabs and another Conductor's workers
  answer `not_creator`. `_delegation_lineage_fenced` treats it as fenced too, so
  neither it nor anything rooted in it binds a private-member store. With the
  switch on it is an ordinary owner caller, with the owner's reach, as before.
- **Its children.** A worker it creates carries `_created_by`, so the worker gets
  no bypass of its own and stays fenced whatever agent it inherits.

This narrows what an explicit `agent.session_control: false` withdraws, in the
same way the member bypass already does: the switch still refuses every ordinary
caller, and `agent.member_dispatch: false` is the operator's way to refuse
dispatching callers as well.

#### The strict-internal surface admits a crew member in either spelling, not every scoped caller

Every session-control route sits behind `_require_internal`, which first refuses anything
without a valid `X-Internal-Secret`. On the authenticated branch,
`_private_caller_refusal` captures the caller's canonical execution scope once
off-loop through `internal_memory_scope`, without opening learned memory:

- an **owner / Global-V1 caller** (no store scope) falls through to the handler,
  exactly as the surface behaved before member dispatch existed;
- a **crew member** is ADMITTED in either spelling — a `member-*` DM slot, or an
  ordinary chat slot bound to that member's private V2 store
  (`member_admitted_to_scoped_surface`) — while the surface is reachable for it — `agent.member_dispatch` OR the global
  `agent.session_control` switch — so its request reaches `session_control.py`
  where the creator-ownership fence above does the real gating;
- **every other scoped caller**, including a member while BOTH switches are
  off, keeps the `member_scope_denied` 403;
- an **unavailable or mismatched execution identity** returns
  `member_identity_unavailable` 409.

The gate reads the SAME two switches the switch gate does — `member_dispatch` is
a bypass ON TOP of `session_control`, not a replacement, so a member with
`member_dispatch` off falls back UNDER the global switch rather than out of a
surface the operator left open to everyone. All reads fail closed on an
unreadable config, so the surface can never open wider than the two switches
behind it. The member DM admission does not widen other scoped callers' access
or replace the creator-ownership checks in `session_control.py`.

#### The owner's own tab keeps the owner's reach

A scopeless (owner / Global-V1) caller gets no verdict from the gate above, and
`_caller_is_ownership_fenced` deliberately leaves a tab the person opened unfenced.
From that tab, `session_send`, `session_read_message`, `session_stop` and
`session_close` reach a same-workspace session it did not create; every refusal in
the table above still applies. The fence follows authority, and that tab's
authority is the person's own dashboard session: working across the tabs they
opened by hand is what these tools are for. Run controls differ on purpose
([subagent](subagent.md): `_run_belongs_to_caller` scopes every internal caller to
its own runs), because a subagent run belongs to the one session that started it.
Every population `_caller_is_ownership_fenced` names stays fenced, including any
session an agent created, at any depth. The accepted cost is that an injected turn
in the person's own tab has the person's reach; setting `agent.session_control` to
`false` withdraws it. Pinned by
`test/test_session_control_member_gate.py::TestOwnerCallerReach`.

#### A created worker receives one execution identity

`create_session` captures the caller's canonical execution before asynchronous
project or template resolution. An omitted member inherits the caller; an explicit
member uses its existing stable member/store identity under the ordinary
delegation rules. Template and project choices do not select memory. An explicit
TEMPLATE named by a caller that carries an execution keeps that caller's store and
member identity and takes the template's selection namespace — `selection_kind`
`"template"`, the requested name as `selection_name`, the resolved provider
template as `template_id` — through `ExecutionContext.with_template`, the same
rewrite the subagent admission gate makes for `spawn_run(agent=…)`. The record
therefore says whose memory the child runs on and, separately, what was picked to
run it: a member's child that selected a template is that member's delegate. The
member operating protocol and briefing are withheld from every child regardless,
because no created worker is the member's DM thread — `ContextBuilder` delivers
that desk only where the caller's `member=` argument names it, and the template
namespace is the second, independent reason
(see [memory-skills-hooks](memory-skills-hooks.md)). A caller whose member has
no persisted `member_id` keeps its identity and rules through a different record
shape: its member is named by the selection alone, so the arm keeps that selection
and changes only the template with its own `replace` — `with_template` would leave
the child attributed to no member, which is the shape the spawn gate mints for that
caller. The child's
execution record is published before slot metadata, broadcast or provider startup.
Publication failure retracts an idle empty child and reports the actual failure.

Member scope is not itself the thing that bounds cross-member delegation — the
authorization below is. The existing session-control switches, creator ownership
fence, application scope and approval policy remain independent. Memory identity
failure is explicit and never substitutes Global.
Incognito and temporary children inherit the stricter retention mode.

#### Who may bind a child to a private store

Selecting an agent is a caller-supplied string, so it cannot itself authorize the
private V2 store that agent names. `create_session` therefore authorizes the
child's private binding ONCE, at the single point where every branch of agent
resolution has produced its final route, and before the slot is allocated. Placing
it per branch is what left the surface open: the explicit member selection, the
inherited caller execution and the caller-agent fallback all reach a member store,
so a check on one of them leaves the others.

A private member store is reachable on two authorities and no others:

- the store is the caller's OWN, which needs TWO sources to AGREE: this process's
  own vouched identity for that session, and the session's durable execution
  record. Neither alone is admissible. The record is metadata on the caller's own
  transcript, so by itself it answers a question about the caller with the
  caller's own claim. The vouched identity is written only by
  `bind_session_execution`, which no session can reach, and only when the store it
  publishes was established independently of that record — a publication that
  carries the owner over FROM the record, as a provider template switch does, does
  not vouch for it, because vouching a value the session chose would make the two
  sources one. A dashboard fork also copies its child's identity from the source's
  record, so it vouches only on this gateway's own word about the source:
  `source_vouch_agrees` answers yes when the source's in-memory vouch, or after a
  restart its durable vouch copy while config still gives that member that store,
  names the same member, store and memory mode the child copied. A source record
  rewritten to a peer's store disagrees with that word, so its fork publishes
  unvouched. The same rule covers an agent's `session_fork`, which reaches the same
  binder through `fork_slot` after its caller passes `authorize_target` on the
  source. Claiming it is OPT-IN: the default is not to
  vouch, so a binder that says nothing about provenance publishes the record and
  claims no authority, and a caller that should have claimed it fails loudly at a
  refused dispatch rather than quietly widening access. An owner's pick of a member
  for a dashboard tab or member DM thread (`_pin_private_agent_assignment`) vouches:
  every caller authorizes the owner's request first, and the store it publishes is
  the one config resolves for that member, never one carried from the record. A
  member-LESS identity is never
  vouched even when its caller asks: no member means the Global store, and the admission
  identifies its caller by member, so the entry could never be admitted.
  A record published elsewhere can also leave a vouched entry behind.
  Agreement therefore fails closed against a forged
  record and against a stale vouched entry alike. `slot.agent` and
  `slot.memory_store` remain inadmissible, and not only because a later write can
  change them: both are rehydrated from that same record on restore;
- the caller's delegation lineage is not fenced (`_delegation_lineage_fenced`, the
  live `_created_by` walk below): the owner's own dashboard session, or an agent
  chain rooted in it. This keeps the shipped capability: an owner reopening member
  conversations and dispatching member workers, directly or through a conductor
  started in their own tab.

The vouched half is held in this process, and the gateway also writes a copy of each
vouch to `vouched-executions/` at the data-home root. Every sandbox masks that leaf and
agent file tools refuse it, so only the gateway writes it; it is NOT under `trust/`,
which sandboxes keep writable for the audit log. The copy is removed wherever a vouch is
withdrawn on purpose (a privacy tightening, a selection rollback, an explicit clear) and
when the transcript is deleted, but not on cap eviction or restart. After a restart, the
next gate-verified admission re-vouches a member DM key whose slug the durable record
agrees with, or any other key whose disk copy, durable record, privacy mode and the
member's configured store all agree. A session that rewrites its record to name a peer's
store matches neither source and stays refused.

For an operator, recovery after a gateway restart or a cap eviction is normally
automatic: own-store dispatch self-heals at the next gate-verified admission, when a
member DM key agrees with its record and the config, or the durable
`vouched-executions/` copy agrees (`revouch_at_verified_admission`). Only when neither
source agrees does a member session's worker dispatch keep answering
`memory_delegation_denied`; the fallback is the owner running the dispatch from their
own chat tab, or starting a new chat with that member's agent and dispatching from
there. A new member chat is vouched when it is created, because the vouching binder
(`_pin_private_agent_assignment`) runs while a chat has no messages. Picking an agent
again on the refused chat does not recover it: a different member is refused
`member_session_pinned`, and the same agent is recorded through
`record_agent_selection(replace=True)`, which re-publishes the record without vouching.
The `session_create` tool reply names only the remedies that work
(`_create_refusal_remedy`). Closing a tab is NOT such a trigger — a non-destructive close and an
idle archive both retain a persistent session's vouch, because the conversation is
recreated from the warm pool on resume and the turn-start rebind publishes nothing when
the selection has not changed, so withdrawing there would charge a restart's refusal to
closing a tab. The refusal
the caller sees names neither store nor member, so it is the server-side cause line that
tells an operator a dropped entry apart from a record that disagrees with what this
process committed; a member cannot diagnose which it hit from the refusal alone.
The cause line also names, on its own, the caller class no re-bind can help: a
caller whose own record is on the SHARED store (a Global-V1 crew member's DM
thread, or an agent-created Global-store session under a carried fence verdict)
is never vouched, because `bind_session_execution` vouches only a truthy
`member_id`, so without that line every such refusal would read "no vouched
identity" and point the operator at a restart or cap churn that is not the
condition. The line says the caller holds no private store of its own for the
selected member's to match and names the two remedies (a template dispatch, or the
owner's own tab), while still naming neither the store nor the member.

The vouched half is also BOUNDED, by one named count cap. The population is not the
set of live sessions: every persistent `bind_session_execution` that establishes its
own store vouches, and several
of its callers mint a key per REQUEST rather than per session — a webhook that sends
no `sessionKey` gets a per-second one, a task runner refine run gets one per run — so
uptime alone would grow the map until the process restarted. Each such producer
releases its own entry at teardown where it has one, and the cap is the backstop for
the producers that do not. Passing the cap evicts the LEAST RECENTLY USED entry — a
successful own-store admission refreshes its entry, so recency follows USE rather than
birth and churn from the teardown-less producers falls on idle keys instead of on the
member session still dispatching through its own. Eviction drops only the in-process entry: the next gate-verified admission re-vouches
from the durable copy as after a restart, the same fail-closed direction when the
sources disagree, and it never touches a durable record.
Overflow is counted and reported, so an evicted entry is distinguishable from one
never vouched — both read as absent. A refusal also records its CAUSE server-side —
authority this process does not hold, against a record that disagrees with what it
committed — so an operator can tell a restart-dropped or evicted entry from the forgery
the agreement exists to refuse. The caller's own refusal still distinguishes neither,
and the log names neither store nor member, so it is not a second disclosure channel
for what the refusal withholds. Two bounds are declared, one per dimension the map
adds: the entry COUNT, and the length of each retained STRING, since 4096 rows of an
unbounded field is unbounded. The string bound is the repository's shared bound for
names and ids, and an execution carrying an oversized field is DROPPED rather than
truncated — a truncated identity would compare equal to the session that owns the
shortened form. The retained key needs no bound of its own: the vouch runs strictly
after the durable write, so the map cannot hold a key the record cannot carry.

A member caller (fenced through the carried member verdict) and every caller whose
delegation lineage `_delegation_lineage_fenced` fences are refused with
`memory_delegation_denied` (403): a cron slot, a member DM slot naming a PEER
member's agent, a channel-linked creator, anything any of them created — the
fenced caller's unfenced deputy — and a chain whose lineage cannot be walked. An app-token caller never reaches the route (`internal_secret_required`)
and an app-scoped one cannot create at all. The refusal names neither the store nor
the member, so it cannot confirm a guessed agent name.

The verdict is the one the HTTP gate settled on the caller's verified scope,
carried in as `caller_fenced` exactly as the other routes carry
`precomputed_ownership_fenced`; absent, it is evaluated inline. It is only ever
read as a REFUSAL, so a config record that stops saying "member" between admission
and this check can turn a refusal into an admission the owner already holds, never
the reverse.

A session with native provider context cannot change members in place. An unused
chat may select a member only with selection revision checks covering prewarming,
resume pointers and late provider completion. Interactive creation and
`session_create` use the same execution selection rules.

### The fence propagates to what a fenced caller creates

`_caller_is_ownership_fenced` covers three populations, not two: a member DM slot,
a cron slot, and **anything either of them created**. The third is the one a key
prefix cannot see, and without it the fence buys nothing. A created child is minted
with a plain `chat-` key and INHERITS its creator's agent, so a fenced caller
running a session-control agent would otherwise get an unfenced deputy for free:
create a child, seed it, and the child — an ordinary caller by key — reads any
same-workspace session and reports back through the transcript its creator is
allowed to read.

The case-(b) member is kept FENCED by the decision the HTTP gate already made,
not by re-reading its member status at the fence. The gate admits a member on the
caller's VERIFIED private scope; the inner fence, left to itself, would re-derive
member-ownership from the MUTABLE config record via `_caller_is_ownership_fenced`
→ `_member_caller` → `_store_is_member_owned` — and that read happens after the
body read and the prewarms have suspended. An operator's own config writer can
change the record in that window in ways that are all legitimate writes, not
corruption: un-assign the member (`owner_member` cleared, `memory_version` still
2), drop `memory_version` (the loader coerces a missing key to `1`), or drop the
entry outright (a malformed entry is silently discarded). After any of them the
record no longer says "member", `_member_caller` goes False, and the fence would
collapse to `bool(_created_by)` — so a chat slot with no `_created_by`, with the
global switch on, would reach a foreign same-workspace session it did not create
(a silent cross-session transcript read). Guarding that by classifying the store
more finely does not hold: whatever property of the record the fence keys on, a
config write can remove it.

So the verified admission travels with the request instead. `_private_caller_refusal`
marks the request when it admits a crew member (either spelling), every route reads
the mark back (`_carried_fence`) and hands it to `stop_target` / `close_target` /
`send_to_target` / `read_messages` as `caller_fenced`, which forward it to
`authorize_target` as `precomputed_ownership_fenced=True`. A member admitted as one
is creator-fenced for the whole request, whatever the record says a beat later. An
owner / Global-V1 caller carries nothing (`None`) and its fence is evaluated inline
exactly as before member dispatch existed — so a plain chat tab bound to a legacy V1
NAMED store keeps the owner reach the gate admitted it with; nothing about a
non-`default` store narrows it to creator-only.

The switch BYPASS is the one thing that still reads the record live, at every gate
(`_member_bypass` → `_member_caller`): a member the operator un-assigns loses its
bypass at once and falls back under the global switch. That direction can only
tighten, so re-reading there is correct where re-reading at the fence was not.
`_store_is_member_owned` itself is a single fail-closed boolean — `True` only for a
record with `memory_version == 2`, a non-empty `owner_member`, and that owner still
an ACTIVE agent bound to exactly this store (a deleted crew leaves its store record
behind with `owner_member` set but no agent, and must not keep the bypass); every
other answer, including an unreadable config or a degraded `memory_stores`
section, is `False`, which withdraws admission and the bypass and can never open
the surface wider than it is.

`_created_by` is the attribution marker, and it needs no lineage walk:
`create_session` is its ONLY writer, so a non-empty value means "an agent made
this session" at any depth. `_caller_is_ownership_fenced` reads this marker alone
for the ownership boundary `authorize_target` evaluates on every verb: ANY
agent-created session is fenced there, so a created session reaches only slots it
created itself and nothing an unfenced creator could reach. A person's own tab and
a fork reach `get_or_create_slot` directly and stay unattributed, so ordinary human
use is unaffected.

The one place an owner-rooted agent chain must be LET THROUGH is the
private-member delegation gate in `create_session`: a conductor the owner started
in their own tab has to be able to mint private-member workers, while a conductor
rooted in a cron, channel link or crew member must not. That decision is made at
the gate alone by `_delegation_lineage_fenced`, read once per create and never by
`authorize_target`, so permitting the owner-rooted dispatch never widens the
per-verb ownership boundary. The gate walk climbs the `_created_by` chain LIVE at
each hop: a creator that is now a crew member, carries a channel link, or is a cron
tab fences the whole chain the moment it does -- there is no frozen verdict to go
stale, so a mid-chain takeover cannot leave an "unfenced" answer behind. The walk
ends unfenced only at an unattributed root (the owner's own tab or a fork); it
fails CLOSED on any gap -- a hop whose creator slot is gone, or a chain past the
depth bound -- so a chain whose middle slot has been closed loses dispatch rather
than widening reach. No verdict is stored on the slot and none is persisted: the
owner-rooted answer is recomputed live from the chain at each delegation, so a
restart changes nothing about the boundary.

The same attribution is the one lineage fact the child's append-only crew log
records: its `session/opened` carries `parent {slot, sid?}` -- `_created_by` as the
slot, and `_created_by_sid`, the creator's ACP session id frozen at mint from the
live caller handle -- but only while the slot carries the in-memory mint witness
(`_lineage_minted`); the `created_by` restored from transcript metadata after a
restart serves this fence and never the crew log (see `crew-log-emitter.md`). The
fence above reads the slot; a fold that builds the tree of sessions reads the crew log.

#### A member-created worker can itself dispatch — the nested-conductor design

Case (b) keys member identity on the STORE, and `create_session` binds a member's
child to that member's own V2 store at birth (the execution record published in
`_persist_birth`, admitted by the own-store authority above). So a worker the member
spawned is ALSO on a member store, which means `_member_caller` case (b) is true for
it too: with
`agent.member_dispatch` on, a member-created worker passes the HTTP gate and
`_member_bypass` and can `session_create` its own children — grandchildren of the
original member — without the operator's global `session_control` switch. This is
INTENDED, not an accidental widening: the conductor model is recursive by design (a
`kirocrew-conductor` dispatches a `kirocrew-conductor` child for a sub-goal that
itself decomposes), and depth is bounded elsewhere — the conductor agent caps
nesting (children may conduct, grandchildren may not), not this fence. For a Bot
the client side opts in per Bot and bounds the depth by lineage: a worker
receives the session-control mount, the conductor grants and the conductor rules
only when the Bot's owner set `worker_conducts` AND the Bot's own thread created
it (`members.conducting_worker_session`; crew-mode.md, "A Bot's worker conducts
only when its owner says so"), and a conducting worker's own children, created
by a `chat-` key, are never marked, so the server-side admission below is what
they keep and the mount is what they never get. Every node
in that tree stays bounded by the SAME ownership fence: a worker reaches only the
grandchildren it created itself, never the user's own sessions and never a sibling
worker's, because `_created_by` is checked at each hop. The population the
store-as-identity predicate admits is therefore "a crew member and its own dispatch
tree", each member-store node fenced to what it created — the recursion carries the
operating model down without carrying reach across it.

There is deliberately NO attendance exemption. `_ChatSlot._human_seen` looks like
the right hatch and is not: it records that a human has EVER driven the slot, is
monotonic and persisted, and says nothing about who authored the turn running now.
Releasing the fence on it would hand the creator its deputy back for the price of
the user glancing at the tab once — cron creates the child, the user types into it,
and from then on every cron-authored turn in that child runs unfenced. The question
the predicate can answer is "whose authority is this session", not "is a person at
the keyboard", so a person working in an agent-created session keeps that session's
reach rather than their own.
The member-facing tool surface is the ordinary `kirocrew-dashboard` `session_*`
tool set, mounted **per session** rather than through the on-disk agent
template: a member DM session's ACP `session/new` **and `session/load`** carry
the dashboard server as a session-level `mcpServers` entry (built by
`members.member_dispatch_session_server`, identity via `KIROCREW_SESSION_KEY`
in the entry's env, plus `KIROCREW_BOUND_PORT` — the entry's env is built from
scratch rather than inherited, and a child left to rediscover the port falls
through to the run-marker check, which needs an `lsof` view the sandbox's user
namespace does not have, so a gateway on any non-default port would be dialled
at the default one) — both establishment paths, because `session/load`
re-initializes the session's MCP servers, so a resume that skipped the
injection would strip a member thread of its tools mid-conversation. On the
KAS backend the wire agent projection additionally grants the server in
`tools` plus the member's approval-free dashboard verbs in `allowedTools`
(ceiling-filtered like every other grant): `_MEMBER_DASHBOARD_GRANTS`, the
conductor's set (`_CONDUCTOR_DASHBOARD_GRANTS`: `session_create`,
`session_read_message`, `session_status`; no folder verb) plus `session_send`,
`session_broadcast`, `session_stop`, `session_retry` and `session_close` — the write verbs are safe to auto-approve for a member *specifically* because the
`created_by` ownership fence above bounds them to worker sessions the member
itself opened. Member sessions also bypass the provider warm pool
(`bypass_member`): a pooled child was spawned with no session key on the
default backend, so a warm hit would skip both the member backend route and
the mount. The member backend is `agent.member_acp_backend` (default `kas`),
and requires a wire-capable backend (`ACP_BACKENDS_MEMBER_DISPATCH`: the
claude seam, KAS, codex, opencode, goose, deepseek and pi). A Bot's chat on
strands mounts it too, where the gateway serves an agent socket
(`member_dispatch_backends()`, which asks when it is called): session control
alone, with no crew panel, and its server authenticates on that socket, as
`kirocrew-core` does there. Native Windows has no agent socket, and elsewhere
the bind can fail; with no socket strands is outside and its Bot chat is a
plain chat. The same holds on a gateway that is pid 1 (a container's first
process), whose pickups the server's client drops. A Bot
reaches strands only through a stored `agent.member_acp_backend`, since a Bot
that inherits or is pinned to strands runs on KAS. A stored `kiro`
there reads as KAS at config load (`_read_backend_choice`), because Bots
run on KAS as their Kiro backend. kiro-cli v2 reads its template from disk and
exposes no per-session channel, so a member session that still lands on it (the
selection gate's floor) runs as plain chat — the tools are simply not mounted,
never mounted-and-refused. Codex qualifies
because `providers/mirrors/codex.py` already gives it a per-session array and
its routing is `SESSION_CONFIG`, a member of `ENFORCED_ROUTINGS`, so
`_apply_session_permission_routing` refuses the session outright when
`mode=read-only` cannot be armed — what was missing was the decision, not a
mechanism. `tool_gate.is_enforced` is true for opencode as well, on
`VERIFIED_SEEDED_SETTINGS`: the value is seeded into the child's environment and READ
BACK from the harness's own config resolution before the first prompt, so a session
that cannot establish the asking posture is refused there too, and
`providers/mirrors/opencode.py` documents `permission_surface_owned` as
accepted-and-ignored for exactly that reason. deepseek's routing, `VERIFIED_GATE_EXTENSION`, is enforced too: Crew's gate plugin answers every tool call with `ask`, and its load marker is read back before the first prompt. deepseek has no mirror, so its member array comes from `AcpClient._mirrorless_member_mounts`: only the member mounts, with `disabled` honoured and a narrowed tool withholding its whole server, since no mirror carries a per-tool deny there. An element that cannot start fails the whole deepseek session, so an entry that does not resolve is never placed.

### The crew panel rides the same vehicle

A crew member's DM session mounts a SECOND session-level server, `kirocrew-panel`,
by which the member publishes its own webview: `panel_publish` sends a JSON object
and names a template, and the Members page Dashboard tab renders it. Same vehicle,
same reason. The server is `opt_in` in `agent._MANAGED_MCP_SERVERS`, so no spec
emits it, and the Capabilities editor's "Add configured MCP connection" list is
built from CONFIGURED connections rather than from host-managed opt-in servers, so
it never appears there either. Without this mount the only remaining grant surface
is a hand-typed custom connection colliding with the managed name, and no crew can
publish a panel at all.

The element is `members.member_panel_session_server`, composed by the one writer
`members._member_session_element` that also builds the dispatch entry, so both
carry `KIROCREW_SESSION_KEY`, `KIROCREW_BOUND_PORT` and the managed `KIROCREW_HOME`
override by construction. On the KAS backend the wire projection grants
`@kirocrew-panel` in `tools` plus `_MEMBER_PANEL_GRANTS` in `allowedTools`,
ceiling-filtered like every other grant.

Both panel verbs are approval-free, and the reason is worth stating because
`mcp_panel`'s own module doc forbids an `autoApprove` key on that server. The two
paths differ in exactly the thing that rule is about: an `autoApprove` key is
resolved inside kiro-cli, emits no permission request, and so skips
`hooks.on_tool_call` and the governance ceiling with it, while a grant in
`allowedTools` is filtered by `kas_agents._ceiling_permitted` through
`may_skip_gate_now`, which fails closed. `panel_templates` is a read.
`panel_publish` is a write, and it passes the invariant the dashboard grant sets
are judged by -- a granted verb may create or read, never mutate something that
already exists and is not the agent's own -- because the panel it writes is the
calling crew's own: the server takes no crew or session argument, resolves the
publishing crew strictly from the calling session, and refuses a subagent rather
than walking `/proc` ancestors to its parent's panel.

Two operator switches, asked per server rather than shared. `agent.crew_panel`
(bool, default **true**) is the ceiling, read through `members.crew_panel_enabled`,
which fails closed on a raising read AND on a config that loaded having discarded
the `agent` section -- `load()` coerces a malformed section away and falls back to
the permissive default, so trusting that default would be a fail-open. A
whole-server `disabled` on `kirocrew-panel` withholds the mount too, for the reason
it withholds the dashboard one. Neither switch is inherited from the other server's
answer: an operator who withdrew session control keeps the drawer, and one who
switched the panel off loses only the panel. The grant follows the mount in the
same call (`AcpRuntime._mount_member_panel` returns both), so a switched-off server
is never both named in `tools` and pre-approved on the session that is not mounting
it.


Which code appends the entry depends on who composes the array.
`AcpClient._append_member_dispatch_server` serves the backends whose array the
CLIENT builds — claude's, opencode's and goose's (none is in
`ACP_BACKENDS_ACP_RUNTIME`) — and honours the permission-surface precondition
there for an UNENFORCED routing only: claude's is `SEEDED_SETTINGS`, declared and
not enforced, so `_permission_surface_governed` (this client authored
`settings.local.json`, or a sibling's file passed share validation) stands in for
the read-back this core does not have,
while a harness whose routing is enforced must not be held to a file it never writes.
A runtime-served harness never reaches that helper: codex's array comes from
`AcpRuntime._mirrored_session_mcp`, and `create_session` / `load_session` append the
member entry themselves keyed on a non-empty `member_session_key`, which
`AcpProvider._member_session_key` returns only for a member key on a backend in the
set. The agent spec cannot supply the server instead:
`mirrors.identity.identity_bound_crew_servers` withholds the spec-described spelling
of it, because such an element carries no session identity and would answer
`identity_unattested` to every verb.

Two operator switch-offs bind the mount, and both are asked wherever the array is
composed. Switching the dashboard server off WHOLE (`disabled`) withholds it with no
backend condition: the form has no per-call spelling, so no harness can refuse a call
to a server it was handed, and the `tools` allowlist that keeps a disabled server out
of the spec-described half of the array does not reach an element a composer appends
itself. `AcpClient` reads the projection's `disabled_servers`; `AcpRuntime` asks
`session_mcp.session_mcp_server_is_disabled` on its create and resume paths, through
that reader rather than a projection field because KAS has no mirror to carry one, and
from the spec scope its host actually resolves the agent from
(`overlay_project_scope`). On KAS the member GRANT follows the same answer, since the
widening is approval-free. The resume half matters on its own: `session/load`
re-initializes the session's servers and would otherwise re-mount what `session/new`
withheld. Switching off one TOOL of that server is narrower and is weighed against the
backend: where withholding the server is the whole of its per-tool deny channel
(`mirrors.registry.PerToolDeny.WHOLE_SERVER`, no shipped harness) the mount is withheld
too, while Crew's relay hides the tool on goose and the other `RELAY` harnesses, codex
refuses the call at permission time and claude's and opencode's
deny rules refuse it inside the harness, so they keep their mounts. A
server the projection could not keep narrowed on THIS session
(`SessionProjection.unhonoured_servers`) is withheld from the mount on every backend. Because the mount is
session-scoped, no other session on the same agent template gains the tools,
preserving the two-part grant for ordinary agents (the switch AND the
per-agent server assignment).

### Cron callers: unattended admission, bounded by the same fence

A cron job's own slot (`cron-<job_id>`, minted at run start by
`ensure_cron_slot` so identity exists while the turn runs — with
`inject_cron_result_to_dashboard` as the idempotent delivery-time fallback
creator) is admitted to the surface even though nobody
is watching it, so a scheduled run can enumerate work and dispatch a session per
item. Three refusals had to move for that, and one deliberately did not:

- **The unattended caller refusal now covers `workflow-*` only.** What must not
  happen is a scheduled job reaching the user's OWN conversations, which is a
  question about scope, not attendance — an unattended job already starts a turn
  in the session that owns it every time it delivers with
  `send_message(session="origin")`. A cron can be held to that scope; a workflow
  result slot cannot, because it is minted only once its originating tab is gone
  and so has no owner to fence it to. Membership of `UNATTENDED_SLOT_PREFIXES` is
  the fail direction for any prefix added later: a new unattended surface is
  refused as a source until it is given a fence of its own.
- **A `cron:<job_id>` link is exempt from the caller-side channel-link
  refusals.** Those exist for channel links, where a read lands in front of a
  Slack or Telegram audience. A cron tab's link names the job's own run
  transcript and republishes to nobody. The TARGET-side refusal is not exempted.
- **The `created_by` fence binds a cron caller exactly as it binds a member**
  (`_caller_is_ownership_fenced` is the single predicate both admissions and the
  fence read, so they cannot drift). A cron reaches the sessions it created and
  nothing else, fail-closed on an unowned slot. `unattended_target` still stands,
  so a cron cannot reach another job's tab. A slot a script cron opens through
  the chat routes carries `_created_by` as well, set to its `cron:<job id>` key
  (`cron:app:<app>/<job name>` for an app's job, `cron_creator_stamp`),
  so that slot reads as the job's and never as the user's own tab, and the chat
  routes apply the same fence: a `cron:` caller that names another creator's
  slot, live or persisted, is refused with `not_creator`.
- **The global switch still gates a cron.** Unlike a member, a cron gets no
  bypass: the switch is the user's statement that agents may open and drive
  sessions at all, and a job running while they are asleep is the last caller
  that should be exempt from it. A script cron that presents its `cron:` key
  meets the same refusal on the two chat routes it writes to. The
  `agent.session_control` entry under Configuration states that rule and its
  scope.

**An APP-owned cron is refused, and ownership is read from the job.** This is the
one place admitting a cron would otherwise open something. `_app` is how every
other isolation decision recognises an app, but `inject_cron_result_to_dashboard`
mints the cron tab WITHOUT `app=`, so an app's own scheduled job arrives with
`_app == ""` and would pass the check beside it. An app could then create a
persistent, sidebar-visible session that is not app-scoped, which is exactly the
confinement escape the `_app` refusal exists to prevent, reached through the app's
cron instead of its session. `_app_owned_cron_refusal` therefore reads ownership off the job, which has **two
spellings** because two writers record it differently: the app cron SDK tags
`created_by = "app:{app_name}"`, while `mcp_cron`'s own `cron_add` records the
calling session in `session_key` and never writes `created_by` at all — so an
app-scoped session's job carries its authority only in the second. Both are
checked, and the second delegates to `_app` on the owning slot (resolved through
`caller_slot_key`, not a naive `removeprefix`) rather than re-deriving app-ness, so
there is one definition of "is this an app". **A new job field that can name a
principal is a hole until it is added to that function.** The refusal code is
`app_owned_cron_caller`, distinct from `app_scoped_caller` because callers render
that one with app-session wording that would misdescribe a cron. A job the registry
cannot produce, or a registry that cannot answer, refuses with
`cron_owner_unverifiable`: "could not verify the owner" must not read as "has no
owner", and nothing legitimate is refused by it because a cron whose job is gone is
not running.

A job whose `session_key` names a session that is no longer open also refuses with
`cron_owner_unverifiable`. Its `_app` lived only on that slot, because
`cron_add` records the caller in `session_key` and never writes `created_by`, so
allowing it would let an app create a cron, close its session, and have the job
dispatch a persistent non-app session this gate can no longer recognise.

**A person's job outlives its tab.** When a managed `cron_add` runs,
`POST /api/crons/tools` has already verified the caller and holds the live slots, so
it asks `is_person_tab`: is the caller's slot live, `SlotOrigin.USER` and without
`_app`? The check is positive on purpose: a cron's own tab and every session
descended from one are `SlotOrigin.CRON` with no `_app` while they act for whoever
owns that job. A yes reaches `cron_add` as `CallerContext.person_tab`, and the job
stores its own `session_key` as `person_owner_key`. With the owning session closed,
the gate passes a job only while `person_owner_key == session_key`; `created_by`
`app:` and a live app owner still refuse first. Everything else with a closed owner
still refuses: an app's job, a job a cron created, a job from before the field, one
created without the dashboard (the CLI fallback), and one `cron adopt --session-of`
moved, since that changes `session_key` and leaves the record naming the old owner.
`CallerContext.from_meta` never reads the flag, and no update surface (MCP
`cron_update`, dashboard `PATCH`, CLI `cron update`) writes the field, so the record
can be changed only where `session_key` itself can. The operator still recovers a
refused job with `kirocrew cron adopt <id> --release` (or `--session-of` an open
non-app tab); a released job carries no `session_key` and passes this gate.

**A Bot's helper schedules for the Bot.** On the same `cron_add` the route also asks
`helper_bot_thread_key`: walking `_created_by` (the creation stamp `session_create`
and `session_fork` write, which no handoff, adoption or release moves) up the live
slots from the caller, is the first Bot thread (`slot_ownership.is_member_thread`) it
meets the one that started this session, directly or through sessions it started?
Then, off the loop, `runs_as_bot_of`: does the caller's execution record name that
thread's member, persistent? Both are the records `cron_add` captures a job from, so a
session the thread started as another crewmate keeps its own key and its job runs as
that crewmate. Two yeses reach `cron_add` as `CallerContext.bot_thread_key`, and the
job records that thread's `effective_session_key` as its `session_key`, exactly the
owner the Bot's own `cron_add` writes, so the Bot's thread lists and manages it and its
results go there. `is_person_tab` is then asked of that thread, because it is the owner
the record names. A restricted caller (`is_restricted`, or a restricted record), a
caller with no live slot, and a line that leaves the live slots before a Bot thread
keep their own key, so a restricted helper still meets the store's refusal of a
persistent schedule. `from_meta` never reads the field, and nothing changes for a job
that already exists: who may act on it is still the exact `session_key` match.

Applied at both
caller-side sites so the two halves stay mirrors, and scoped to cron callers so no
other caller pays for the lookup.

In `authorize_target` this refusal sits **before** `_resolve_slot`, unlike the other
caller-side refusals. A caller refused for its own identity must learn nothing from
the attempt, and resolving first makes the refusal an existence oracle: a guessed
target answers `target_not_found` (404) when it does not exist and the refusal (403)
when it does, so a caller allowed to touch nothing could enumerate the user's
session keys and titles by the shape of the error. The unattended prefix gate is
already on that side of the resolution for the same reason. The pre-existing
caller-side block below the resolution (`app_scoped_caller`, `remote_credential_caller`, `ephemeral_caller`,
`linked_session_caller`, `mirrored_caller`) has the same shape and is left as it is
here: moving those changes refusal precedence for callers that exist today.

A session a cron creates is tagged `SlotOrigin.CRON`, not `USER`. A cron's own
slot carries that tag so its output stays outside the `slots:user` WS scope, and
a USER-labelled child would hand it that exposure by the route of creating a
session and writing there instead. The tag follows the caller's AUTHORITY rather
than its key prefix, for the same reason the fence does: a child inherits its
creator's agent, so a cron's child can itself call `create_session`, and a
prefix-only test mints THAT grandchild `USER` because its caller key is a plain
`chat-`. `create_session` therefore reads the caller slot's own `_origin` as well,
which carries the tag transitively to any depth. Only app tokens are filtered by
origin (`_serialize_for_client` returns the unfiltered payload to a dashboard
user), so a CRON-origin descendant stays in the sidebar exactly as a cron tab does.

Capability remains bounded per agent, which the slot-key prefix could not see:
`@kirocrew-dashboard` is an opt-in per-agent server, absent from the default
agent's spec, so a job whose agent does not mount it never has the verbs at all.
A cron whose fan-out must run without an approval prompt needs the write verbs in
its own agent's `allowedTools`; `_CONDUCTOR_DASHBOARD_GRANTS` deliberately
withholds them, because a conductor agent also runs in dashboard sessions where
no ownership fence applies.

Two notes on scope:

- **Only sessions the dashboard currently holds are addressable.** A closed tab
  is out of reach on purpose — waking one would resurrect a conversation the
  user put away. This is narrower than `list_sessions`, which also lists history.
- **Every target-taking tool is on `CHANNEL_AGENT_BLOCKED_TOOLS`, including the
  read.** A channel agent is contained to channel posts, and session control
  crosses that boundary in both directions: a stop or close reaches the user
  through one of their dashboard transcripts, and `session_read_message` pulls a
  private dashboard conversation into a channel other humans can see. Containment
  is about what crosses the boundary, not about who writes, so the read is
  blocked alongside the rest. `session_create` earns its place for a different
  reason: it writes nothing into an existing conversation, but it puts a
  persistent, sidebar-visible session outside that containment.

All these tools additionally require a **signed** caller identity
(`_resolve_session_key_strict`), not the lenient `/proc` ancestor walk. A
subagent spawned by `spawn_run` lives under its parent slot's process tree, so
the walk resolves it to the parent — and since authorization here is entirely
"what may this session reach", that would let a subagent read or stop the
parent's sibling sessions. A caller the gateway issued no key to is refused with
an explanation rather than silently borrowing one.

The routes are **strict-internal** (`_STRICT_INTERNAL_API_PATHS`): loopback plus
`X-Internal-Secret`. No browser calls them, and they are the entry point to
opening, stopping, and reading another live conversation. A loopback request with
no secret falls through to cookie auth, which admits only the owner's or a
teammate's dashboard session (`require_owner_dashboard_request`; any other gets
403 `owner_only`) and keeps an app token under its own scope
(`token_auth.token_auth_middleware`). The MCP process holds the secret; an agent's own sandbox does not
(the gateway mints the secret in-process and never puts it in an agent's env),
which is why these are tools rather than something an agent can curl.

Each handler **re-asserts** `request["internal_auth"] is True` rather than
trusting the path classification. Strict is not self-enforcing at the handler:
with the header absent the middleware falls through to cookie auth, and a
`local_only=False` deployment reclassifies strict paths as mixed. Because these
routes authorize on the `X-Session-Key` the caller supplies, a same-origin page
holding only a dashboard cookie could otherwise act **as** any of the user's
sessions. `internal_auth` is set only after a constant-time secret match, so one
check closes the cookie path, the app-token path, and the non-loopback
reclassification together. The same reasoning is why
`/api/computer-use/frame` re-asserts it.

The config read fails **closed**: `KiroCrewConfig.load()` raising resolves to
disabled even though the field's declared default is enabled, so neither a
malformed unrelated section nor an unreadable setting can produce cross-session
reach.

### Workflow runs: the launching session is the caller

A dynamic workflow's `ctx.open_session` / `ctx.send_to_session` call
`create_session` / `send_to_target` in-process with the run's launching session
key as `caller_session_key` (`dashboard/workflow_session_port.py`), so every
refusal and fence above applies to that session exactly as it does to its own
`session_create` / `session_send`. There is no `workflow:` caller type: a run
with no launching session (an empty key, a `cron:` key, or an unattended
`cron-` / `workflow-` slot) is refused `no_launching_session` before these
verbs run. A run whose captured memory mode is not `persistent` (an Incognito or
Temporary run, or a rerun of one) is refused `restricted_memory_mode` on
`open_session` / `send_to_session`, whoever its caller is. The HTTP scope gate in front of `/api/session-control/*`
(`_private_caller_refusal`) is applied to the launching session by the port
itself, with the same predicate (`member_admitted_to_scoped_surface`): a member
it admits is carried in creator-fenced, any other private-store caller is
refused `member_scope_denied`. `ctx.send_to_session` is narrower than the
launching session's own `session_send`: it always runs creator-fenced
(`caller_fenced=True`), even for an owner launcher, so it reaches only the
sessions the launching session opened or was handed and refuses any other
`not_creator`. `ctx.set_session_mode` resolves its target through `authorize_target`
(operation `set_mode`), requires it to be a session the launching session
created, and refuses a mode above that session's current mode or above the
launching session's own posture, judged again after the write. The rest
is in [workflows](workflows.md) (ports native to Kiro Crew).

### Owner-DM channel callers: the audience predicate

The caller-side channel refusals (`linked_session_caller`, `mirrored_caller`) and
the work ledger's `channel_session` refusal exist for one threat: a channel
session acts on words from a thread other people are in, and what it reads lands
in front of them. `session_read_message` would hand a private dashboard transcript
to a Slack or Discord audience that was never party to it; a work brief would
publish a private dispatch's acceptance bar there. That reasoning assumes an
audience distinct from the operator. A **1:1 DM whose only human is the configured
owner** has none — the "audience" the containment protects is the operator
themself — and refusing it made every Discord and Telegram conversation a session
that could dispatch nothing. Two shapes reach that audience: the channel-born DM
session itself, and a **dashboard-born session whose outbound mirror is that DM**
— a conductor tab the operator linked to their own phone, whose words come from the
dashboard and whose readers are exactly the mirror's. Refusing the second while
admitting the first would cut a dashboard
conductor off from every worker it had dispatched the moment it was mirrored:
`session_send`, `session_read_message`, `session_create` and every `work_ledger_*`
call refused, with the fleet's workers still running and nothing able to seed,
read or accept them.

Three gates decide this, and three different facts are available to them — the
live `linked_session_key`, the key prefix (`is_channel_session_key`), the mirror
store. A key prefix can never be cleared while a link can, so gates keying on
different facts would disagree about one slot. They therefore consult **one
predicate**, `session_control.judge_owner_dm(state, slot)`, whose answer is an
`OwnerDmVerdict`: `refusal` (the first fact that FAILED, `""` when none did, which
is the admission -- `owner_dm_refusal(state, slot)` is this field alone, for the
re-checks that need only the reason), `mirrored` (the fail-closed reading of the
same row, for the `mirrored_caller` refusal) and `admission` (the containment of
that row, the object the gates record). The ledger's entry gate judges the slot
`caller_slot_key` resolves -- the same resolution every session-control verb uses
-- so "the ledger gate and session control agree on the same slot" holds by
construction (`session_owner_dm_refusal(state, session_key)` is the reason-only
form its post-await re-checks use). Every field of the verdict comes from ONE read
of the slot's binding (`_read_mirror_binding`: the mirror row and the Slack
binding, the two accessors the delivery legs read); no gate probes the store a
second time to decide what the first read already saw, and the audience it records
is that read -- the reason a judged row and a recorded row can never differ. There
is no separate boolean face, because the only consumers are the three gates and
each of them needs the reason, not a verdict. Every gate renders that reason into
its refusal — the mirrored refusals too, since the mirrored shape can now fail a
clause — so the three tell a caller the same thing about the same slot and none
of them can name a clause the predicate did not actually evaluate. The refusal
CODES are unchanged (`linked_session_caller`, `mirrored_caller`,
`channel_session`). Both shapes are admitted on the same positive facts — a
verified surface, a live roster naming exactly one owner who is the
conversation's peer, no wider room bound beside it — and differ only in where the
conversation and its peer are read from. The predicate is a conjunction of those
facts, and any it cannot establish answers **false**.

**The channel-born shape** — the slot's `linked_session_key` is a channel key (a
`cron:<job_id>` link is not):

1. The key parses under the canonical grammar (`messaging.link.parse_session_key`)
   as a **direct** conversation with exactly one peer, on a surface in
   `OWNER_DM_CONDUCTOR_SURFACES`. A `group`/`forum` key names a wider audience; a
   `unified` bucket names no peer; the legacy two-segment Slack shape does not
   parse; a surface outside the set fails closed by construction.
2. The channel's **live** transport names exactly one owner and it is that peer:
   `messaging.transport.owner_direct_target(transport, transport.configured_targets())`,
   which takes a channel's explicit owner setting (Discord's `discord.owner_id`)
   when it has one and otherwise infers with `sole_direct_target`, the
   same one-identity rule `/sessions` and the proactive owner DM apply, shared with
   `_owner_dm_target` so the two surfaces name the same human. An allow-list is a
   list of people permitted to talk to the agent, not a claim that any of them is
   the operator, so two entries name nobody. Read off the transport (the roster in
   force now, reloaded live, an in-memory read that stays callable from
   `close_target`'s no-suspension re-check) rather than the config record. An
   absent transport means the channel is not running and refuses. This clause is
   one helper (`_sole_owner`) both shapes call, so they cannot drift on who the
   owner is.
3. The outbound mirror, if any, **is** the conversation the session lives in. The
   dispatcher binds the DM as its own mirror on every turn, and that is the same
   audience — but the dashboard can retarget a mirror at any thread or channel,
   and a retargeted DM republishes what it reads to people who are not the owner.
   So the mirror must equal the **origin** conversation the dispatcher recorded
   (`SessionManager.get_origin_link`, written on every inbound turn beside the
   mirror bind — Discord always did; Telegram now records it too). It is compared
   as a whole `ChannelLink` because Discord's DM channel id is not the peer id,
   so no derivation from the key could stand in for the recorded truth. An
   unknown origin, an unreadable store, or a mirror aimed anywhere else refuses.
   A **paused** mirror (the dashboard's Disconnect row) keeps its binding and
   reads exactly like a live one — the audience did not change. An **unlinked**
   DM reads `None` and is admitted: the dispatcher's first turn stamps the
   conversation's namespaced bucket into the legacy `slack_channel_id` field with
   no thread, `clear_mirror_link` pops only the `mirror` row, so `!unlink` /
   `/unlink` (which also persists the opt-out that keeps the next turn from
   rebinding) and the dashboard's mirror-unlink both leave that threadless row —
   and `SessionMap.get_mirror_link` filters it **at the source**: a Slack row that
   names no thread is bookkeeping nobody can deliver through (an empty `thread_ts`
   never enters Slack's thread index) and is never synthesized into a mirror. One
   filter in the store rather than a copy of the rule in each reader, because the
   readers cannot all be enumerated — this clause and `bind_origin_mirror` each
   carried one, and the `!sessions` resume, the link projection and the
   containment probe read the same method without one. A Slack mirror
   that names a thread is a real second audience and refuses — and it is read
   **through `get_slack_link`, not only through the mirror**: `get_mirror_link`
   returns the explicit `mirror` row whenever one exists and never looks at the
   Slack fields beside it, while the dashboard's slack-link writes its thread onto
   the slot's *effective* key (`DashboardState.link_slack`), which for a
   channel-born slot is this very session, and the turn path posts every
   dashboard-driven reply into that thread straight off `get_slack_link`. So a DM
   whose mirror row still equals its origin can carry a Slack thread the mirror
   read cannot see; a non-empty `thread_ts` refuses on its own clause ("the
   session also mirrors to a Slack thread"), and the threadless bucket stays no
   mirror.

   **The origin does not survive a gateway restart, and the exemption goes with
   it.** `set_origin_link` holds the record in memory by design (`session_parts/links.py`),
   while the slot and its mirror are persisted and the slot is re-surfaced at boot.
   So between a restart and the owner's next channel message this clause is the one
   that fails while the other three hold: a monitor-loop cycle or a turn taken in
   the surfaced tab is refused, and the conductor loop resumes on the next inbound
   DM message, which records the origin again. This is a deliberate fail-closed
   cost, not an edge case — a mirror with no recorded origin cannot be told apart
   from one the dashboard retargeted, and admitting it on the strength of a
   persisted binding alone is exactly the retarget the clause exists to catch. It
   is also the one refusal a correctly configured owner DM can still meet, so all
   three gates name it (`ORIGIN_NOT_ON_RECORD`) and say what clears it, rather than
   reporting a channel link the caller cannot do anything about. Making the
   exemption survive a restart means giving the origin (or an equivalent durable
   record of the conversation a session was born in) persistence in `session_parts/links.py` —
   out of scope here, since that store serves the auto-compact notice, whose own
   reason for being in memory is that a restart takes the live session with it.

**The dashboard-born shape** — the slot has no channel link, and the mirror row
`SessionMap.get_mirror_link` holds for its effective key is the subject:

1. The slot is an **attended chat tab** — a person's own, or one an agent created
   — and not an unattended slot (`UNATTENDED_SLOT_PREFIXES`). A cron tab's `cron:`
   link is not a channel link, so it reaches this shape with a plain key, and a
   cron slot is otherwise an admitted (fenced) session-control source; but the
   audience argument rests on the owner typing the words the mirror republishes,
   which no scheduled run's tab satisfies, so such a tab mirrored to the owner's
   DM keeps today's mirror refusal (a workflow result tab is refused as a source
   before the predicate runs).
2. The slot **has** an outbound mirror. An unmirrored dashboard tab is not the
   owner's DM — it is nobody's channel conversation — and no gate consults the
   predicate for it, since the gates ask only about a linked or mirrored caller
   (`_has_channel_mirror` answering false admits it as the ordinary caller it is).
3. The mirror is on a surface in `OWNER_DM_CONDUCTOR_SURFACES` and **names no
   thread**. The Slack link the store synthesizes for a threaded Slack row fails
   the first test; a Telegram forum topic fails the second. A Discord thread
   carries its snowflake as the channel id with no thread id, so it falls to the
   peer clause instead — a guild room is never on record as anyone's DM.
4. The channel's **live** transport names exactly one owner (clause 2 of the
   channel-born shape, the same `_sole_owner` call) **and places the mirror's
   conversation as a DM with exactly that person**:
   `transport.direct_peer_of(mirror.channel_id)`, the contract hook described in
   [messaging](messaging.md). Nothing is derived from the conversation id itself,
   because whether it equals the peer is a per-platform fact only the transport
   knows: a Discord DM link persists the channel id `create_dm_channel` returned,
   unrelated to the user snowflake, while a Telegram private `chat_id` IS the user
   id — attested only when the allow-listed id is a positive integer, since a
   group or supergroup `chat_id` is negative and the allow-list is operator-edited
   text. The record the transport answers from is the one it writes when it opens
   the DM — the dashboard's connect row resolves a `user:<id>` target through
   `resolve_configured_target`, which is that call — or when an authorized message
   arrives from it, and on Discord that record lives in the process
   (`cached_dm_recipient`, the pairing the mid-send re-check also decides on). The
   hook answers a peer or nothing, so one refusal covers the two things "nothing"
   means and does not pretend to tell them apart: a conversation the transport
   would not place as a DM at all (a guild room or thread, a Telegram group or
   forum, a chat outside the roster the transport opens DMs for), and a Discord
   DM whose pairing a gateway restart dropped, until the DM is re-opened or its
   peer writes into it. That is `MIRROR_PEER_NOT_ON_RECORD`, the counterpart of
   `ORIGIN_NOT_ON_RECORD`: it names both causes and states the remedy for the DM
   it may be and for nothing else. When Discord names an owner (`discord.owner_id`,
   else exactly one allow-listed user), the gateway
   re-opens that user's DM once Discord is READY (`discord.gateway._reopen_owner_dm`,
   the `create_dm_channel` call the connect row makes), so a restart drops the
   owner's pairing only until then and a conductor whose tab or Bot thread mirrors
   to that DM keeps reaching its workers. Every other outcome is the roster clause's own
   refusal: a DM the transport DOES place, with a peer the roster does not name as
   its sole owner — a stranger's DM, or the owner's DM on a roster that names two
   people — refuses with the same words the channel-born shape uses.
4. No Slack thread is bound beside the mirror row, read through `get_slack_link`
   on the slot's own effective key, for the reason clause 3 of the channel-born
   shape gives: `get_mirror_link` answers the `mirror` row alone when one exists.

**A Slack thread the gateway opened in the owner's DM.** Slack has no
`configured_targets` / `direct_peer_of` surface, so Slack stays out of
`OWNER_DM_CONDUCTOR_SURFACES`. A dashboard-born tab whose mirror is its Slack
thread is judged instead by `slack_owner_dm_clause.slack_owner_dm_refusal`, on the
link row as it is at that call: the store's mirror row must be that thread (any
other row beside it is a second audience), the tab's session key must be its
transcript key (an unbound channel-origin slot is never exempt), a configured owner
must be readable, and the row must carry the gateway's mark (`owner_dm_mark`, an
HMAC under a purpose key derived from `token_signing.key`, over the session key,
the channel, the thread and the owner). An owner that cannot be read refuses that
call only; nothing on the row changes. The mark is minted in ONE place, the branch
of `chat_slack.link_slot_to_slack` that posts a NEW anchor to `open_dm(owner_id)`
(the `slack.auto_link_sessions` first-message hook and the default Connect to
Slack), and it is stored in the same `set_slack_link` write as the link
(`owner_dm_mark=`), so the link is never seen unmarked. Every other Slack write
drops it, the rival eviction included:

| Way a link is made, changed, restored or removed | Where | Mark |
|---|---|---|
| New anchor posted to the owner's DM (auto-link, Connect with no channel or `dm`) | `dashboard/chat_slack.py` `link_slot_to_slack` | set |
| Connect to a named channel | same, `channel` given | none |
| Link to an existing thread (the challenge redirect) | same, `existing_thread` given | none |
| Already linked | same, early return | unchanged, no write |
| `!link-to-dashboard` thread import | `slack/interactions_options.py` `ds.link_slack` | none |
| `!sessions` resume | `slack/interactions.py` `set_slack_link` / `link_slack` | none |
| `!bot` join | `slack/bot_chat.py` `link_slack` | none |
| Channel Bot / Channel Conductor claim and rollback | `slack/channel_handler.py` `_link_slack_persisted` | none |
| Code-channel binding | `slack/code_channels/binding.py` `_link_slack_persisted` | none |
| Slack inbound thread registry, turn entry | `slack/handler_runtime/inbound.py`, `turn.py`, `slack/transport_dispatch.py`, `dashboard/chat_turn/turn_entry.py` `set_slack_link` | same thread: kept; another: dropped |
| Thread handed to another session | `dashboard/state_parts/slot_directory.py` `_link_slack_persisted` | old row: dropped; new row: none |
| An app links its own thread to its own chat (`ctx.slack.link_thread`) | `dashboard/state_parts/slot_directory.py` `alink_slack`, `session_map_links.stage_slack_link` / `commit_slack_link` | none; it only links a row that holds no link |
| Unlink, compare-and-clear unlink | `dashboard/chat_slack.py`, `slack/channel_handler.py`, `slack/code_channels/binding.py`, `session_map_links.clear_slack_link(_if)` | dropped |
| Restore after restart, slot hydration | `dashboard/state_parts/slot_directory.py` (reads only) | kept only if the row carries it |
| Legacy key migration at load | `session_map_store.py` | none |

The gates read the row on every call (`target_authorization.py` `create_session`'s
and the caller gate's `judge_owner_dm`), so a turn that started exempt and is
relinked anywhere else is refused at its next create. The row is writable by
in-sandbox code, so a planted, moved or edited mark does not verify; the residual
is the one `mirror_admission` states: a mark copied while the link stood can be
written back by code that can write the map file. An owner change invalidates every
mark. After an upgrade, a tab linked before this change carries no mark and is not
exempt: start a new chat, or reconnect it in the owner's DM. The Slack code-channel
exemption (`code_channel_exemption.judge_code_channel`) is a separate rule that the
creator gate consults after this predicate; the mark does not change it.

**Known limits, shared with every dashboard chat.** The predicate decides which
conversation's words may DRIVE a create, judged on the current link. It does not
track text the chat already took in: text a chat read through a tool (a Slack read,
a fetched page), a worker's report that quotes such text, memory or lessons
extracted from channel conversations, and text a chat received while it was linked
somewhere else stay in its context after it is relinked to the owner's DM, exactly
as they stay in any chat that is unlinked today, which is a plain dashboard tab.

There is no origin clause for this shape because there is no origin: the slot was
born in the dashboard, and the dashboard is where its words come from. The retarget
the channel-born origin clause catches is caught here by the peer clause — a mirror
moved to a room or to a stranger's DM stops naming the sole owner — and a retarget
while a session-control call is in flight is judged at the **next** call, since
every gate consults the current row and never an earlier admission, and the ledger
re-checks after each read it awaits across (the same post-read re-check the
channel-born shape gets). The one window a next-call judgement cannot close is the
reply itself: a transcript read under the owner-DM mirror becomes part of the
reader's reply, which its turn publishes to the mirror later, resolved live — so a
retarget landing between the read and that publication would put the transcript in
front of the new room. The caller-side admission gates therefore record the
caller's containment (`record_audience_admission`) -- the containment of the row
the predicate judged, carried on its verdict, never a second read -- and the
publisher withholds the cross-surface legs when it has changed (the audience-fence
record above: `publication_withheld` on the one row the channel-neutral leg
delivers to, `cross_surface_withheld` for the Slack legs). The drain-time
re-validation of queued prompts (`containment_snapshot`) is untouched: it judges
the TARGET's containment, and a dashboard conductor's own mirror was never one of
its constraints. A paused mirror to the owner's DM is admitted exactly as a live
one is, for the reason the paused origin mirror is: the predicate reads the
binding and never `mirror_paused`, and the audience did not change.

**What is relaxed.** An admitted owner DM — either shape — may `session_create`,
and may `send`, `read`, `stop` and `close` the sessions its reach covers, and may
hold a work ledger — the whole conductor loop. Holding a ledger needs one more
thing than the gate: the ledger is a projection of the crew log and appends every
write to the acting session's log, refusing (`crew_log_unrecorded`) when there is
nowhere to append, so the Discord and Telegram dispatchers open their own sessions'
crew logs ahead of each turn exactly as the dashboard runner does
(`messaging.dispatch.open_turn_crew_log`, see [messaging](messaging.md)); a
dashboard-born conductor's log is opened by the dashboard runner as it always was.
**What is kept.** The channel-born DM is creator-fenced:
`_caller_is_ownership_fenced` treats every non-cron channel link as fenced (the
only linked caller that gets past the refusals is an owner DM), so it inherits a
crew member's reach, not the owner's own tab's. A wrong audience inference
therefore costs the sessions the DM created and never the person's other
conversations — `session_read_message` on an arbitrary private tab, the disclosure
the containment was written for, is still refused (`not_creator`, worded "an
owner-DM channel session can only control sessions it created itself"). The
dashboard-born shape changes the fence in **neither** direction: the exemption
waives the two channel refusals and nothing else, so a person's own `chat-*` tab
keeps the reach it had before the link (its authority is the owner's dashboard
session — the words that drive it are typed into the dashboard by the authenticated
owner, and the mirror the predicate admitted changes who reads them, the owner
alone, not who authored them; fencing it on the mirror would take the owner's own
reach away for the price of linking a tab to their phone, including the
`memory_delegation_denied` refusal a fenced caller meets when it dispatches a crew
member's worker), while a tab an agent created stays fenced by its `_created_by`
mark whether or not it mirrors. Group and thread sessions on every channel stay
refused by all three gates; every channel outside the set stays refused; every
other mirror — a guild channel or thread, a Slack thread the gateway did not open in the owner's DM, a group, a DM with anyone
but the sole owner, a DM the transport cannot place — stays refused with today's
codes; `channel.CHANNEL_AGENT_BLOCKED_TOOLS` (the multi-agent Channel feature's
permission-request block) is untouched; the target-side refusals are untouched, so
a channel session, and a mirrored session, is still never a `session_send` target.
The reach is not new to the trust model: the same DM already resumes any dashboard
session into itself through `!sessions` / `/sessions` under the same single-owner
rule, and the same dashboard tab already had it before the link.

**Which channels got which path.** Discord and Telegram: the predicate, because
the three facts membership asserts were verified against their transports — the
DM key is `{surface}:{agent}:direct:{peer}`, `configured_targets()` advertises that
peer as `user:{peer}` from configured state alone (Weixin and WeCom fold learned
identities in, which is why `constants.CHANNEL_OWNER_DM_NAMESPACES` excludes them
and this set is a subset of it), and the transport attests a DM conversation's peer
from its own state (`direct_peer_of`: Discord from the pairing its client records,
Telegram from the identity a positive-integer private `chat_id` carries). Slack has one
dashboard-born exception, a tab whose one link is a thread the gateway opened in the owner's
DM ("A Slack thread the gateway opened in the owner's DM" above). Slack, Webex, Teams,
WhatsApp, iMessage, Feishu, WeCom, Weixin and `unified`-scope DMs: no relaxation —
they read as contained exactly as before, in both shapes, and a mirror onto any of
them fails the surface clause before a transport is consulted. A channel graduates
by verifying the three facts for it, overriding `direct_peer_of` (the base class
answers `""`, which admits nothing), and adding its name to
`OWNER_DM_CONDUCTOR_SURFACES`; nothing else changes. No "detach from channel"
dashboard action was built: the dashboard's Disconnect row pauses outbound
delivery and retains the binding by design (see [session](session.md)), and with
the predicate in place an owner needs neither it nor an unlink to conduct — from
the DM or from the tab mirrored to it.

Related fold: the ledger's bind ownership check compares the bind holder (`_created_by`, the
creator's **slot** key as `session_create` stamps it, unless a handoff moved it) against the conductor
**session** key's resolved slot (`caller_slot_key`), because a channel-born
conductor is keyed `discord:…:genN` while its slot is that key folded to the
filename charset — a string comparison refused every worker such a conductor
created as `worker_not_owned`. A dashboard conductor compares as before.

Pinned by `test/test_session_control_owner_dm.py`, against a real `SessionMap`
whose rows carry the dispatcher's first-turn `set_channel` bucket: a Discord
thread and a Telegram forum topic refused by all three gates; an owner DM on
Discord and on Telegram conducting end to end; the fence; the paused mirror; every
fail-closed edge (two identities, a stranger's DM, an absent or unavailable
transport, a retargeted mirror, an unknown origin, an unreadable store,
unparseable and non-direct keys); gate agreement over one slot; the post-read
re-check; the bind fold; that an owner DM which `!unlink`s its own mirror is still
admitted by all three gates while a threaded Slack mirror refuses; and that
mirror-unlink clears only the mirror. For the dashboard-born shape: a `chat-*`
tab mirrored to the owner's DM conducting end to end on Discord and on Telegram;
the same tab mirrored to a guild thread, a stranger's DM, a two-identity roster, a
forum topic, an unverified surface and a Slack thread refused with today's codes;
a Slack thread bound beside the owner-DM mirror; a retarget judged at the next
call and an unlink restoring the ordinary tab; the pairing not on record; a cron
tab and a workflow tab mirrored to the owner's DM refused as unattended; every
fail-closed edge of the shape (no transport, an unreadable roster, an unavailable
owner, a peer lookup that raises, an unreadable store); that the admitted tab keeps
its reach while an agent-created child mirrored to the same DM stays fenced; gate
agreement over a mirrored slot; that every surface in the set overrides
`direct_peer_of`; and the two real transports' answers. The Slack mark is pinned by
`test/test_session_control_slack_owner_dm_mark.py`: one test per row of the table above, a
relink mid-turn, a restored row without the mark, and an owner lookup that misses. The
audience record: a
read under the owner-DM mirror is withheld from a retargeted or widened mirror at
publication and published to an unchanged one; the same record for a plain tab
that gains a mirror; every admission gate writing it, not only the transcript
read; polling recording one entry per audience, not one per call; and that a
retarget landing between the gate's validation and its record -- walked across
every read the gate could make, on the session-control gate and on the ledger's
-- is never the recorded audience: the record is the judged row, a reply under the
retarget is withheld, and the admission read the row exactly once; and that a
channel-born owner DM conducting from its own channel turn records no audience
(so a later dashboard reply on that slot is not withheld after a mirror change)
while the same slot driven from the dashboard records and still fences, the
marker being the runner's own; and that a turn whose only call is `create_session`
records its audience at the creator gate; and that a Telegram allow-list entry that
is not a positive integer (a group id, zero, text) is never attested as a DM peer,
so a tab mirrored to such a conversation stays refused with the real transport. The crew-log
opener is pinned in `test/test_discord_mirroring.py` and `test/test_telegram_link_mirror.py`: a DM turn
followed by a `work_ledger_record` write against the real writer lands, and the
resumed-session path opens nothing.

### Code-channel conductor callers: the second exemption

A Slack code channel runs in ONE dashboard slot the code-channel runtime created and
recorded in `slack-code-channels.json`. Its turns are mirrored into the channel, so every
caller-side channel refusal above (`mirrored_caller`) and the work-ledger gate
(`channel_session`) refuse it, and a conductor bound there (**Always use conductor mode**,
or a pick) -- which writes nothing
itself -- could do nothing there. `session_control_parts/code_channel_exemption.py`
(`judge_code_channel`) is the second exemption beside owner-DM, consulted by the same three
gates (`_refuse_ineligible_creator`, `refuse_caller_surface`, `handlers/work_ledger.caller_admission_with_route`
and its post-read re-check) only after owner-DM refused, and only for a slot whose identity
is a code channel's. Every other caller meets exactly the refusals above.

**Clauses** (positive facts, first failure is the refusal, one SEL row
`code_channel_dispatch_exemption` per judgement naming `channel=<id>`):

- *identity* -- `caller_access.code_channel_binding_of`: the store's in-memory binding names
  the slot key, `get_linked_slot(anchor)` IS the slot, and the slot's `_slack_channel` names
  the binding's channel (an unloaded store is "not a code channel");
- *switch* -- `slack.code_channels` on and capable, and `slack.code_channel_dispatch is True`
  (opt-in, default `false`; a missing, non-boolean or dropped value reads `false`), and no config
  file or `slack` section this process failed to read whole (`degraded_sections` on the snapshot
  or the sticky `observed_degraded_sections`, which the live watcher's torn-file probe and an
  overlay path that is not a readable file both record);
- *channel state* -- not archived or Stop-fenced, workspace admitted, admitted by the
  per-channel policy ceiling (`channel_policy.channel_refusal`, audited), and confirmed neither
  archived nor shared with another organisation (Slack Connect or a pending invitation; a share
  only between workspaces of the same Enterprise org does not count) from a `conversations.info` reading at most five
  minutes old (Slack's own `is_archived`, since an archive made while the gateway was offline
  sent no event to stamp)
  (`slack/code_channels/audience.py`; missing, stale or failed readings refuse and start one
  background re-read);
- *audience* -- ONE `_read_mirror_binding` names only the channel's own room; that read is the
  recorded admission the publisher judges against;
- *verb* -- `status`, `send`, `close`, `stop`, `end_wait`, `create` (not `fork`) and the ledger;
  `send` starts a turn on the conductor's OWN worker, which is the point of dispatch; never
  `read`, `summary`, `broadcast`, `fork`, or `retry` / `continue` / `reload` / `set_model`;
- *turn author* -- on a channel-origin or channel-narrowed turn, every Slack author routed into
  the slot (`note_channel_sender`, from `maybe_route_linked_thread`) is the owner by identity
  (the handler's `is_owner`, not the allow-list), or the shared user who opened that channel
  and is listed and Slack-confirmed now (`shared_refusal.opener_admitted`, read without the
  confirmation cache's expiry, so a long turn keeps it). The clause governs who DRIVES the session; third-party text it reads
  as content (the origin thread the first turn carries as fenced untrusted data, files, issues)
  is bounded by reach, not by authorship.

**Reach.** Admission binds the call to the creator fence (`_code_channel_admitted(deny)`, and
`_caller_is_ownership_fenced` is true for the slot by identity); `_delegation_lineage_fenced`
roots at it, so no private-member workers. `create_session` files a worker in the conductor's
own folder, beside its session, so the sidebar's lineage lane nests it under the conductor;
any other folder, a new one inside it, or a folder-walk preflight is refused
(`code_channel_folder`). The conductor is told this, and to answer status questions from
`session_status`, in `CONDUCTOR_GUIDANCE` (seeded by `routing._seed_framing`, repeated on its
`session_create` replies). The same text governs a `reason=stall` ledger wake: before nudging,
the conductor checks the worker's `session_status`, its item (`work_ledger_read`) and its PR
and CI on the forge (`gh pr list --head <branch>`, or `--state all --search` by issue or title
when no branch is known, then `gh pr checks`), then states what it found; `last_status=(none
yet)` or an empty `pr`/`branch` only means no report arrived, and a quiet worker may have
finished and failed to report. The wake also carries `worker=closed`,
`worker=not_started` (the worker's turn ended in an error before the agent got its prompt; this
wake skips the quiet window, `work_ledger_undelivered.not_started_at`) or `worker=idle`, with
`closed_by=person` or `stopped_by=person` when a person ended its work (`worker_ended`: that
wake skips the quiet window, and the conductor asks before it sends the work again; it reads
`idle`, not `not_started`, when both hold. A Stop on a worker whose turn Pause all had stopped
counts as well. `worker_ended.save` stores the note before the
Stop or the close answers, so it outlives a gateway restart. When the disk refuses the write, a
notice says so (`GATEWAY_NOTICE_WORKER_STOP_UNSAVED`: in the stopped worker's chat, or in its
conductor's for a close), and the next Stop or turn start writes all notes again. It ends with the worker's next turn,
a Continue included; that turn does not wait for the delete, so a crash or a full disk at that
moment can cost one extra question after a restart, never a second run), and for
an idle worker whose harness launched background work (a backgrounded command)
`background_launched=<N>m_ago` (`ledger_wake.stall_brief`), so a worker parked on its own
command reads apart from one that died; that is the newest launch's age, not proof it still
runs, and it never changes whether the wake fires. It never claims a worker "stopped
without telling me why", nor "PR: none yet" unless `gh` found none. The checks use only verbs
the exemption admits; `read`/`summary` stay refused.
A worker is one level deep: `code_channel_root` reads the worker record `create_session`
writes into the code-channel store at birth -- for the resolved slot AND every live slot that
answers to the same caller key (`_slots_sharing_identity`), since `caller_slot_key` takes the
first match -- then the worker's `_created_by` against every
session key a channel ever ran in (current and retired, never evicted), from the loaded
snapshot only (the async entry points load it off the loop first; an unloaded, unreadable or
malformed store refuses an agent-created caller). A single binding row that does not read back
whole fences only its own channel (`CodeChannelStore.is_quarantined`): the channel is not
routed or bound again, every write carries the row back unchanged, and a `session_key` the row
still names stays among the channel session keys; worker records are unaffected.
Refusals: `code_channel_worker_caller` on
create, `depth_exceeded` on a ledger goal/create; the channel's own ledger opens at
`MAX_DEPTH - 1`. The same record keeps a worker creator-fenced
(`_caller_is_ownership_fenced`) when its transcript `created_by` has been edited away.

**On with a first enable.** `slack.code_channel_dispatch` reads off when unset. A Slack settings
save that newly turns Code channels on also stages it on
(`slack_code_settings.dispatch_follows_enable`): only when Code channels are not saved on and
`config.json` stores no dispatch value, and only when `config.local.json` does not set the key and
can be read. A stored value is kept, so an explicit off survives and an existing or upgraded install
changes nothing; an off chosen in the enabling save is stored as an explicit off. The GET reports
`code_channel_dispatch_on_enable` so the card turns the sub-toggle on with the switch before the save.
The GET's settings view reads `config.local.json` once and answers every overlay field from that read
(`code_channel_dispatch_on_enable`, `code_channel_dispatch_overlay`,
`code_channel_dispatch_overlay_state`, `conductor_mode_overlay_state`), since the Channels list polls it;
the config load reads the file only on a cache miss (the first load, or after either file changes).
The save, the bind, the hand-off and a new conductor thread each read the file at the moment they decide.
The owner can still turn it off under Code channels on the Slack Code card (hot-applied). With an
unset value reading off, any lost value reads off; the degradation clause covers the remaining case, an unreadable file that
held an opt-out shadowing an opt-in in the other file (either file as a directory or a dangling
symlink counts as unreadable, not absent, and is fingerprinted apart from a missing file). When
`config.local.json` sets the key, or cannot be read, the card disables the toggle and says so,
and the save answers 409 rather than writing a base value the overlay may override.

**Switched off, in the channel.** The refusal (`DISPATCH_OFF_REFUSAL`) names the control a
person uses -- Settings → Channels → Slack → Code channels → "Let code channels start helper agents"
-- and the key only in parentheses, since the agent relays it as is. The judgement also asks
`slack/code_channels/handoff.notice_soon` for ONE fixed-text notice in the channel with a
**Turn on helper agents for all code channels** button, deduplicated per channel until the switch is
next judged on (`forget`); memory only, no disk access. The button (`handle_handoff_click`,
action `kc_code_channel_enable_handoff`) is the owner's alone (`is_owner`; anyone else gets an
ephemeral refusal), bound to its channel, gated like the wrap-up's Archive button (workspace,
channel and origin admission, channels governance), and confirmed once by Slack's own dialog.
It writes the switch through `messaging_api/slack_settings.save_code_channel_dispatch`, the
card's save path (config lock, `validate_code_settings` with its overlay 409s,
`_LockedSectionWrite` under `live.hold()`, SEL `slack.config.update` with `source=slack`, hot
apply), then edits the notice to "Helper agents are on. Send your request again." It never re-runs the
refused call; the conductor's next turn dispatches.

**Conductor threads** (the thread-conductor RFC, [#41214](https://github.com/kirodotdev/KiroCrew/pull/41214),
part A; nothing starts one yet). A Conductor thread is one thread of an ordinary channel or DM
bound to a dashboard slot, kept in the store's `thread_bindings` table (keyed `<channel>:<anchor>`,
`Binding.thread` true, with `team_id`, `room` and `ended_at`); a channel can hold many, and
`bindings` stays code channels only. *Identity* reads both tables with the same cross-check, and the
store's `session_keys` (so `code_channel_root`), the anchor guard (`anchor_owner_by_ts`) and the
shared-user refusals (`shared_user_refused_in(channel, thread_ts)`, `shared_user_refused_for_slot`)
cover threads too. Its *switch* is `binding.thread_conductor_on`: `slack.thread_conductor is True`
AND `THREAD_CONDUCTOR_RUNTIME_BUILT`, which part D (#41322, which also declares both config keys,
default off) set true once Slack showed the thread's approval cards, Stop and resume, so the key
alone turns the feature on (and the constant stays a kill switch); it needs no
code-channel scope, and the degradation and torn-file readings apply as above. Its *channel state*
adds: an ended thread refuses, and the room must be admitted -- the owner's DM (`room=im`, a `D` id,
which skips the share and archive readings), a private channel whose fresh `conversations.info`
reading still says `is_private` (`audience.channel_private`; unknown refuses and re-reads), or a
public one only while `slack.thread_conductor_public_channels` is on. The thread's start opens its
first turn itself, so `note_thread_conductor_start` records the owner (by `is_owner`) as its author;
anyone else records nothing and the turn refuses. Ended threads move into `revoked` after
`THREAD_ENDED_TTL_SECS` (`prune_ended_threads`), keeping their anchor fenced and their session key
retired. Workers file beside the thread's slot (`code_channel_folder`) and inherit its posture.

**What reaches the channel.** Ledger reads and record replies for an exempt caller are the
published-fields projection only: the goal's first line (`published_goal`, at most 200
characters) and per item `published_item_fields` -- title, derived state, the worker's report
summary's first line (at most 140), `branch`, PR, CI verdict, item and worker handles -- with
mention markup removed and outbound redaction applied last. Never acceptance, decisions,
events, other artifacts or transcripts. A reader outside the channel's turn (the work board)
uses the same projection; its "is this the channel's conductor, and is that its worker"
predicate ships with that reader, not here. Because that read carries no `status` and no bars,
`accept_eval` with no document asks the gateway instead (`GET /api/work-ledger/accept-eval`,
code-channel callers only): the stored bars are evaluated there by the tool's own evaluator
and the answer carries each item's `id`, `verdict` and skip `why` alone, never the bar or the
check's output.
With the runtime fabric on, `settle` is refused there: the caller records each answer with
`work_ledger_record`.

**Its workers' state, and a link to each.** `session_status` (admitted, creator-fenced) lists
only the workers this conductor created, each with its state -- `working` / `queued` / `idle` /
`pending_approval` (+ the redacted tool name) / `closed` / `lost` -- and, for a code channel's
conductor only (other callers' rows are unchanged), `last_activity_at` /
`since_activity_s`: the newest transcript row's timestamp, never its text, read from the
restore tail for a row whose window is not loaded. For that conductor each live row, and the `session_create` reply, also carries `dashboard_link`
(`worker_dashboard_link`): built server-side from the gateway's own origin (dashboard URL, or
the tunnel when `slack.use_tunnel_url` opts in), a path link with no sign-in token, passed
through the outbound credential/exfiltration filter and dropped whole if anything
credential-shaped remains. Transcript verbs (`read`, `summary`) stay refused; their refusal
names `session_status` and, for its own worker only, that link (`transcript_read_hint`).

**Restart resume** (`slack/code_channels/resume.py`). After the memory barrier, once Slack is
connected, each bound, live, not archived and not wrapped-up code channel's interrupted work
(archived asked of Slack itself once the channel has interrupted work -- a confirmed archive is
stamped as the missed event would have, an unreadable answer holds the work for Resume, and a
press asks again) is continued through `continue_slot_turn(require_interrupted=True)` -- the channel's session
and its own workers (store worker records plus the crew-log tree), nothing else. The
interrupted turn (named only from the code-channel store: the opener the dispatcher's admission recorded for that session (`slack/code_channels/dispatch_record.py`, a turn observer registered on `chat_turn/turn_marker.py`), checked against the recovery row the last resume recorded; never from a transcript row or the metadata line) is recorded in the code-channel store's `resume` table
before the continue; a recorded turn is never auto-resumed again. The stale status is settled
(`status.settle_after_stop`) before the conductor's turn is continued, and one top-level
notice follows; anything held back gets an owner-only Resume
button (`kc_code_channel_resume_<hash>`) honoured only on the recorded notice ts and claimed by
compare-and-set; it resumes what is interrupted in the channel now (identity and admission
re-checked under the lock) and is given back when nothing could be resumed.
The pass, both notice buttons (Resume and Stop) and the hand-off notice and its
button all apply the per-channel policy ceiling (`allowed_channel_ids`) as Archive
does: in a channel it refuses, nothing is resumed, stopped, posted or saved, and the
policy seam audits the refusal.
`resume.subscribe` hands each channel's report to the work board.

**Agents cannot wear the gateway's buttons.** Agent-supplied Block Kit on both the send and
the edit path is refused (`blocks_reserved_action`) when an `action_id` or `block_id` starts
with `kc_code_channel_`, so an agent cannot post, or edit onto a gateway message, a copy of
the Archive or Turn-on-hand-off button. The hand-off button also counts only on the notice
this process registered, once.

## The wait → read poll loop

`session_read_message` is the observation half, and polling is the supported
shape:

1. `session_read_message(target)` — record `next_since`.
2. `wait(seconds=…)`.
3. `session_read_message(target, since=<previous next_since>)` — returns only what
   arrived since, so a loop does not re-read the same messages.

`total` is an **absolute position** in the session, not the length of the live
window. A slot retains only its most recent messages in memory and credits each
trimmed row to a frozen-prefix counter, so a length-derived cursor would freeze
at the retention cap — and a poller on a long session would silently stop seeing
replies, on exactly the sessions that need it most. Positions are based on the
**durable-only** frozen-prefix counter (`_disk_older_durable_count`), which
counts only trimmed rows a durable read returns — never the all-rows
`_disk_older_count`, which also counts transient rows and would shift every
position as soon as one was trimmed. The rows a size rotation archived count too, in
an open slot and in one rebuilt after a restart, so a cursor saved before either names
the same row. A trimmed session therefore keeps an exact
cursor: `next_since` is returned as usual. The one trim-related refusal left is
a `since` **below** the trimmed prefix (409 `cursor_unavailable`): those rows
exist only on disk now, and starting the read at the window instead would
silently skip everything in between. The caller falls back to a tail read.

A `session_read_message` reply, local or `crew` (`run_crew_read` renders the crew one
through the same helper), is never torn by the tool-reply cut, which keeps the
first `MAX_RESPONSE_LEN` characters of the sanitized reply and so would drop the newest
rows and the `Pass since=` line. `mcp_session_read_fit.fit_read_reply` measures the
rendered reply after the same `sanitize_string` pass; when it passes the cut, rows are
left out until it is under `page_limit` (90,000 characters). For a session on KAS the cut
is that engine's (`mcp_reply_limit`), so a long chat comes in pages that each reach the
model whole, and one row over it goes to the tool layer, which saves it. A
tail read leaves out its oldest rows and keeps its cursor; a `since` read leaves out its
newest and its cursor resumes at the first one left out, so `total` past it tells the
caller to read again at once. At least one row stays; a crew row carries no length cap
(the local read caps each at `MAX_READ_CONTENT_CHARS`), so one that passes the cut alone
is cut short to fit and ends `…[truncated]`. A crew tail read of a running session keeps
its "no cursor" line. A reply the cut keeps whole is unchanged, and the HTTP read itself
always returns every row in its window.

`running` is what makes the loop terminable: `running: false` with an empty
window means the target finished and went idle, which is different from "nothing
new yet". `queue_depth` reports how much the target still owes.

A turn parked on a tool approval keeps `running` true for the whole approval
window, so `running` alone cannot tell "working" from "waiting on a person".
While the target has an open approval, the read adds `pending_approval: true`
and, when a title is known, `pending_approval_tool` (redacted, at most
`MAX_PENDING_APPROVAL_TOOL_CHARS`). The values are the slot projection's own
`pending_approval` and `pending_approval_info["tool"]` (`slot.to_dict()`), the
fields the dashboard card reads, so the two cannot disagree; that covers both
the slot's `_approval_futures` (a native tool prompt) and
`state.pending_coordinator_approvals(slot.key)` (a sub-agent spawn gate or a
tool inside a running sub-agent). `to_dict()` walks the transcript, so it runs
only once one of those registries has an open entry. The fields are absent when
nothing is waiting. `session_status` rows
carry the same two fields from the same helper, `_pending_approval_fields`; the
row's `status` stays `working`.

The cursor deliberately stops **before the streaming tail**. `chat_runner`
appends a `chunk` row per token burst and `_flush_segment` then deletes them,
putting one durable assistant message at the end — so chunk rows are a suffix,
except that a notice posted while the reply streams (a workflow run's end, say)
stands between them and stays in its place. Counting them would inflate `total`, the
flush would shrink the list back under it, and the next `since=next_since` read would
skip the finished reply permanently. A read taken mid-reply therefore reports
`streaming: true`, so an empty window while the target is composing is
distinguishable from an empty window because nothing is happening.

A Stop pressed mid-reply puts its stop card inside that tail: the card is a
durable `system` row, but `_flush_segment` lands the finished reply before every
stop card in the open segment (its chunk, tool-group and stop rows), so the card
moves one place down when the segment flushes. The flush runs inside the turn,
and a reply's text can reach it with no chunk row, so the cursor stops at the
first stop card in that segment while the turn still runs or the segment holds a
chunk. The card and the reply are served once the turn is over. Known limit: a
card served after its turn ended still moves if a later turn starts with no user
row (an agent-started turn) and streams straight after it; a `since` read that
lands while that reply streams is refused with `cursor_unavailable`, and
otherwise the card is served again and the reply skipped, as before. Pinned by
`test_session_read_stop_card_cursor.py`.

A stale cursor is refused, not clamped. A compacted or rewound transcript shrinks,
so a `since` past the end answers 409 `cursor_unavailable` and the caller falls
back to a tail read. Clamping it to the end would look friendlier and lose data:
the rows below the clamp are what replaced the old tail, a cursor never moves
backwards, so they would be skipped permanently while the response read as
"nothing new". A cursor exactly AT the end is not stale and still returns an empty
window.

## Ending a wait early

`session_end_wait(target)` is the other half of the poll loop: a caller that has
already seen the condition its worker is sleeping on can wake that worker instead
of letting the `wait` run out. `end_wait_target` runs `authorize_target` like the
other verbs and then applies a creator fence of its own: a target whose
`_created_by` is not the caller is refused `not_creator` (403) even for an owner
session, which the shared gate does not fence. Waking a sleep moves another
session's turn forward on the caller's schedule, and the caller that armed the
worker's wait is the one that knows when that is safe.

It reuses the End-wait button's mechanism rather than adding one. It reads the
`wait_id` currently tracked in `_wait_state` at request time (an MCP caller has no
countdown to name a stale id from), parks it in `_end_wait_request`, and records
the caller in `_end_wait_by`. The sleeping tool collects it from its next
keepalive reply, which then carries `end_wait_by`, and returns a normal result
naming the session that ended it. The turn is not cancelled and nothing is
discarded.

A target with no tracked sleep, or with `_wait_contested` set (two sleeps share
one session key, so neither can be aimed at), gets `ok: true, ended: false` with
an `info` string and nothing is parked. The SEL audit detail records
`requested`, `not_waiting` or `contested`. Channel agents are blocked from the
verb, and it is withheld from the conductor and member auto-approve grants; see
the comment on `_CONDUCTOR_DASHBOARD_GRANTS` in `agent_parts/spec_grants.py`.

## Stopping is safe to re-send

The Stop button escalates: a second press while the first cancel is still pending
hard-kills the turn, and the hard-kill path clears the slot's queue and its pending
steers. That is right for a button, where the second press means a person watched
the cooperative stop fail to take. It is wrong for an RPC, where a client that got
no response inside its 30s request timeout re-sends the same request — so on the
button's semantics a timeout retry would silently get the destructive variant of a
verb the caller asked for once, and the queued work would be gone with nothing
saying a retry rather than a decision caused it.

`session_stop` therefore withholds the escalation for a call it cannot tell apart
from a retry. `stop_retry.allow_escalation` records the first stop a caller makes
against a target and answers `False` for any repeat inside `WINDOW_SECS` (120s);
`stop_slot_turn` takes that as `escalate=False` and lets the repeat fall through to
its existing "stop already in progress" no-op.

Three properties are worth stating because each one is a way this could have gone
wrong:

- **Only the escalation is withheld, never the stop.** A repeat that finds the
  target running again soft-stops it exactly as a first call would. The window
  suppresses a kill, not a cancel.
- **The window is anchored at the first stop and is not extended by the repeats it
  absorbs.** So escalation is suppressed for at most one window: a client that
  retries forever is absorbed, and after 120s a stop that STILL finds the target
  winding down escalates — which is the case where escalating is the right answer.
  A sliding window would put a hard kill out of reach of any caller polling faster
  than the window.
- **The key is (caller, target), not the target alone.** A retry comes from the
  caller that made the original request; two different callers stopping one target
  are two independent decisions, and keying on the target would suppress the second
  caller's FIRST call — removing escalation from the RPC rather than making a retry
  safe.

The window is sized against what it has to outlast rather than picked: below the
30s request timeout it would expire before the retry it exists to absorb. Nothing
durable backs it, for `create_rate_limit`'s reason — a restart buys a caller one
window, not a capability.

The caller is told which of the two no-op facts it hit. `already_stopping`
separates "was never running" from "its cancel is still in flight", because a
de-duplicated retry reaches that reply routinely and rendering both as "nothing to
stop" would tell the second caller the opposite of what happened. A stop the target's
own compaction declined (`compacting`) is neither: its turn is still running, so the
tool says nothing was stopped, as `session_run_queued` says of the same decline.

## Closing archives, and re-checks at the point of no return

`session_close` is the tool-side equivalent of the tab ✕. It is **non-destructive**:
the conversation is saved to history (`closed=True`) and can be reopened later, so
closing dismisses the LIVE tab, it does not delete the transcript. It is a
strictly heavier act than `session_stop` — an in-flight turn is cancelled first
and its work discarded — so the tool description tells the caller to read the
session before closing it. Close waives the self-target refusal
(`allow_self=True`, as release does) on both its admission gate and its pre-pop
re-check, so a session that has finished its one job can archive its own tab; the
self-close cancels the caller's own running turn, which is the turn that asked
for it, and every other caller and target rule still applies. `close_target` passes
`closed_by_self` (the slot it authorized is the caller's own, derived server-side,
never from the request) down to `_close_slot`, which writes `by: self` on the
`session/closed` edge so `session_status` reads that worker `closed`, not `lost`. A Bot's own
DM thread (`mode == DM_SLOT_MODE`) is the exception and is refused
`member_thread_self_close`: only the person dismisses it. It reuses the dashboard's own close path
(`close_slot`), the same sequence the ✕ button runs: a synchronous tombstone,
auto-nudge-loop retirement BEFORE the awaits so no nudge resurrects the tab, the
owning app's close hook with rollback, persist-as-closed, and per-tab session
teardown. Its four failure modes surface as their own codes at HTTP 500
(`history_write_running`, `nudge_retire_failed`, `app_close_hook_failed`,
`history_save_failed`), which is why the routes now forward a 500 rather than
degrading it to 400. A target that loses its name during any of the close's
waits is refused 409 `target_replaced` before the next step that acts by key: the
shared close raises `slot_replaced` and `close_target` answers it with this
surface's code, the one its own pre-pop re-check uses.

### Naming a slot instance: the server-minted incarnation

`close_slot` pops the slot only after the nudge-lock and app-close-hook awaits, so a
list read issued before the close can be serialized while the closing slot is still
listed and arrive after it is gone. Nothing else on the wire identifies an instance:
`api_chat_slot_resume` restores `slot.created_at`, so `created` cannot tell a resumed
replacement from the original.

**Slot identity is explicit on the wire.** A key is reusable, so `created` cannot
identify an instance. Every slot row carries an `incarnation`: the slot's
`_dashboard_card_identity`, minted once per live slot object and never restored. The
card lifecycle already uses that id to tell a replacement from the original, so there is
one identity per slot, not two. `DELETE /api/chat/slots/{key}` accepts `?incarnation=`
to name the object the caller meant. A mismatch answers `target_replaced` at HTTP 409
before any teardown step runs. A replacement that takes the key during the close's
awaits is refused by `close_slot`'s own `slot_replaced` check.

**The dashboard sends it, and omitting it is permitted but unprotected.** A key-only
close cannot distinguish the object the user dismissed from a replacement that took the
key before the request arrived: the lookup resolves `slot` to that replacement, so object
identity holds and a live turn is archived. `deleteChatSlot` therefore carries the row's
`incarnation`. The parameter stays optional rather than required, because requiring it
would hard-fail two callers that cannot supply one: `docs/app-kit/migration-guide.md`
documents a key-only `DELETE` as the app pattern, and a client whose store holds no row
for the key names no instance. Naming the instance is protection a caller opts into; one
that omits it keeps the identity-only guarantee and nothing weaker. The client that
holds a dismissed row out of the sidebar lands as a separate change.

**Authorization is re-asserted at the point of no return.** `authorize_target`
runs before `close_slot`, but `close_slot` then awaits — auto-nudge retirement
takes the AutoNudge lock, and the app hook awaits external work — and a target
that was unmirrored and unlinked at admission can gain a channel mirror or link
in that window. Archiving a now-channel-backed session it was never allowed to
reach is exactly the boundary the `mirrored_target` / `linked_session_target`
guards hold, so `close_target` passes a SYNCHRONOUS `pre_pop_check` that runs
immediately before the slot is popped, after every await (the nudge retirements
and the app hook). It re-runs `authorize_target` with `skip_enabled_check=True` —
omitting the one part of that gate that can read config on the loop, since the
feature was already confirmed enabled at admission and disabling it mid-close is
not a containment boundary — and compares the re-resolved slot to the one being
closed **by identity**: a concurrent close-and-reopen can re-mint the same key
onto a different session, and popping that would tear down the replacement while
saving the stale slot (409 `target_replaced`).

There is a SECOND config read on that gate to close, not only the switch: the
ownership fence (`_caller_is_ownership_fenced` → `_member_caller` →
`_store_is_member_owned`) loads config on a cache miss to classify the caller's
store, and running that inside the no-suspension window is the same blocking-IO
hazard. `close_target` therefore never computes the fence inside the window: a
verdict the HTTP gate carried (a caller admitted as a crew member, see "Member
callers") is honoured as-is, and for any other caller it is resolved ONCE up front
— while the cache is still warm from `prewarm_enabled_check` and before
`close_slot`'s awaits — and passed to BOTH the initial gate and the re-check as
`precomputed_ownership_fenced`, so the callback consults a carried boolean instead
of re-deriving member-ownership from config on the loop. Being synchronous is the whole point —
there is no suspension between the last retirement, this re-check, and the pop, so
nothing (a channel mirror/link landing, a re-mint, or a racing `monitor_start`
arming a loop) can change between the final authorization and the archival; an
awaited re-check, by contrast, reopens exactly those windows. Any refusal aborts
the close, rolls back the retired nudge loop, and surfaces as the guard's own
status. This is the same "re-gate adjacent to the mutation, comparing identity not
presence" discipline `create_session` uses for its slot allocation, and the same
theme as the queued-drain re-check. The human ✕ path passes no check — the
person owns the tab and closes it unconditionally.

## Reviving is the mirror of closing, authorized from the metadata line

`session_revive` is the tool-side equivalent of clicking an archived session in
the History tab. It reuses the dashboard's own resume core
(`chat_handlers.resume_slot_from_history`, the request-free half of
`POST /api/chat/slots/{slot}/resume`), so a controlled revive and a human click
share one materialisation, one set of member-pin and delete/recreate barriers and
one set of refusal codes. A caller that runs a work ledger is left with a patrol, as
after a create ([monitor-architecture](monitor-architecture.md)). The revived slot is
idle — nothing runs until a `session_send` — and the reply carries its live key so every other verb can
address it. A `folder_id` files it as part of the same call, after the revive
has landed and only after the folder's existence was confirmed BEFORE anything
was revived, so a refused filing leaves history untouched. A filing refused after
the revive puts the session back into its own folder only while that folder still
exists; one deleted meanwhile leaves it unfiled.

**There is no live slot to authorize against, so the target-side checks read
the persisted metadata line instead** — the same fields `authorize_target` reads
off a live slot (`workspace`, `app`, `linked_session_key` / `channel_origin`,
`memory_mode`, `created_by`), in the same order, raising the same codes (a
workspace refusal names the fence's reason too when the fence also refuses). The
caller-side checks are literally shared: `authorize_target` and `revive_session`
both call `refuse_caller_identity` (key-only refusals, before the target is
resolved, so a refused caller learns nothing) and `refuse_caller_surface` (the
live-slot refusals, whose store-free half is `_check_caller_slot_fields` so the
revive's synchronous last-word check can reuse it), and the fence wording comes
from one `_not_creator_reason`.
The ownership fence therefore has the same reach on an archived session as on a
live one: an ownership-fenced caller (crew member, scheduled run, agent-created
session) may revive only a session whose `created_by` is itself, corroborated
against the crew-log session-tree lineage through `_slot_tree_parent` (the record
`create_session` writes from the in-process `_lineage_minted` witness) because the
metadata line is agent-editable: an unreadable lineage (crew log off, unseeded,
incomplete) or a different parent refuses `ownership_unverified`, fail-closed. The
`created_by` the metadata carries is restored onto the revived slot as attribution
only (`_lineage_minted` stays False) — reviving never transfers ownership to the
reviver. For the per-caller slot cap the revived slot is charged to the reviver
through an in-memory `_revived_by` field (the registry's `creator_slot_count`
charges `_created_by` or `_revived_by`, so create and revive share one
accounting), tested before the resume and re-tested, with the global cap, the
mirror, the store-recorded channel link and the four live-target fields, in the
resume core's pre-publish `containment` hook: the core hands the built slot to
the hook after hydration and before publish, holding it retracted from the slot
table and under construction while the hook awaits (a concurrent resume of the
key meanwhile is answered `resume_in_progress`), with the row broadcast held back
and the reopen write (clearing `closed`) deferred until the hook has passed, so a
refusal discards the built slot with nothing durable to undo and a clear that
cannot land refuses `reopen_failed` instead of publishing a tab that would not
restore. The existence and `created_at` identity barrier that guards the
hook-less resume is re-run after the hook's last await, again on the
verification read after the deferred clear, and a final time OFF the loop
(`asyncio.to_thread(log.get_metadata_status, ...)`, so its bounded retries pause
and outlast a Windows sharing-violation hold on a just-rewritten file) before the
second hook pass, so a session deleted or delete-and-recreated inside the hook
window is refused `resume_session_deleted` rather than published over the
replacement (an unreadable answer on that last read refuses `resume_conflict`
rather than falling through); the marker rollback compares `created_at` too, so it never archives
a replacement. Because the deferred clear, its verification read and that final
identity read are awaits after the hook's store-backed probes, the hook runs a
second time after them as the last awaiting act, so a channel binding recorded
in the store during those awaits is still refused. After that last await no file
is read: two lock-free witnesses stand in for it, the key's history-cache
invalidation generation (snapshotted before the off-loop read; every completed
delete bumps it) and the in-flight delete marker, and either one refuses
`resume_conflict` (409) immediately before the publish. The store-free answers (slot fields, caps) are re-asserted once more in a
synchronous `final_check` after the core's last await, immediately before the
publish; a refusal there restores the marker while the construction mark still
reserves the key, and the restore is confirmed by a re-read (one retry on a
raise): a marker that cannot be confirmed back answers `reopen_rollback_failed`
(503) in place of the refusal that triggered it, so the caller hears that the
durable session may reopen at the next start rather than a refusal that implies
it was left as found. A revive that finds the session already live (a live match
before the history scan, one that went live during it, or a human click that won
the race with the resume) answers through one builder that authorizes the live
slot as any live target before naming it: a protected slot answers with that
refusal and reveals neither its existence nor its key, an unprotected one answers
`target_already_live` with its key. Under a hook the built slot's `_app`,
`linked_session_key` and `channel_origin` are restored from the fresh metadata
re-read (the resume core hydrates neither link field itself), so the hook's app
and link checks read the line as it is, not a constant. The History tab's own
resume passes neither hook and is unchanged.

Resolution mirrors `_resolve_slot`'s doctrine for archived sessions: a target
may be a slot key, the `dashboard:<slot>` session key, the `dashboard_<slot>`
transcript stem, or an exact case-insensitive title, every form is resolved
before anything is returned, and two different sessions matching across forms
is `ambiguous_target`. A target that is LIVE is refused with `target_already_live`
and the message names the live key, because the caller asked for an archived
session and should learn that this one is not — the resume core would have
deduplicated the slot anyway, but silently answering "done" would hide that the
caller's model of the sidebar is stale. Member DM threads
(`member-*`) are refused outright (`member_thread_target`): they are opened only
through the roster route that re-checks the member binding.

## Listing what can be revived

`session_history_list` answers "what is there to revive?" so an agent does not
have to guess a title. `list_archived_sessions` runs the caller side exactly as
`revive_session` does (`refuse_caller_identity`, then `refuse_caller_surface`,
then the fence verdict) before touching history, so a refused caller learns
nothing about what is on disk. The catalog walk (`_scan_revivable_history`) runs
in a worker thread, newest first, and keeps a row only when revive would accept
it. Revive's target-side refusals live in one predicate, `_archived_target_refusal`
(metadata plus the store's link and mirror reading, answering a refusal code or
none), which both `revive_session` and the walk call, so a refusal added to revive
is hidden from the listing by the same edit. The walk asks it on the metadata
alone first and probes the session store only for a row that passes. The listing
adds the `member-` DM prefix guard and the folder filter. The store probes fail closed the
way revive's do, so a session whose link cannot be read is hidden rather than
offered and then refused. A fenced caller whose candidates the lineage cannot
vouch for gets `lineage_unknown: true` beside the rows it could verify, so an empty
answer during the post-boot unseeded window is not read as "nothing archived".
The live-slot table is snapshotted on the loop before the walk and re-read after
it (a session revived during the scan is dropped), and the caller surface and
workspace are re-asserted after the walk because the rows carry titles, the same
reason `created_session_status` re-checks. `folder_id` must exist in the tree
(`folder_not_found` otherwise); `limit` is clamped to 1..100. The walk stops at
the first eligible row past `limit` and answers `more: true`, so no metadata read
or store probe is spent beyond the page. It examines at most
`MAX_HISTORY_SCAN_ENTRIES` (5000) catalog entries, read through
`newest_session_stems`, which keeps only that many stems and mtimes and reads no
title or metadata line; when it runs out of them first it answers
`scan_truncated: true` (and `more: true`), and the scan's memory stays bounded
however large the archive is.

## Remote dispatch: `crew=` on five verbs (preview)

Wave 1 of [rfc-conductor-remote-dispatch.md](../../request-for-change/rfc-conductor-remote-dispatch.md). `session_create`, `session_send`, `session_read_message`, `session_stop` and `session_close` take an optional `crew` (a connected crew's instance id or exact name). A body (or, for the read, a query) that carries the `crew` key at all, whatever its value, is handed by its own `/api/session-control/*` route to `dashboard/handlers/remote_dispatch_routes.py` and never runs the local verb. Without the key the routes are unchanged.

| Verb | Peer call |
|---|---|
| create | `POST api/chat/slots` `{memory_mode, agent?, model?, refuse_unserved_model?}`; with a work item the title rides it, otherwise `PATCH api/chat/slots/{s}/title` follows when a title was given |
| send | `POST api/chat?ws=1` `{message, slot, turn_origin: "agent", steer?}` |
| read | `GET api/chat/slots/{s}?limit=N` (1-100); with `since=S`, `?before=S+N&limit=N` |
| stop | `POST api/chat/slots/{s}/stop` |
| close | `DELETE api/chat/slots/{s}` |

Each call is checked in this order, and each refusal has its own code:

1. **Switch.** `work_ledger.remote_dispatch` (default `false`, read per call) off refuses `remote_dispatch_disabled` before anything else. `agent.session_control` off then refuses `session_control_disabled`, as it does for every local verb. Off, the dashboard MCP server's `tools/list` is byte-for-byte the table's own; on, it adds a `crew` property to exactly these five schemas. The validator schemas accept `crew` either way, so the gateway, not an unknown-field error, answers a call that carries it. A stray `requires` on `session_create` with the switch off is refused: alone, by the tool with `requires is taken only with crew or work_item`; with `work_item` and no `crew`, by the tool with `work_item is taken only with crew` (nothing is sent to the gateway); with `crew`, by the gateway with `remote_dispatch_disabled` (403).
2. **Owner-only caller.** The declared key is owner-minted (`is_owner_minted_session_key`, the `dashboard` namespace; `owner_only`); the shared agent-caller resolver (`handlers/guide.py` `_resolve_agent_caller`) admits it with its own codes; the slot was not opened on another caller's behalf (`_created_by` / `_lineage_minted`) and is not a crew member's thread (`owner_only`); the session is a conductor mode chat, judged by the predicate the conductor mode agent lock uses (`crew_mode.slot_is_crew_mode_root`), so a plain chat on any other agent is refused (`conductor_mode_only`); the session is not bound to a private member store (`private_memory`); the session is not the bound worker of any work-ledger item here, read through the same binding `work_brief` resolves and refused when it cannot be read (`crew_caller_is_worker`), which keeps dispatch one level deep: a session another gateway's conductor opens here is bound to its mailbox item once the peer side binds at create (RFC wave 2), and a nested conductor is a bound worker too; and finally the running turn must be one the owner sent (`crew_owner_unverifiable`). That last arm, `owner_unverifiable_reason`, is the crew-read gate's slot check (`handlers_instances_crew_reads._slot_refusal`): the turn carries `_turn_owner_sent` and the slot was not opened on another caller's behalf. A dashboard login a messaging channel minted for someone else fails it, and so does a turn the person did not send (a loop wake, a `session_send`, a sub-agent completion). The earlier arms refuse first, so each refusal still names the rule a caller fails.

   **The patrol-wake exception (wave 4, maintainer decision).** Two wave 4 paths are NOT held to the owner-sent arm: the pull `work_ledger_read` runs for a remote item, and the decide forward a recorded `decide` on a remote item sends. Both may run on a turn the owner did not send, such as a patrol wake, because the conductor's own patrol is what drives them. Their reach is the one remote item bound on the caller's own ledger: the pull reads only that item's crew and slot, and the forward PATCHes only that slot's `work-item`. Both run only with `work_ledger.remote_dispatch` on, which defaults to off. This is a deliberate exception, not a precedent: any later crew-scoped read still applies the owner-sent arm above.
3. **Crew.** An exact id wins over any name; a name resolves only when one crew carries it (`crew_unknown`, `crew_ambiguous`, `crew_invalid`).
4. **Target fence.** send/read/stop/close reach only a peer slot this caller's slot created with `session_create(crew=)` on that same crew (`crew_target_not_dispatched`). The record lives in gateway memory, at most 64 slots per caller (`crew_dispatch_limit`), and a close forgets the slot. It does not survive a hub restart. An open item on the caller's own ledger bound to that slot on that crew (`worker_session_key` + `worker_instance_id`, wave 4) also admits the slot, and that pair does survive a restart.
5. **Version.** The hub reads the crew's version (`remote_dispatch_routes.check_version`) but never refuses on it: a `major.minor` that differs from this hub's logs one warning per crew and version, and the call goes ahead. A crew reply that shows it does not know the call (a plain non-JSON 404 on the route) is refused `crew_peer_incompatible` (502), naming both versions (`skewed_reply`, `incompatible_error`); a JSON 404, a 5xx and a network fault keep their own codes. A disconnected crew answers `proxy_peer_not_connected`, and a version read that fails `crew_version_unknown`. A read, stop, close or a create with neither `requires` nor `work_item` skips the read when the crew's known version was read under `VERSION_REUSE_SECS` (60 s) ago; its first peer call still refuses a disconnected crew `proxy_peer_not_connected`. A send always reads. One deliberate exception, keyed to a parameter an old crew silently ignores: a `send` to a crew whose known version is below 0.12.0 (`TURN_ORIGIN_SINCE`, the first release that honours `turn_origin: agent`) is refused `crew_peer_incompatible` before any peer call, because that crew would run the agent's turn with a person's rights. An unknown or unparseable version is not refused.
6. **Path fence and redaction.** Every peer path is built from the table above, its slot key held to one plain segment, and passes `_proxy_canonical_path` before `SshTunnelManager.proxy_request` sees it (`proxy_path_denied`). A reply cut off mid-body is refused `crew_peer_interrupted`, and a non-JSON reply with a 5xx status (aiohttp's page for a crew route that raised) `crew_peer_server_fault` (502), its body never read. The crew `session_create`, `session_send` and `session_close` tools report both, and `proxy_peer_unreachable`, as an unknown outcome: the crew may have acted, so the caller is told to check before repeating, never that the call was refused. Any other peer reply must be JSON within `PROXY_REDACT_BUFFER_MAX_BYTES` (any other non-JSON reply is refused `proxy_content_type_refused`, a plain 404 aside) and is run through `_redact_peer_payload` before any field is read. A create reply whose `key` is not one plain segment is refused `crew_reply_malformed` and nothing is recorded.

A crew read returns each row's `index` and a `next_since`, like the local read, whenever the crew's page carries `next_before` and `total`, except a tail read (no `since`) of a running crew session, which carries no `next_since`: a deferred segment cut can keep an in-flight chunk run below the page, and its later deletion moves every row after it down one, so no position that page sees is safe to resume from. The positions are the crew's own collapsed wire rows: row `i` of its page is `next_before + i`. `since=S` is the crew's older-page read for rows `[S, S+N)`; the hub drops rows below `S`, so it is one peer GET like a tail read, and the crew's `from`/`since`/`digest` cursor is not used because only the crew can compute its digest. `next_since` stops before the first in-flight row (a role in `chat_persistence._TRANSIENT_ROLES`, `streaming` included) and the reply then carries `streaming: true`; a since read sends no row at or past it. A row the crew renders as nothing holds a position it does not send, so later positions read low and the next read re-sends a row rather than skipping one. Refusals: `since` not an integer `invalid_pagination`, below 0 `invalid_since` (both 400, before any peer call); past the crew's `total` `cursor_unavailable` (409); a page the crew cut by bytes so it starts after `S` `crew_page_cut` (409, read again with a smaller `limit`; `limit=1` always fits); a since read whose crew reply carries no positions `crew_reply_malformed` (502).

Every send carries `turn_origin: "agent"` (`dashboard/agent_origin.py`), so the crew runs it as an agent's turn that holds no person-only right. Outgoing message and title text passes the exfiltration-URL then the credential redactor; an incognito or temporary caller is refused `ephemeral_caller`.

A crew create takes only `title`, `agent`, `agent_kind`, `model`, `work_item` and `requires` (`crew_field_unsupported` for anything else; `_CREATE_FIELDS`). It also takes the `request_id` and `request_attempt` the tool posts once per call with (`session_control_replay`), which stay on the hub. `requires` is read on this hub only (below) and never sent to the peer. `agent_kind` takes the local create's one value, `template`, and rides the peer create so a same-named crew member there is not selected; any other value is refused `invalid_agent_kind`, and a kind with no `agent` `agent_kind_requires_agent`, before any peer call. Without it the peer resolves `agent` name-first, a bare `kirocrew-worker` included. `memory_mode` is always this hub's `dashboard.default_memory_mode`. An omitted `agent` sends none, so the crew applies its own default. A named `model` rides with `refuse_unserved_model: true`, and the crew's create then judges it as a local `session_create` does (`_child_model_pin`), on the harness its unnamed chat launches on: an id that harness does not serve is refused `model_rejected` before anything is made there, which the hub answers as `model_rejected` (400) with the crew's reason; a Kiro CLI alias is stored as the harness's own id, and the reply's `model` is the pin the crew stored. Without the field, the crew's create keeps a model as written, as a crew that predates it does. A crew create without `work_item` arms no patrol.

### Wave 4: a crew worker born bound, its reports pulled on read

`session_create(crew=, work_item=<item id>)` creates the crew session already bound to one of the caller's own items (`dashboard/handlers/remote_ingest.py` `create_bound`). The item must be on the ledger the caller's key names, open and unbound (`unknown_item`, `item_closed`, `already_bound`). The peer create carries `work_item {conductor_key, item_id, title, acceptance, decision}`; a reply without the matching `work_item_id` has its slot closed at once and is refused `crew_peer_lacks_work_items`. Then a recorded `bind` stores `worker_session_key` (the peer's slot key) and `worker_instance_id` (the crew) on the item, writes no binding file, and arms the patrol a local bind arms. A bind that does not record closes the peer slot. With the switch off the tool refuses `work_item` without `crew`; the MCP schema advertises it on `session_create` only while the switch is on.

With the switch on, a peer's `crew_busy` refusal of the create keeps its code (`crew_busy`, 503) instead of `crew_peer_refused`. Its message names the short resource and what the peer measured, read from the typed fields of the reply's `headroom` only (`remote_dispatch_headroom.busy_detail`: `mem_free_gb`, `disk_free_gb` or `load_per_cpu` by the short word, and `open_workers`), as `short on memory (23.4 GB available, 4 open hub workers each holding one estimate)`: the gate refuses memory or disk when the free reading minus one estimate per open hub worker leaves no room for one more, so a host with ample memory is refused once enough workers are open, and the bare word would send the operator to the wrong place. A field that is missing or not a reading is left out, and a `load_per_cpu` under the 1.0 threshold too, since the execution cap refused then and the snapshot does not carry it. The peer logs the same line at info when it refuses (`crew_busy_response`); without it the refusal left only an audit event.

With the switch on, `work_ledger_read` first pulls each open remote item (at most 32 per read, 4 s each and 6 s per read, tried longest-ago first), reading the roster under the board lock: the crew's slot list (`running`, `pending_approval`, and `closed` when a complete list lacks the slot) and `GET api/chat/slots/{s}/work-item`. The work-item read asks for the newest 50 events (`PULL_EVENT_LIMIT`); when that tail holds none of the peer event ids already filed and is not the peer's whole log, it asks again for the whole log (`work_ledger.MAX_EVENTS_PER_ITEM`). Under the board lock, and only while the item still names the same crew and slot, every peer report event after where ingest stands is filed, oldest first, as an ordinary recorded `report` (actor `worker`, `by` the peer slot, `board_copy`) carrying the peer's own event id verbatim as `peer_event_id` and as the hub event's id (`dashboard/handlers/remote_ingest_peer.py`). Where ingest stands is never stored: it is folded from the crew log, as the newest report in the peer's log whose id the work fold holds as filed on the item's current binding (`projection_work._work_peer_report`, reset by `bind` and `retire`), so a kill, a refused append or a ledger rebuild leaves it where the crew log says. The fold files each peer event id once, so a repeat is a no-op, and, as the peer coalesces, a progress id replaces the progress id filed just before it (a `decide` in between stops that), so progress churn never pushes a question, blocked or done id out of the fold's 200-id window. Earlier events carry only `status` and `summary` (stamped with the event's `ts`, never later than the peer item's `last_report_at`); the newest, when it says what the peer item says, is filed with the item's latest fields (`artifacts`, `deliverables`, `pr`, `reason`, its `last_report_at`). Of the peer's deliverable rows it takes only those numbered above the highest peer row `seq` the binding has taken (`peer_deliverable_seq` on the filed entry, folded per binding and reset by `bind` and `retire`), merged into the hub item's own rows as a local report's are, so a path a later report names again is a new row and wakes the conductor. A row the hub takes from a remote worker names that worker's crew (`worker_instance_id`, the item's own at filing); a path reported again replaces a row only when the same crew saved it, so a local report never replaces a remote worker's row. The merged list is sized as the local report route sizes a report, with every field a local worker cannot shorten (its session key, the round, `pr`, `wake_at`, the stamps and the event text) at its widest, so a later local report with a short summary and nothing else new carries it (an entry that carries no list is sized by what it writes); past one crew-log line it loses its oldest rows until the entry fits, and when not even the newest row fits the report is filed without its new rows and logged (`remote_ingest_report._file_one`). Once a binding has filed by peer id, only peer ids decide where ingest stands, never stamps (the binding's stamp floor no longer gates the pull), so a peer clock that steps back reorders nothing; a peer log that holds none of the filed ids makes every report in it new. A pull whose paging choice could not read the fold files nothing from its short tail (`work_fold_unreadable`); the next pull pages. A filing that fails with `crew_log_unrecorded` or `ledger_write_failed` stops the pull before any later report; one that can never file is passed over, and its id rides as seen (`peer_seen`) on the next filing that lands, so it is never counted again. Each passed-over report, and a peer log at its cap that holds no filed id (it may have rolled past), is counted once on the next filing that lands (`peer_skipped`) and shown as the row's `remote_reports_skipped`. A binding whose reports were filed before peer ids (a floor but no id) files only the newest report, and that filing records the ids of the retained reports before it as seen (`peer_seen`). When the item still lacks the peer's latest fields after that (a same-second repeat with a new reason, artifacts or pr keeps its event id), they are filed alone, deduped against the item. The report passes the peer's own report schema, redaction and one-line fit; one that fails is not filed and the row says why. What the pull learnt is kept in `work-ledger/remote/<board>/<item>.json`, outside the board directory, so a rebuild never prunes it. A crew that is down, skewed or unreadable keeps the last answers and sets `crew_state`, `crew_down_since` and `remote_error`; nothing is ever invented as a status.

Each crew is read once per pull with `POST api/chat/work-items/pull` (`dashboard/handlers/remote_batch_pull.py` on the hub, `remote_work_items_pull.py` on the peer; owner token, read only, the same preview gate and redaction as the per-slot read), every crew at once, each cut off at one item's 4 s budget. Per item the hub sends its slot, up to 16 of the peer event ids the fold holds as filed (newest last), the binding's newest filed peer stamp and a digest of its worker fields (`remote_ingest_peer.worker_digest`); nothing new is stored for it. The peer answers each item's `live`, `running`, `pending_approval` and `trust_active` from its own slot table (`closed` is a slot that is not live), and the copy with its events from the newest report the hub filed onward (the whole log when it holds none of them) only when that report is not its newest, its `last_report_at` differs from the stamp, or the digest differs. Each answered item is filed exactly as above, before any per-item read, so a stalled crew never spends their deadline. A crew that answers a plain 404 or anything that is not a batch reply, or one not connected or version-matched, is read per item as described above.

With the switch on, the hub also runs that pull with no model turn on each work-ledger patrol tick (`autonudge_service/tick_bounds.py` `_pull_remote_reports`, bound by the gateway to `dashboard/handlers/remote_puller.py` `pull_on_patrol`): at the start of the tick, before the person-wait hold and the probe read the ledger, it pulls the loop's own board once, only when that board holds an open crew-bound item or a retired slot still to close (`work_ledger.board_has_open_remote`) and its cache is not flagged dirty (a dirty board waits for a rebuild). A board with only local items makes no peer call. The pull is cut off at 10 s, so an unreachable crew delays only its own conductor's tick, and a failed pull never fails the tick. A board a read is already pulling is skipped. Nothing pulls between ticks: there is no background task. A filing the crew log refuses is retried for the same peer snapshot (stamp and worker fields) only after 10 minutes (`remote_ingest.UNRECORDED_RETRY_SECS`), on a read too; a changed snapshot is filed at once. A pulled report is filed exactly as on a read, so the hold and the probe gate see a remote `done`, `question`, `blocked` or `reply` on that same tick (its crew-log push may also arm a tick, which pulls again and finds nothing new). The person-wait hold (`probes/work_ledger.py` `person_wait_fingerprint`) applies to a board with a remote item only while every remote item's last pull is fresh (`work_ledger.remote_pull_fresh`: connected, slot list read, no error, at most two patrol intervals old, `work_ledger.REMOTE_PULL_FRESH_SECS`); a stale or failed pull, or the switch off, lets the patrol run.

A remote row adds `worker_instance_id`, `crew_state`, `crew_down_since`, `pending_approval`, `remote_error` and `remote_reports_skipped` (compact rows too; `null` when the work fold cannot be read). Its `stale`, the Crew board's and the work-ledger probe's stall wake all answer liveness from that stored record through `work_ledger.item_liveness`, never from this gateway's slot table; with no pull yet it reads neither running nor closed. A stored `running` counts only while the record's `crew_state` is `connected` or `connecting` and the last pull that reached the crew is at most `work_ledger.REMOTE_PULL_FRESH_SECS` old (`work_ledger_remote._crew_seen_recently`, the same age bound `remote_pull_fresh` uses). A crew that goes down keeps its last answers, so without this bound a worker last seen running there would never read quiet and not running; with it, the item goes stale. A recorded `decide` on a remote item then PATCHes `api/chat/slots/{s}/work-item {decision}` (scrubbed); the reply carries `remote_decide` `{ok}` or `{ok: false, code}`, and the local decision stands either way. The whole forward (its per-item lock, the settled read and the PATCH) is bounded at 10 s (`DECIDE_DEADLINE_SECS`), under the record tool's 30 s wait, and past it answers `crew_decide_timeout`. The pull and the forward run on a patrol wake too; see the patrol-wake exception under the owner-only caller rule. With the switch off none of this runs and a board with no remote item reads and records exactly as before.

### Wave 5: the hub picks the crew

With the switch on, `session_create(work_item=)` without `crew` places the item (`dashboard/handlers/remote_placement.py`). The caller passes the same owner checks as `crew=`. A registered crew is eligible when its tunnel is `connected`, its version can be read (a `major.minor` skew only warns), and a fresh `GET api/chat/headroom` shows `mem_free_gb` and `disk_free_gb` of at least one estimate each (`work_ledger.remote_dispatch_memory_gb`, default 5, and `remote_dispatch_disk_gb`, default 5; see Wave 6) and `load_per_cpu` under 1.0. A crew whose route answers 404, whose memory or disk reading is missing, or whose version and headroom reads take over 5 s is skipped; a missing `load_per_cpu` does not skip it, as the peer gate also passes an unknown load. On Windows that reading is always missing (`resource_status._read_load_per_cpu` reads `os.getloadavg`, which Windows lacks), so no Windows crew is skipped or refused for CPU load: the peer gate's one `cpu` refusal there is the execution cap (running agents at or above `adaptive_exec_cap()`). The item is checked open and unbound on the caller's ledger before any crew is probed (`unknown_item`, `item_closed`, `already_bound`).

Requires (audit D2): the create may carry `requires: {"tags": [...], "logins": [...]}`, parsed by `remote_placement.parse_requires` before any crew is probed. Each name is 1-32 of `a-z0-9_-`, not starting with `_` or `-`, with a letter, at most 16 per list, logins only a tool `git_gateway.readiness_tool` names (`az`, `gh`, `glab`); anything else, or another key, is `requires_invalid` (400). A crew whose headroom lacks a required word in `tags`, or does not report exactly `valid` for a required login in `logins`, is filtered out before ranking, whatever its room. When no crew that answered meets `requires` and none that meets it was only short on room, the reply is `crew_requirements_unmet` (503) naming what each crew lacked, and the item stays open and unbound. When a crew meets it but has no room, the reply stays `crew_none_available`, and its message adds what the other crews lacked. A named `crew=` create with `requires` reads that crew's headroom first (`remote_placement.check_crew_requires`) and is refused `crew_requirements_unmet` when it lacks any, or when its headroom cannot be read. `requires` is never forwarded to the peer. The peer's headroom carries `tags` (`work_ledger.remote_dispatch_tags`, same word shape, others dropped, and a tag the credential redactor would change dropped too) and, on `GET api/chat/headroom` only, `logins` (left out, with no login check run, when the read carries `logins=0`: the hub sends `logins=1` for an item whose `requires.logins` is set and for a `crew_list` call with `logins: true`, and `logins=0` for every other placement and `crew_list` read, so a hub that predates the query still gets `logins` and a peer that predates it ignores it; `remote_dispatch_headroom.peer_logins`: `git_gateway.login_status` per host, the probe `git_readiness` runs, keyed by `git_gateway.readiness_tool`; `signed_in` is `valid`, `not_signed_in` is `expired`, other answers absent, `unknown` while a first check runs; none while `git_gateway.lending_refusal` answers, a gate read on every request; each host cached 120 s, refreshed on its own, at most 3 s wait). A required login reported `unknown` is named `still checking; retry shortly` in the refusal. The redaction sink row "Crew tags a peer advertises to a dispatching hub" covers the tags. `crew_list` (`remote_crew_list._tags`, `_logins`) shows both per row: `tags` re-held to the same word shape (`work_vocab.coerce_dispatch_tags`, which stops at 16 so a long peer list costs one pass), and, only when called with `logins: true`, `logins` as a known tool mapped to `valid`, `expired` or `unknown`, any other key or word dropped; `logins` is `null` otherwise, and a peer whose reply carries no `logins` object is named `logins` in `unread`. Every `crew_list` headroom read also sends `setup=1`, which placement never sends, and the peer answers `skills` and `mcp_servers` (`remote_dispatch_headroom.setup_names`): the keys of the skills `skill_search` serves with no project that `SkillsLoader._is_user_authored` calls the user's, and the switched-on servers `mcp_discovery.list_servers` lists that are neither Kiro Crew's own (`crew_owned_mcp_servers`, a granted opt-in server included) nor an app's (`_app_owned_mcp_servers`), names only, sorted, a name `redact` would change dropped; `skills` is left out while the skill catalog is still building. With `mcp: true` the read adds `mcp=1` and the peer answers `mcp`, each listed server mapped to `connected` (probe status `ok`), `failed` (`error`, `needs_auth`) or `unknown` (any other); when the MCP Servers page's probe is older than its 10-minute freshness (`_MCP_PROBE_CACHE_SECS`) the peer starts that probe (`_bg_mcp_probe`, single-flight) and waits for it at most 3 s (`MCP_WAIT_S`), alongside the login wait. The hub (`remote_crew_list._peer_names`, `_mcp_states`) keeps at most 500 names per list and counts the rest (`skills_omitted`, `mcp_servers_omitted`, `0` by default, said on the `skills:` / `mcp:` line), drops a name `_cap_str` would change or that is not printable on one line (`str.isprintable`: a line break, a tab), as it drops such an agent or model name and blanks such a default agent or version text, and shows a state only for a name it kept; a reply without `skills` or `mcp_servers`, or without `mcp` when asked, names the field in `unread`, and the field stays `null`.

Unread crews (audit D2): a placement refusal `crew_requirements_unmet` also names each connected crew whose version or headroom read failed, timed out or answered non-2xx (or not an object), as `<name> could not be checked`, after what the others lacked (`remote_placement._candidate` answers `_UNREAD` for it). Such a crew counts as lacking nothing, so it never changes which refusal is given: a qualifying crew short on room still answers `crew_none_available`, whose text D2 leaves unchanged. A crew that is not connected is not named, and a named `crew=` create keeps its own refusal (`check_crew_requires`).

Reservations: each open item on any ledger here bound to a worker on that crew (`work_ledger.open_remote_bindings`, a `done` worker kept open included) and each work-item create to that crew still in flight on this hub (placed, or named with `crew=`) reserve one estimate. The choice and the in-flight count are taken under one lock, so two dispatches at once never both rank the same crew first. The hub picks the crew whose scarcer of memory and disk, after reservations and counted in estimates, is largest (ties by instance id). A `crew_busy` reply moves on to the next crew, and so does a 409 `duplicate_item` (that crew already holds a worker for this item, for example from a create whose reply was lost; it made nothing, and placement leaves that worker alone). A placed reply names each crew skipped this way under `skipped`, and `crew_none_available` names them too, each busy crew with its short word and measurements (`a answered crew_busy: short on memory (23.4 GB available, 4 open hub workers each holding one estimate)`). The 15 s limit is best effort: once 15 s have passed since placement began, no new crew is tried. A create already started (its config load, board-lock wait and peer POST included) runs to the end, so it can outlast the tool's 30 s wait and bind after the caller gave up; the next `work_ledger_read` shows the binding. A probe that fails in any way skips that crew; any other refusal ends the placement, because that create may have reached the peer. With no crew left the reply is `crew_none_available` (503) and the item stays open and unbound. A retry must come from a turn the owner sends: like every `crew=` call, placement refuses a patrol or loop wake (`crew_owner_unverifiable`). A placed reply carries `placed: true` and the crew it chose. With the switch off the create route never enters this path.

### Wave 6: estimate defaults

The two estimates are measured, not guessed. Both stay config keys; a missing or non-positive value uses the default. They are read only with the switch on.

| Key | Old | New | Basis |
|---|---|---|---|
| `remote_dispatch_memory_gb` | 2 | 5 | largest worker session tree measured, full suite aside |
| `remote_dispatch_disk_gb` | 10 | 5 | ~2x one self-contained clone with dependencies |

Method, 2026-11-01, Linux, 48 CPUs, 184 GB, kiro-cli 2.37.0. Memory: every live `kiro-cli acp` session tree (the session root and all its descendants: the agent runtime, its MCP servers, and any build or test it ran) was sampled every 10 s for 10 minutes, 23 sessions. GB here is GiB, as the headroom reading uses. Per-process `VmRSS` and `RssAnon` come from `/proc/<pid>/status`; PSS was not readable across sandboxed sessions, so `RssAnon` (private memory) is the shared-page-free figure. Peak tree size per session, in GB, over the 22 sessions that did not run the full suite:

| | median | p90 | max |
|---|---|---|---|
| `RssAnon` | 1.1 | 2.4 | 4.2 |
| `VmRSS` | 1.7 | 2.9 | 5.0 |

The memory gate compares free memory with the estimate alone, with no floor on top, so the default is set to the largest session, not the p90.

An idle session with few MCP servers is 0.6 GB; one with the usual MCP servers is 1.4 to 2.9 GB. One session running the full test suite under xdist reached 102 GB (26 test workers at about 4 GB each). That run is left out on purpose: the suite sizes its own worker count from the host's free memory (`resource_status`), so no per-worker constant can cover it; the next create's live memory reading sees what such a run leaves free.

Disk: a fresh `git clone --filter=blob:none` of the repository is 983 MB (356 MB of it `.git`), `website/node_modules` after `npm ci` is 869 MB, and an existing worktree's backend virtualenv is 430 MB (sizes from `du`): 2.3 GB for one self-contained worker. The default doubles that for build output, test temp files and repository growth.

Why fixed defaults and not a peer-reported per-worker figure: a fixed default changes two numbers and no wire format, older peers and hubs agree on it, and the peer gate already reads live free memory and disk on every create, so a worker that outgrows the estimate shrinks the headroom the next create on that crew is checked against. A peer-reported average would add a reply field, sampling state on the peer and a trust question about a number the hub cannot check, for a ranking the peer gate overrides anyway.

### Wave 8: retire and redispatch

With the switch on, the conductor's `work_ledger_read` retires a remote binding whose crew this hub process has seen unreachable, on each read's own tunnel state and in the stored record, for longer than `work_ledger.remote_dispatch_retire_minutes` (default 30). `ingest_board` also runs on each work-ledger patrol tick with no conductor turn, so `_retire_overdue` can retire a binding, leave it `redispatch_due`, and close its old slot on reconnect, with no model turn spent; the redispatch itself still waits for a turn the owner sends. With pulls only on patrol ticks (300 s), the down clock starts at the first tick that sees the crew down and the retire lands on the first tick past the limit, so at most two intervals after the limit would have been reached under continuous pulls. A patrol paused for an approval, or none at all, pulls only on the conductor's own read. A retired slot is closed even after its conductor stops patrolling (its items closed): a close-only sweep (`remote_puller.sweep_closes`) runs once at boot, after the startup tunnel revive (`instances_lifecycle._retake_hops_then_revive`) so revived crews read connected, and on every work-ledger patrol tick of any conductor here, with no timer of its own. It finds boards holding a `retired` entry, or a closed item still bound to its crew, from local files alone (`work_ledger.boards_with_pending_close`, closed items included), and keeps only a board where one such slot's crew reads connected before it picks the window (at most 64 boards per sweep, rotating, the sweep cut off at 10 s), so a board whose slots to close are all on crews down or removed takes no place in it. It reads each board's items under its board lock as a pull does and hands each to `remote_ingest._schedule_closes`, which sends the DELETE only to a crew whose tunnel already reads connected and skips a slot whose close is in flight or backing off. Only once every board of the window was handed on does it record a missing retire (`_retire_left_bound`, below), so no close waits on that write; meanwhile it keeps only those items' ids and reads each again under its board lock just before its retire, so what it holds does not grow with the number of boards it visits. The scan keeps each board's answer, the crews of its slots still to close, by its `items/` directory's `(st_ino, st_mtime_ns)` (`work_ledger_remote._PENDING_CLOSE_MEMO`) and reads a board's item files again only when that stamp moved, so a sweep over boards nobody wrote costs one stat per board. It judges the two-second settle rule before it starts each walk, so a walk begun inside the margin is never cached even if it ends after the margin. It keeps no answer from a walk whose directory listing failed or that could not read every file, nor one naming more than `_PENDING_CLOSE_CREWS_MAX` (64) crews, which that sweep still uses whole. Reading every item file on every tick passed the 10 s bound on a busy home before the scan returned (`test_remote_dispatch_close_scan.py`). The gap left: with no conductor patrolling anywhere here, a crew that reconnects after boot is closed only at the next boot or patrol tick. A second known gap: a conductor that leaves Trust ends its remote worker's grant only on a pull (`ingest_board` sends `trust: false` when the peer reports `trust_active`), so the grant lasts up to one patrol interval (300 s) with a patrol running, and up to its own expiry (`agent.yolo_duration`, default 6 h) with none. With the switch off nothing pulls and nothing is closed. The clock is monotonic and in memory: it starts at the first read after process start that sees the crew down, so a stored `crew_down_since` from before a restart, and time the host spent asleep, never count; a read that sees the crew `connected` or `connecting` stops it (`connecting` also clears `crew_down_since`). The retire is a recorded conductor write (action and event kind `retire`, `dashboard/handlers/remote_ingest.py` `_retire_overdue`, store `work_ledger.apply_remote_retire`): the pair moves into the item's `retired_bindings` (oldest first, at most 8: a `destroyed` entry is dropped first, a `retired` one never, so a ninth retire while all eight are `retired` is refused `retired_history_full` and the binding stays) with the worker's last `artifacts.branch`, the reason `crew_unreachable` and a stamp, and the item stays open and unbound. The item's remote record names the binding it describes (`RemoteState.binding`) and starts fresh after a retire, so a later binding is timed from its own crew and its reports are not held against the retired worker's last stamp: the report floor belongs to the binding (`RemoteState.report_floor`), never the item. A retired item with no readable record has no floor; only an item never retired falls back to its `last_report_at`. If that fresh record fails to store, the old one still names the retired pair and the item is fenced: nothing is ingested on it, a bind is refused `crew_retire_pending`, and each later read retries the store. A bound create (`remote_ingest.create_bound`) stores the same fresh record before the crew create when the item has none, so an item released from a deleted local worker is not floored on that worker's last report either. A rebuild from the crew log keeps the history and the unbound pair.

The owning conductor can retire a binding itself: `work_ledger_record action=retire reason=login_blocked|wrong_crew` on its own item (`work_ledger_conductor._record_conductor_retire`, then `remote_ingest.retire_by_conductor`). It runs the same write as the timed retire (`_record_retire`, so the binding stamp, the dispatch-record eviction, the fresh record and the `retired_history_full` cap are the same), with the conductor's reason on the history entry and the operation `work_ledger_record.retire` in the audit trail. The pair always comes from the item, never from the request. The schema admits only the two conductor reasons; `crew_unreachable` stays the hub's own. The retire closes a live peer slot, so before anything is written it passes the same gate `session_close(crew=)` does: `agent.session_control` (`session_control_disabled`, 403) and `remote_dispatch_routes.authorize_remote_dispatch`, owner-sent arm included (`crew_owner_unverifiable`, 403, on a wake or `session_send` turn, with the item and the peer slot untouched). The patrol-wake exception above does not cover it. The route refuses `remote_dispatch_disabled` (403) while the switch is off, `unknown_item` (404) for an item not on the caller's own board, so only the owner can retire it, `item_closed` (409) for a closed item, `retire_not_bound` (409) for an item bound to no session and `retire_not_remote` (409) for an item bound to a local session. Once the retire lands, the old slot's close is started at once when its crew reads connected (`_schedule_closes`), else by the first pull that finds it back. Placement then skips the retired crew (`retired_crews`), and `session_create(work_item=)` binds the same item to another crew.

Only the current binding is read. Ingest pulls only the pair the item holds, so a report a retired worker files later, `done` included, is never applied. The retire drops the slot from the in-memory dispatch record (no peer call), so `send`, `read` and `stop` reach only the current binding and refuse a retired slot without reading the history (`crew_target_retired` when the history names it, else `crew_target_not_dispatched`), and the slot stops counting against its caller's crew-session cap. A retire that does not land puts the slot back for every caller that held it. Evict, write and restore run under the cap lock (`remote_dispatch_routes.cap_lock`), which a `session_create(crew=)` also takes for its cap check and for its record, so the cap never reads a record a retire is still settling. A `session_close(crew=)` of a retired slot is admitted only when the history can be read and holds it. When a retired binding's crew reads `connected` again, the read starts one close of the old slot (its own task, so it never delays the read): a best-effort `PATCH api/chat/slots/{slot}/work-item` with `trust: false` first, so a slot whose close then fails holds no Trust grant, then `DELETE api/chat/slots/{slot}`; a 2xx, or a 404 `slot_not_found`, records `destroy` and the entry reads `destroyed`. A failed close (a timeout, a refusal, a version skew, or a `destroy` that did not record) leaves the entry `retired`, still close-only, and backs off: the first sweep or read past the wait tries again, the wait starting at `remote_ingest.CLOSE_RETRY_SECS` (60 s) and doubling up to `CLOSE_RETRY_MAX_SECS` (1 h). There is no timer of its own, and a crew that is not connected costs no try. The backoff is in memory, so a hub restart tries every slot at once. The owner's `session_close(crew=)` still closes it and records `destroy` too.

Closing a remote item (RFC §5c): after a write that closes a crew-bound item, the record route (`work_ledger_conductor._close_remote_item`, then `remote_ingest.close_remote_item`) records a `retire` on the CLOSED item with reason `owner_closed` or `item_closed` (operation `work_ledger_record.close`; the store admits these two reasons only on a closed item and every other reason only on an open one; the schema never offers them to a conductor), then sends `PATCH trust: false` to the pair the item held, then starts the close (`_schedule_closes`). When the retire did not record and the peer did not take that PATCH, `_resend_revoke` resends it in memory with the failed-close backoff until the peer takes it or `REVOKE_RESEND_SECS` (24 h, the ceiling on a grant's lifetime) passes; a hub restart drops the resend. `owner_closed` means the close ran in a turn that passes the `session_close(crew=)` gate (`agent.session_control` and `authorize_remote_dispatch`, verb `item_close`; any refusal or error reads as not the owner): the slot is deleted as soon as its crew reads connected. Any other reason (`item_closed`, and any reason not in `_CLOSE_AT_ONCE_REASONS`) is closed only when a full slot-list read shows the slot neither running nor waiting on an approval and the peer's `GET .../work-item` says `status: done`, or the list does not hold the slot (`_slot_idle_and_done`); a check that does not pass counts as a failed close and backs off. The entry is the same `retired` history entry a retire leaves, so `close_pending`, the boot and patrol sweep, `holds_retired_slot` and `destroy` all apply, across a hub restart. A closed item still bound to its crew with no such entry (the hub stopped between the close and its retire, or that retire did not land) is found by the same sweep, which records the retire itself with reason `item_closed` (`remote_puller._retire_left_bound`) once the item closed before this hub process started (`state.start_time`) or at least `LEFT_BOUND_GRACE_SECS` (600 s) ago, so a close this process made recently is left to its own step; the slot then closes as any `item_closed` entry does, its `trust: false` PATCH first, started as soon as that retire lands. This also reaches an item closed while the switch was off, or before closes recorded a retire. It records that retire only while the item's crew reads connected (`remote_ingest._crew_state`, checked just before the retire is written), so the close can follow at once: an item of a crew that is down stays as it was until the crew is back, and one whose crew was removed from this hub (no tunnel, so no status) stays as it was for good, with no retired entry and no `close_pending` on its row, as before. One try per slot an hour, kept apart from the close's own retries: a retire the store refuses (`retired_history_full`, for one) or that the sweep's time limit cuts off is tried again an hour later, not on each sweep, and a second sweep meanwhile leaves it to the first. That hour is in memory (`_LEFT_BOUND_DUE`): each sweep drops the entries whose hour has passed. Known limit: the grace is an age, not a handshake, so a close step stalled past it, or one whose own retire did not land, loses its `owner_closed` reason to the sweep's `item_closed`. A wake-turn close writes a `denied` audit row for `item_close` (the gate's own refusal); the close itself is `ok`.

The read row of an item with retired bindings adds `redispatch_due` (open and unbound), `retired_crews` and `close_pending` (its retired slots not yet closed), compact rows included. The redispatch is the conductor's own `session_create(work_item=)`, so it needs a turn the owner sent, as every crew create does: a patrol wake shows `redispatch_due` and cannot place. Placement skips every crew in `retired_crews`, and its reply carries `previous_branch`, the retired worker's last pushed branch, for the seed; the conductor names a new branch, so two workers never push to one. The peer half (replacing a closed worker on the same crew, removing an empty `hub:` mailbox list) is wave 8b.

## The desktop agent's session tools

The desktop agent's chat has three tools of its own that read the owner's sessions
and bring one up: `sessions_overview`, `sessions_find` and `open_in_app`, on
`kirocrew-core`, not `kirocrew-dashboard` (computer-use.md, "Sessions and places in
Kiro Crew"). They are not session-control verbs. `agent.session_control` does not gate
them and `authorize_target` does not judge them, because nothing they do reaches into a
session: they read the owner's sidebar list (less app-scoped, incognito and temporary
sessions, sessions bound to a crew member's private store, and the desktop agent's own
chats), its cached summaries and the dashboard's content search over those sessions,
and `open_in_app` brings the main window forward on one of them as a click in the
sidebar does. They never send to, steer, stop, close, rename or change a session. Only
a desktop agent chat lists them (`desktop_tools` in the session tool policy), and each
route refuses any other caller with 403 `not_desktop_agent`. That chat keeps the session
tools every chat has, which find a closed chat. The desktop agent acts on
no session; the verbs above, under their own gates, stay the only way one session acts
on another.

## Configuration

`agent.session_manager_chain` (bool, default **false**) lets a fenced caller reach
the whole manager line under it and hands a closed manager's sessions up; see
"Handoff" under Authorization. A missing, malformed or unreadable value leaves it off.

`agent.session_control` (bool, default **true**). The grant that decides who may
reach a peer session is the **agent config**, not this switch: the five tools come
from the `kirocrew-dashboard` MCP server, so an agent whose spec does not mount it
never has them — the same rule as every other MCP server. A second default-off
gate on top of that only made the capability unreachable for an agent that had
already been given it deliberately, and `_install_conductor_agent()` shipping that
mount is what an explicit grant looks like.

What the switch is still for is a single withdrawal: an operator who wants the
capability gone from every agent at once, without editing each spec. So the
direction that must keep working is an explicit `false`, and `_safe_bool` is what
keeps a quoted `"false"` from loading as enabled — `bool("false")` is `True`, so a
plain coercion would give a user who wrote it in an editor that quotes values the
opposite of what they read.

Settings > Developer > Feature Previews > Session control
(`SessionControlSection.tsx`) is the dashboard's write path: the key is a `bool`
in `_EDITABLE_CONFIG`, so the owner-only `PATCH /api/config/kirocrew` writes it,
and `session_control_enabled()` reads config on every call, so a change reaches
running sessions on their next call. A change card that turns it on is a `widen`
(`_SETTING_ORDER`).

A config read that RAISES still resolves to disabled rather than to the default.
That is deliberately not symmetric with the absent case: an unreadable config is a
transient fault the operator can diagnose from the log line, and refusing during it
costs a retry, while assuming the default during it would let unrelated corruption
decide an authorization question.

One consequence worth stating, because it is what the default-off gate was
protecting: the same server carries the `chat_folder_*` tools, so an agent assigned
it for folder organization has the session verbs too. Whether they prompt depends on
that agent's `allowedTools` — naming individual tools leaves the session verbs to
`hooks.on_tool_call`, while naming the whole server auto-approves them, because
`_mcp_pattern` maps a bare `@server` entry to a one-level glob and
`is_tool_in_allowlist` checks `@server` before `@server/<tool>`. The shipped
conductor is in the second class for the verbs in `_CONDUCTOR_DASHBOARD_GRANTS`
(`agent_parts/spec_grants.py`: the folder tools, `session_create`, `session_read_message` and
`session_status`), which is its stated operating model: its patrol
loop runs with nobody at the keyboard and must not block on an approval no one is
there to give. An operator who wants folder tools without session control names the
folder tools individually.

The chat routes check the switch for a script cron as well. While it is off, the
gateway refuses a caller that presents a `cron:` session key on
`POST /api/chat/slots`, `POST /api/chat` and `POST /api/chat/mode` with
`session_control_disabled`. These are the three routes
`ScriptContext.open_session`, `ScriptContext.send_to_session` and
`ScriptContext.set_session_mode` call. The check is `_cron_session_control_refusal`
in `private_chat_route_refusal`, the gate every internal chat-route call passes
after the internal secret validates, and it answers with the same 403 body the
session-control routes send. The same three routes apply this module's creator
fence to a `cron:` caller: `cron_creator_admission` in the chat handlers refuses a
key whose slot was not created by that `cron:` key with 403 `not_creator`, the
code `authorize_target` answers. A live slot is judged on its `_created_by`
through `_created_by_other`. A key with no live slot is judged on the
`created_by` its persisted metadata line records, so a cron cannot mint a
closed session's key as its own, and a key with neither a slot nor a transcript
is left to mint as the cron's own on the two routes that mint; the mode route
mints nothing and runs the fence on the live slot it resolved. The mode route
adds one rule of its own, `cron_mode_refusal`: a `cron:` caller sets `trust` or
`trust_reads` on the one slot it names, and every other mode, `yolo` and
`normal` included, answers 403 `mode_not_allowed` before governance or the
safety override is consulted, while an unnamed slot answers 400 `slot_required`
rather than the owner's all-slots grant. `_cron_session_control_refusal` and
`cron_creator_admission` are mirrors of this module's cron gate, the switch gate
and the `_created_by_other` fence, not a second rule: a change to how this
module gates a cron must change those helpers with it. All three checks key on
the key the caller presents, so they are a courtesy for `ScriptContext` callers
and do not stop a holder of the internal secret. Each refusal is audited through
one shared write, `_audit_cron_chat_denial`, as a `chat.control` denial. Owner
and member callers are unaffected and keep their own gates. The folder routes
are not gated, because folders are not session control.

A slot a `cron:` caller opens on either route is labelled cron-created:
`cron_slot_creator` reads the attested key off the scope the gate resolved, and
the slot is minted with `origin` `CRON` and `_created_by` set to that
`cron:<job id>` key. It is not counted as a user-created session, the
`slots:user` scope does not expose it, and the owner sees it in the sidebar as
any cron tab. The seeded first message is still queued as a user-role turn, a
trade-off the PR that added these methods records, but it is not a person's
turn: `chat_send` reads the same attested key into `_person_send` (session.md,
"A script cron's send is not a person's either"). A slot that already exists
under the name a cron sends is never re-labelled.

`agent.member_dispatch` (bool, default **true**). The operator ceiling on the
member switch bypass described under "Member callers". At its default a member DM
caller bypasses `agent.session_control` — the zero-configuration contract, and
today's behaviour, so installing this key changes nothing until it is set. Set it
`false` and a member caller stops bypassing: it falls back under
`agent.session_control` like any ordinary caller, which lets an operator who
withdrew session control keep member DM threads chat-only without disabling the
member. The same ceiling gates the owner's Conductor bypass ("The owner's
Conductor" above). Read at the switch gate via `member_dispatch_enabled()`, and **fails
closed** everywhere it can go wrong. (1) An unreadable config withdraws the member
bypass (`member_dispatch_enabled()` returns false on a raising read). (2) A config
that loads but *discarded the `agent` section* (or the whole file) also withdraws
it: `load()` does not raise on a malformed section — it drops the section and
falls back to the permissive `member_dispatch=True` default, recording the loss in
`degraded_sections`, so `member_dispatch_enabled()` returns false when
`degraded_sections` names `agent` or the whole-config marker `*`, the same
"could not read it" vs "was never set" distinction `tailnet_identity_unknown` and
the publish gate draw. (3) At load time a *missing* key defaults to true (today's
behaviour) while any *present but malformed* value — including a quoted `"false"`,
a routine operator quoting mistake — coerces to false BEFORE schema validation, so
a botched opt-out withdraws the bypass rather than silently leaving it on. This is
a config-level ceiling, not an enterprise `SCOPE_CATALOG` scope: `session_control`
itself is a plain `agent.*` bool with no catalog entry, and a scope would need a
new governance enforcement seam rather than a data-only append, so it is left to a
follow-up.

`agent.peer_steer_loss_recovery` (bool, default **false**). Whether a peer's steer
may cut into a turn on a harness whose `steer_needs_loss_recovery` is true; the
`steer: true` paragraph above says what changes when it does. `steer_into_running_turn`
reads it from the config watcher's snapshot (`config.live.snapshot()`), never from
disk, because the read runs on the event loop and before the steer registers. A
change applies once the watcher has reloaded the file, without a restart; with no
snapshot yet the steer is refused as with the key off. A composer steer, or a steer
into kiro-cli or KAS, never reads the key at admission. The hard stop reads the same
snapshot to decide its steer notice, so while the key is on that notice reaches a
peer's kiro-cli or KAS steer too.

## Module layout

`kiro_crew.dashboard.session_control` stays the only import path and the only patch
seam for every verb: `src/kiro_crew/dashboard/session_control.py` is a mirrored facade
(`kiro_crew._facade_mirror`) over the owner package
`src/kiro_crew/dashboard/session_control_parts/`, one responsibility per module. A patch of
`session_control.<name>` lands in every owner that binds the name, so a test patches the
facade, never one owner; `test_facade_mirror_guards.py` holds the family to that contract
and `test_session_control_parts_contract.py` to the rest of this layout. Every owner logs
under the logger name `kiro_crew.dashboard.session_control`. New code for a responsibility
goes to its owner, and the owners import each other lowest layer first, in this order:

- `src/kiro_crew/dashboard/session_control_parts/caller_access.py`: who is calling, the
  enablement gates, the member, cron and delegation ownership fences, and the audit record
  every verb writes.
- `src/kiro_crew/dashboard/session_control_parts/delivery_containment.py`: the
  channel-mirror probes, the containment stamps a queued entry carries, the drop and
  discard notices, and the audience-admission record.
- `src/kiro_crew/dashboard/session_control_parts/slack_owner_dm_clause.py`: the owner-DM
  predicate's Slack clause, the gateway's mark on a thread it opened in the owner's DM.
- `src/kiro_crew/dashboard/session_control_parts/target_authorization.py`: the owner-DM
  judgement, a creator's eligibility, slot resolution, the refusal factories and
  `authorize_target`.
- `src/kiro_crew/dashboard/session_control_parts/turn_control.py`: stop, retry, continue,
  end a wait, reload and close.
- `src/kiro_crew/dashboard/session_control_parts/model_switch.py`: `session_set_model` and
  the deferred model pick.
- `src/kiro_crew/dashboard/session_control_parts/session_titles.py`: title cleaning,
  `session_rename`, `session_generate_title`, `session_set_color`, and
  `authorize_created_target`, the gate `session_set_color` and `session_set_note` share.
- `src/kiro_crew/dashboard/session_control_parts/crew_filing.py`: the conductor mode filing
  rule `session_create` and `session_fork` share: whether the caller is in a turned-on
  conductor mode tree, and the `folder_ignored` / `crew_mode` reply keys.
- `src/kiro_crew/dashboard/session_control_parts/session_create.py`: `session_create`.
- `src/kiro_crew/dashboard/session_control_parts/spawn_edge.py`: the spawn record a
  created or forked child gets (`_record_spawn`, `session/spawned` on the creator's log).
- `src/kiro_crew/dashboard/session_control_parts/session_create_pins.py`: the model-pin
  checks `session_create` runs: the refusal of an explicit pin, and whether an inherited
  pin can follow the child onto its harness.
- `src/kiro_crew/dashboard/session_control_parts/worker_skills.py`: the create route's
  check of a worker's trigger list (`skills`).
- `src/kiro_crew/fabric_worker_mcp_servers.py`: the create
  route's check of a worker's MCP servers (`mcp_servers`).
- `src/kiro_crew/dashboard/session_control_parts/session_tree.py`: `session_fork`,
  `session_adopt` and `session_release`, the tree-mutation lock and append fence, and
  the transcript notice adopt, release and handoff write.
- `src/kiro_crew/dashboard/session_control_parts/session_handoff.py`: `session_handoff`
  and the hand-back when a manager closes.
- `src/kiro_crew/dashboard/session_control_parts/session_messaging.py`: `session_send` and
  `session_broadcast`, the provenance envelope, and the steer deliveries a cancelled
  sender leaves behind.
- `src/kiro_crew/dashboard/session_activity.py`: the one in-memory snapshot of a
  live session's model turn, sub-agents, workflow, synthesis, preparation,
  compaction and automation; session-control, the work ledger and the Crew panel
  read it instead of treating `slot.running` as the whole session.
- `src/kiro_crew/dashboard/session_control_parts/session_status.py`: the read verbs: the
  status roster of the sessions a caller created, a target's transcript tail and its
  cached summary, and their limits.
- `src/kiro_crew/dashboard/session_control_parts/session_revive.py`: listing the revivable
  history and `session_revive`.

The facade itself holds no verb: its docstring, its logger and the mirror.

The `crew=` half of five verbs sits outside the facade: `src/kiro_crew/dashboard/handlers/remote_dispatch_routes.py` (the gateway checks and peer calls), `src/kiro_crew/mcp_session_crew.py` (the tool bodies and the schema overlay) and `src/kiro_crew/remote_dispatch.py` (the switch).

## What is deliberately not here

- **No delivery to a target outside the addressable set.** `session_send` writes
  into another session's conversation, but only one the same `authorize_target`
  guard admits: a channel-linked, channel-mirrored, incognito,
  app-scoped, unattended or cross-workspace target is refused, so the verb cannot
  reach a conversation other people are party to. That holds for a steer too: the
  mode changes when the message runs, never who may send it.
- **No cross-workspace or cross-machine reach.** The boundary is one gateway's
  live sessions in one workspace.
- **No waking closed sessions.** See above.
- **No writes on the read path.** `session_read_message` never changes the
  target's state, so a poll loop cannot perturb what it is measuring.

### Ordinary Codex dashboard grants

An ordinary agent that explicitly grants `@kirocrew-dashboard` receives the
managed dashboard mount on both create and resume through the Codex mirror.
The grant, disabled-server and per-tool restrictions remain authoritative; a
spec-supplied command is replaced before session identity is attached. Broker
mounts preserve verified per-call identity and are required for host API access
inside enforced sandboxes. Session ownership, workspace and private-session
rules remain enforced by the existing session-control handlers.
