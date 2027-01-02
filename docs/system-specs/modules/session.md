# Session Manager Module

## Overview

Maps thread keys to LLMProvider instances (`session.py`). Each thread gets
its own kiro-cli session with idle expiry, context compaction, circuit
breaker, per-session semaphore, and persistent background session.

Chat sessions are served from the warm pool when eligible (default pool
agent, default cwd, no resume mapping); otherwise they cold-start on first
message via `get_or_create()`. A claim discards a pooled process it cannot hand
over (`_drain_and_claim`): one that authenticated as the previous account, one
past its TTL, a dead one, and one started before a request was refused for a
changed tools list (`kiro_cli.spawned_before_tools_list_refusal`), because that
process read its Tool Search never-defer list before the refusal was known and
may still defer Kiro Crew's own tools ([mcp](../../architecture/mcp.md#what-belongs-in-kirocrew-core-and-what-does-not)).
While KAS orchestrator memory is enabled, KAS sessions bypass the pool because
their requested memory mode is fixed when the engine session is created.

Successful native ACP resume suppresses replay from both disk and the
dashboard's live slot window. The runner honors the actual provider client's
resumed state as well as the SessionManager result. A real cold start uses the
canonical merged replay; an explicit reset suppresses that replay instead of
silently reloading a fallback. The current request is delivered once and is not
replayed as historical input. This includes cron, recovery and user-replay
injections; queue drain supplies the exact appended row to the runner.

`running` gates turn admission and destructive history edits; `turn_running`
reports execution. `running` also reads `_turn_admission_reserved`, which the
dashboard send handler sets for a person's own send between admitting the row
and publishing `slot.task`, the window that holds the automatic Slack link
(`chat_slack.maybe_auto_link_slack`, at most `AUTO_LINK_HOLD_SECS`), so a second
send arriving in that window takes the queue path instead of dispatching a
second turn; the handler's busy branch reads the same flag, and a `finally`
clears it on every path out of the window. The slots projection reads that same
`running` (`slot_projection.turn_in_flight`, which adds the linked session's
turn lease) for the row's `running` and `interrupted`, so the trailing user row
of a reserved first turn is a turn on its way, not one a restart cut off, and the
row never reads "Turn interrupted" across the hold; the bulk Resume's candidate
set (`chat_resume_all.collect_interrupted_idle`) reads the same predicate, so
the banner's count and the server's total agree. Because a frame pushed inside
either reserved window (the fair-admission await, the link hold) reads the slot
as running, each window's `finally` also pushes a slots frame, so a refusal, a
Stop or a close that leaves the window with no task does not leave that frame
as the last one. With Shared Crew admission on, the
busy branch and the subagent hold accept the queued message as parked work before
it enters the queue, so it is bounded and charged to its sender, and a send whose
`Idempotency-Key` was already accepted is answered from its record before any
branch writes a row ([shared-crew.md](shared-crew.md) section 4). A Stop pressed in that window has no
task to cancel, so the handler reads `_stop_generation` across the hold and does
not dispatch the stopped turn; a send queued behind it in that window starts
then, as it would at the end of a stopped turn. `test_slot_running_readers.py::test_running_and_turn_running_slot_readers_are_enumerated`
walks every dashboard symbol and pins each direct or shared-helper reader by
`(module, symbol)` to the predicate it uses; the same census enumerates every
non-null `slot.task` publisher so a new unguarded admission site fails the test.

Continue's guard (`_has_conversation`, whose rows rule is
`state_parts/transcript_rows.holds_conversation`) takes as the conversation's floor a
user or assistant row, or an `inject` row that opened a turn of its own
(`TURN_OPENING_INJECT_KINDS`: a webhook's message, a cron delivery, a heartbeat), so a
chat a webhook opened goes on after a restart cut its first turn. A `recovery` or
`user_replay` row alone is no floor. The guard also counts a window that holds
tool rows but no floor when rows older than the window exist (`_disk_older_count`
or `_disk_older_durable_count`, read after the window so a lazy window has loaded
them). A turn of 499 or more tool rows pushes its own request out of the 500-row
window, and `is_turn_interrupted` still reads a trailing error row there as an
interruption, so the bulk Resume offers the chat. An error row or notices alone
over older rows stay refused with `slot_empty`. `continue_slot_turn` applies the
same guard and reads that request from the saved rows off the loop
(`archived_prefix.continued_request_marks`), only for its Dashboard-card mark and for
whether its turn took no chat mode, which the continuation keeps, and for whether it is
an app's (`crew_api_app_turn.app_request_replay_refused`), which refuses the Continue
(`archived_prefix.RequestMarks`). The request is the prompt that
opened the turn (`archived_prefix.is_opener_row`): a steer (`meta.steer`) belongs to
the turn it went into, and neither it nor a sub-agent completion stored under `user`
stands for the request. The older rows are read when the window holds no such prompt.
Window and older rows are read as one run, newest first, down to that prompt. A card's
mark on any prompt or steer in it counts. The newest row that says whether its run took
the chat's mode answers for the second, so a crew row (a loop's, a cron delivery's) that
says it did is not overridden by an older one; without any, the prompt's author does.
A tab with no archive is read a page at a time by the same rule
(`archived_prefix._live_marks_before`). In a chat where nobody has spoken yet, a webhook's
message (a cron delivery's, any such opener but a heartbeat's) is the request, and the
continuation has that turn's rights and no more
(`transcript_rows.unspoken_request_rows`): only the rows from that opener on are read, so
the message before it says nothing for it, a row that does not say its mode is taken as a
card's, and the entry carries no origin mark of the person who pressed Resume. The text is
the sender's, so under Shared Crew the press must not make it the owner's turn. For a tab
with an archive the order is each
file's live rows, then its archive, then the file before it. On a window with no
floor, a chat with no request at all (a heartbeat prompt opened the turn) is taken
as a card's, so the continuation never gets a person's authority the request may not
have had. When the read fails or an older-row count moved before the guard runs, the
window alone decides whether there is something to continue. The marks a read found
stand. A request that cannot be found takes both, except that a crew row that says its
run took the chat's mode still answers. It cannot be found when the read fails, when the
files keep changing, when it ends first (in a tab with no archive, more than
`PROMPT_ABOVE_SCAN_ROWS` rows up; else, no such prompt in the whole tab), when the
walk comes to a segment that is gone or shorter than it was written, and when a file of
the tab was deleted while the tab was open, even one written again since: it may have held
the request. The slot notes each file its rows were read from or saved to, with the
file's `created_at` (`_disk_tab_files`, `restored_rows.note_files`), so a rotation or
an append is no loss. A file that joined the tab later and went unread is known from the
delete itself (`ConversationLog.deleted_tab_files`), which is noted only while a slot of
the tab is open (`watch_tab`). No request is taken
from beyond such a gap: a window does not reach over one either
(`restored_rows.archive_gap`), and a short segment gives out none of its rows. The slot
row carries the guard's answer as `has_conversation`, which
`selectContinuable` takes when the rows the tab loaded hold no floor, and the bulk
Resume's notice gives `slot_empty` a sentence of its own.

A dashboard turn also says which Bot it runs as. Once `_turn_admit` has settled the
turn's execution (after the memory mode is tightened), it calls
`running_bot_turns.begin(turn, execution)`, and the `finally` of `_run_chat` calls
`running_bot_turns.end(turn)` as its first statement, so every way out of an
admitted turn clears the note. Neither call raises. `GET /v1/crew/bots` reads the
table to report a Bot `busy`
([learn-cron-dashboard.md](learn-cron-dashboard.md)).

Continue and Project requests retain the slot object they originally authorized.
They reject a same-name replacement after lock acquisition and each pre-commit
suspension: Continue's child probe, and Project's body read, workspace validation
and recent-project save. A refused save rolls back only its own project token
and cannot arm a deferred reset or eager spawn for the replacement.

Eager spawn loads its agent-binding configuration in a worker thread. A recorded
connected-computer chat never prewarms locally, even with developer mode or its
preview off; the first real turn reports the disabled placement (see
[providers](providers.md#connected-computers-behaviors)). Slot and
session state stay on the loop; existing binding and ownership checks before
allocation discard work superseded while configuration or resolution awaits.
Configuration migrations retain their fresh-document delta persistence and
writer-lock ordering, including when this speculative load is the first load.

A resume prefetch that takes 10 s or more (`_SLOW_RESUME_MS`) ends its
`Eager spawn: session ready ... (new=True resumed=True)` INFO line with
` steps=<step>:<ms>,...`: the provider's last start's phase map
(`LLMProvider.start_phases`, set by the kiro path's `_start_kiro_runtime`), the
same steps the `kirocrew.session.startup.duration` histogram files
([metrics](metrics.md)). A faster resume, a fresh start (it can be a warm-pool
claim, whose map is the pool fill's) and a provider that keeps no map log the
line without it.

The dashboard reads a live `slots` row's `running`, which `slot_projection.py`
projects from `turn_running`, and treats the first row reporting false as the
end of that slot's turn. `settleEndedActiveTurn` in
`website/src/store/chat/runState.ts` settles the active mirror; background rows
apply the same `_done`-equivalent settlement to the keyed run and cached
transcript before recording the turn as ended. That settlement, and the
stand-ins for a `_done` that never came (`settleStopNotRunning`, the
background idle branch of `syncSlotRunningFromServer`, and a `refreshSlot`
page that idles the open chat, for the calls made before its read), also
mark each tool call the turn left unreturned `turn_ended`, which reads
finished but not returned, so the call keeps the output it streamed and a
Stop still rejects it: only a user row clears the tool log, so a turn the
gateway starts with an `inject`, `subagent` or `nudge` row would otherwise
show that call running again. The slots row and terminal
`chat_done` carry the slot's monotonic `_turn_generation` as `turn` together
with the process-local `chunk_generation()` as `turn_gen`. While a turn is in
flight the row also carries `run_started_ts`, the epoch second
(`run_clock.wall_now()`, read with the `_run_started_at` stamp the run's final
`chat_done` measures `run_seconds` from), null while no turn is in flight or the
run has no stamp. While a turn task runs in the slot, the row also carries
`turn_started_ts`, the epoch second that turn started
(`_ChatSlot.turn_started_wall`): the start of the task holding the slot, or,
when that task is the previous turn's own retry (`_turn_lineage`), that turn's
start; the run's final `chat_done` still reports `run_seconds` for the whole
run. `turn_started_ts` is
null while no turn task runs in the slot: during a send's admission-only
reservation, and while the slot still holds a finished task. A slot-detail
history reply carries the `turn`/`turn_gen` pair when its `running` value
describes a numbered turn or an
ended turn. During the send handler's admission-only reservation, `running` is
true before a numbered turn exists, so slot detail omits both fields and the
dashboard's identity-less compatibility rule trusts `running` without pairing it
with the preceding turn. The dashboard remembers the newest ended pair per slot,
ignores a late duplicate `_done`, and refuses to let a stale history reply
restore `running: true` for an ended turn. A slot switch whose read a later
switch superseded applies nothing, so its page cannot finalize the turn that
followed it. The one `chat_done` sent mid-turn, the
deferred `/compact` acknowledgement, omits the pair (`ends_turn=False`), because
the same turn keeps streaming after it. So a turn writer clears `slot.task` only
after the turn's last content frame is out, hands off to a successor (queued turn
or synthesis) without a `push_slots_update()` observing the gap, and lets
nothing but the terminal `chat_done` follow the idle push. `_finish_queue_cycle`
in `chat_turn/queue_cycle.py` is the ordinary terminal step (content, `done`, clear, push,
one `chat_done`), pinned by `test_finish_queue_cycle_terminal_order.py`.

## Dashboard app launch intents

The App SDK's `slotKey` selects an existing dashboard slot through ordinary
activation on both cold entry and navigation within an already-mounted chat.
The session controller claims the target intent before URL synchronization and
releases its message only after a fulfilled `switchSlot`. Slow activation does
not expire a claimed message; failure shows the existing session-open error
with the unsent message available to copy and never sends to a fallback. A routed
chat waits for that exact target before using the message; an embedded chat never
consumes the dashboard intent.
`window.__mc_chat_launch` is claimed once: the session controller owns explicit
targets and fresh drafts; `ChatPage` owns untargeted automatic sends
(`useAppLaunchIntake`, `website/src/pages/chat/page/launchIntake.ts`). Unclaimed
intents expire after ten seconds. A newer intent supersedes a pending target
by ref identity, so its later completion cannot release the older message.
`autoSend: false` seeds
an unsent draft, appending to existing text when the target already has a draft.
Without a target, the existing new-session controller creates
one session and stages the draft before navigation, retaining it on creation
failure for retry. Agent selection applies to new sessions only. These options
do not attach app task metadata or change backend session authorization.
App auto-send uses only the supplied text, leaving staged files, pasted content,
knowledge and session references untouched. Existing composer sends and legacy
URL auto-send retain their prior behavior. Refused app turns and failed app
session creation keep their text in the page-level copyable error notice, not
an unrelated draft. Recovery adds no user row to a busy slot. That notice survives slot changes
but is not persisted across page unmounts. Creation failure does not re-arm a
new-session intent for the next manual send.

## Dashboard chat state

The split-session picker's recency tie-break and artifact companion selection
compare `last_activity_ts` as an instant, preserving sub-millisecond transcript
precision. Needs-input and running sessions retain their picker priority.
Missing or unparseable activity sorts last. Legacy naive timestamps resolve in
the viewer's timezone; a viewer in another zone cannot recover the writer's
timezone from this payload.

The dashboard holds every open session's chat state in one Redux slice, `chat`.
`website/src/store/chatSlice.ts` is its only `createSlice` call and the one path
consumers import it through: every action creator, thunk, selector, constant and
type resolves there, and every action type stays `chat/<name>`. The facade
composes owners under `website/src/store/chat/`, and the dependency runs one
way: no owner imports the facade, and no module in `website/src`,
`website/integration` or `website/capture` outside `website/src/store` imports
an owner (`website/src/store/chatSlice.ownership.test.ts`).

| Owner | What it owns for a slot |
|---|---|
| `website/src/store/chat/state.ts` | `ChatState`, its initial value, and the persisted `mc-activity-open:<slot>` key family |
| `website/src/store/chat/wire.ts` | the trust boundary: the `__proto__` / `constructor` / `prototype` key guards and the slot-detail read with its normalization |
| `website/src/store/chat/runState.ts` | the active-slot handover, running / stopping state, the turn-start epoch, and the navigation MRU. A reconnect warm promotes a background pane to streaming only when the server reports it running and no ordered per-slot frame raced the warm (the receipt tick, `runWarmSeq`, and the `enterActiveSlot` hand-back) |
| `website/src/store/chat/slotSwitch.ts` | `switchSlot`: the bounded slot-detail read, the atomic handover, the unwind when the target is gone, and the pane notice a failed gesture raises |
| `website/src/store/chat/slotRefresh.ts` | `refreshSlot` and `warmSlotCache`, the re-reads that do not switch. `warmSlotCache` and `hydrateSlotMessages` (a pane's first page and a wider page over a held window) drop the page's trailing `streaming` fold when the first row the pane holds past the page is a finalized segment that carries that text, so a reply segment read before its finalize is not shown beside its own segment |
| `website/src/store/chat/lifecycle.ts` | `createSlot`, `forkSlot`, `resumeFromHistory`, `fetchHistory` and `deleteHistorySession`, with the notices a failed attempt leaves |
| `website/src/store/chat/slotResidue.ts` | teardown of slots that left the authoritative list, and the one list of per-slot maps every teardown clears |
| `website/src/store/chat/activity.ts` | the activity panel and live tool log: the slot's tab and persisted open state, the inline tool-focus signal, the tool-call / approval / tool-result frames that fill the log, and `settleToolLogFromRows`, which `refreshSlot`, `switchSlot` and `warmSlotCache` run on each page they apply so a call whose newest row the page marks `done` reads returned (a `tool_result` frame is not replayed to a socket that missed it); an entry made after the read started is left to its own frames; and `settleUnreturnedToolCalls`, which every turn-end settlement in `runState.ts` runs so no call of an ended turn reads as running (`turn_ended`, read by the pill, the footer's stall notice and the status line) |
| `website/src/store/chat/composerCards.ts` | the cards above the composer, one per slot: the question card, follow-up suggestions and the folder suggestion |
| `website/src/store/chat/automations.ts` | monitor and goal-loop automations per slot, reconciled from the REST snapshots and upserted from live frames |
| `website/src/store/chat/workflows.ts` | live dynamic-workflow runs, their reconcile against the authoritative run list, and the sidebar's per-session activity selectors |
| `website/src/store/chat/selectors.ts` | slot-scoped reads, the composer's busy rule, the Continue predicate that mirrors `_has_conversation` in `dashboard/chat_handlers.py`, and the Resume predicate that mirrors `is_turn_interrupted` in `dashboard/state_parts/transcript_rows.py` |

The facade keeps three constructs that a read-only check reads from this file:
the live `chat_message` frame reducer with the question-retiring role set and the
chunk-gap marker (`test/test_slot_needs_input_status.py` and the i18n ledger),
`deleteSlot` with the one `dispatch(switchSlot(` site the call-site oracle counts
here, and `loadOlderMessages` with the slot capture `chatPins.test.tsx` reads.
`requestStop` stays too, because it dispatches this slice's own actions. The
transcript-window and
history-cache owners are listed in
[history](history.md#the-dashboard-transcript-window-frontend); Side Chat,
sub-agent and MCP App state in [side](side.md), [subagent](subagent.md) and
[mcp-apps](mcp-apps.md).

## Return-triggered warm task brief

The owner-only `slot_focused` WebSocket frame also drives the warm task brief.
The gateway keeps, in memory and bounded, when each thread was last on screen
in any owner view: an owner frame naming it, an owner frame leaving it, and the
close of an owner socket showing it all stamp that time. An owner frame naming
a Bot thread is a possible return only when no owner view already shows it, so
watching a thread, a re-sent frame, and a second window never qualify. Time
away runs from the latest of the last-on-screen time, the owner's last genuine
(non-injected) user message, and the last brief claim row; the two durable
times are read from the transcript off the event loop, naive rows from older
builds as local time. With no on-screen record (after a restart) only the
durable times count. The frame a socket sends on connect carries `announce:
true`; an announce for a thread with no on-screen record marks it seen now and
never qualifies, so the reconnect wave after a restart cannot fire a burst. A
return qualifies after at least `dashboard.warm_task_brief_away_minutes` away
(default 30, bounds 30-1440; the floor is the RFC's accepted 30-minute
minimum), read on each return from the live config watcher's in-memory
snapshot (no snapshot reads as 30), so a change applies from the next return;
a thread with no time at all never does. Null frames, socket cleanup and
elapsed time alone never start work. The open-task check reads the small
session and work ledgers before the history, and a too-recent result's away
anchor is cached in memory, compared against the away time in force on each
frame, so repeated focus frames stay cheap. The brief's original request is the
newest genuine user request at or before the task's durable start (its open work
items' first creation, else the conductor record's, else the session's), else the
newest genuine request. The history read is the live chain; only for that
request, the owner's last message time and the owner's newest genuine message
(the goal line's answer after the two ledger goals) is the chain read again with each
member's size-rotated archive head first
(`derive_messages_chained_full_with_keys`), when no live genuine request is
at or before the start (none at all, for a task with no start) and the transcript
has archived rows (`archived_prefix.count` is not 0), or when a later chain member
rotated (`chain_mid_rotation`). An archive
that cannot be read leaves the live rows' answer. A return while the thread runs a turn
waits for the turn to end, up to 30 minutes, while the owner keeps the thread
on screen. Each skip logs one debug line with the thread key and a fixed reason.
`dashboard.warm_task_brief` (default off) turns the brief on or off: off, a return that
would qualify schedules nothing (skip reason
`turned_off`), while the on-screen stamps and the leave rule still run. Each
such return reads it from the live config watcher's in-memory snapshot, never
from `config.json` on the loop (no snapshot reads as on), so it takes effect on
the next one; a brief already being prepared when it flips still finishes.

A conductor mode root (a root chat running a conductor) is eligible on the same
rules as a Bot thread, trigger included: a switch to another chat, from the
sidebar or to another split-view pane, leaves it as a page hide does, because
the owner's attention left it. Off the chat routes (Settings and every other
page) the dashboard reports a conductor mode root as no chat, though `activeSlot`
keeps it, and re-announces it when a route change enters or leaves the chat
routes, so a reveal on Settings is not a return. Its workers and other chats
are not eligible; a plain chat never gets a brief. Any thread that owns a work ledger (a conductor
record or work items), whatever its slot mode, gets the conductor prompt,
which asks which work items finished, which wait on the owner, and which
still run.

A qualifying return writes a hidden durable fingerprint claim. The claim also
stores a ledger digest: a hash of the whole conductor record, every work item
record and the session ledger, as stored, minus only fields a read derives from
the clock or other fields (stale, orphaned, unpatrolled, pending_overdue,
report_undelivered, acceptance_concrete, read_at). Any write changes it, a new
stored field counts by default, and time passing alone does not. With no earlier
claim, or when the previous claim's brief failed or was dropped, there is no
digest to match. The
fingerprint covers the original genuine user request, conversation task rows,
session ledger, and work ledger. There is no separate opener message. When
nothing changed since the previous brief and nothing waits on the owner (the
"Waiting on you" list, `member_waiting.waiting_items`, is empty: no unanswered
`[OPTIONS: ...]` reply, question card or change card; no open work item with
status `question` or `blocked`; the ledger digest matches the one the previous
brief's claim row stored; and no visible assistant row came after the away
anchor), the
brief is one fixed line ("Nothing new since HH:MM.", with the date when it is
not today), posted as a plain message without a card or status chip, and no
model call is made. The line claims nothing about what waits:
a question asked in prose before the owner left is the message right above it.
Otherwise the gateway writes the welcome itself (`warm_task_brief_welcome.py`,
RFC section 3.11); no model writes any of it and no background model call is
made. Before the first GitHub read the slot's `preparing` flag goes up, so a
pending reply bubble shows the caption in the place the welcome lands, in both
the conductor mode chat and the Bot pane (`PreparingReplyBubble`); the finished
message posts while the flag is still up and replaces it in place. The caption
is built (`warm_task_brief_checking.py`) from what the welcome is about to read:
the non-zero counts of pull requests it will read on GitHub, its work items
(open ones, plus any that closed while the owner was away) and running worker
chats, then the goal, redacted and cut to 60 characters at a boundary the
shared grapheme check accepts, which also keeps the two consonants a virama
joins together (a vowel sign, a conjunct, a flag or a ZWJ emoji is kept whole or left
out) ("Checking 2 PRs on GitHub, 3 tasks for “…”."), or the goal alone when
every count is zero. The
slots frame sends it as `preparing_text` with the language it is written in,
`preparing_lang`; a client shows it only when that is its UI language, and its
own translated "Preparing your catch-up…" otherwise. The claim and every
staleness check use the first read's fingerprint; what the welcome says comes
from the re-read made once the claim is on disk. After the GitHub reads the
gateway reads again and renders that read with the same clock; when the text
differs (a ledger write, an answered card, a worker's turn ending) it reads and
renders again, at most three renders, then posts the newest.

**Live reads.** The gateway reads from GitHub only each open item's own ledger
PR: the open asks' items first, then every other open item, at most five
(`MAX_LIVE_PRS`). A PR URL in an item's text is never read, since the welcome
shows PR state only on that item's own line. A bare
`#N` is never resolved to a repository, so it is not read. Each answer is cached
in process for 15 minutes, and one welcome spends at most 10 seconds on live
reads (`LIVE_READ_TOTAL_SECS`); a PR still being read at the limit is
`checked: false` with `not_checked_since`. Each good read is also recorded once
as `object/observed` (producer `warm_brief`) in the thread's own crew log unit,
which the `objects` slot fold keeps for the conductor mode Board (`pr_facts`).

**The four parts.** The welcome is short, plain markdown in the owner's
language: a set `dashboard.preferred_language`, which the conductor's replies
follow too (`warm_task_brief._preferred_language`; `zh-CN` is the Chinese row,
and a language with no row here gets English), else the script of their last
three genuine messages. The quiet line, the reply hint and the preparing caption
take the same language; a client shows that caption only when the language is
its own UI language. Cyrillic is read by its letters
(`warm_task_brief_inputs.language_of`): a letter only Ukrainian has
(`ґ є і ї`) picks Ukrainian; a letter neither Russian nor Ukrainian has
(Belarusian `ў`, Serbian `ј`), or a letter only Russian has (`ё ъ ы э`) beside
one only Ukrainian has, picks English; shared letters alone stay Russian. The
parts, in order:

1. **Goal**: the conductor's ledger goal, else the session ledger's goal, else
   the owner's newest genuine message.
2. **Needs you**: each open item the Board's own `awaits_person` test says waits
   on the owner (the conductor asked them about it and its `ask` record still
   stands), with its state, its PR state when read live, and "checked
   HH:MM"; under it that record (`work_ask_record`: why, each option with what
   it leads to, the pick with its reason), or, when the record holds only its
   `what`, one line pointing at the question by the time its record was written ("See the
   question at HH:MM."). Question cards and change cards follow with their
   option labels and a line saying why and what each leads to were not written;
   a reply's open `[OPTIONS:]` line is listed with "The choices are in the
   buttons below", unless an item's record already covers those labels. With
   nothing waiting it is one line, "Nothing needs you right now."
3. **Being done now**: one line per open item that has a worker or a report: its
   ledger status word, its PR state only when this welcome read it, and
   "checked HH:MM". An item whose worker names a person but that carries no
   current `ask` record (or whose event tail cannot be read) reads "main chat is on it" instead of a status
   word (`work_ledger_board.item_person_state`), never as waiting on the owner.
4. **Comes after**: open items not started yet, each labelled "plan".

Every ledger string is redacted whole before any cut (`redact_whole`, every scan
view), then collapsed, its control markers defanged, its links and addresses
made inert and its HTML escaped. A secret the scan of the exact posted text still
finds posts the quiet line instead. The row carries no `meta.brief`, so it draws
as an ordinary Bot message; the gateway appends main's copied `[OPTIONS:]` line,
which stays the click path. The result row stores `facts_digest`: a hash of the
welcome rendered again from the same reads with every read time emptied and a
fixed clock, so every input the renderer reads counts and time passing alone
does not. When it equals the
newest delivered welcome's and the thread said nothing since the away anchor,
the quiet line posts instead of the full welcome. Stored briefs from older builds
keep drawing as their card (`WarmBriefCard`). No user-facing word says
"conductor" (docs/decisions 2026-10-30). These generated rows are excluded from the
task fingerprint. A new user turn, slot replacement, reset, close, and a
finished task drop a stale result unposted. The owner leaving drops the brief
only before the indicator shows; after that, the result still posts as
ordinary history while the owner is away. Patrol turns, `[work-ledger wake]`
rows, and worker reports change the dedup fingerprint but do not make a
prepared result stale; a turn running at publication defers the result until
it ends. Only a live user row the person typed cancels a brief in preparation.
Repeated frames, reconnects and several windows share one in-flight task and
then the durable claim, so each task state gets at most one brief, and the
claim's time keeps a patrol-changed fingerprint from briefing again until
another 30 minutes pass without the owner typing. Rows from older builds with
`meta.kind` `warm_task_brief_preparing` (the retired opener) still render and
stay excluded like the other kinds.

## Implementation Boundaries

`SessionManager` remains the compatibility facade in `session.py`; callers keep
using its existing public, import, and monkeypatch seams. Mutable policy and
state are composed behind that facade:

- `session_allocation.py` — live registry, key folding, semaphore leases,
  cold-start allocation, claims, and companion runtimes. The class binds its
  largest member groups from the `session_allocation_parts/` owners:
  `get_or_create.py` (claiming the live session for a key, or cold-starting
  one), `scratch_ownership.py` (recording a key's scratch binding and the
  resume/mount ownership reads), `eviction.py` (ending a registered session a
  claim cannot hand out,
  `_evict_stale_session`) and `companions.py` (companion and run runtimes, the
  parent-sharing decision and the runtimes' process rows); `errors.py` holds
  the refusals the class and `get_or_create.py` raise. New claim or cold-start
  behaviour goes in `get_or_create.py`, new scratch-binding or ownership
  behaviour in `scratch_ownership.py`, new companion-runtime behaviour in
  `companions.py`. Each moved member's body is a function there whose first
  parameter is `self`, bound on the class by name, so every member stays an
  attribute of the one class. A bound member's `__qualname__` and `__module__`
  name its owner (nothing reads them; a coroutine or `Task` repr reads e.g.
  `get_or_create`), and its `self: SessionAllocationService` annotation is
  there so mypy checks the moved body: `SessionAllocationService` is imported
  for type checkers only, so `typing.get_type_hints` on a bound member needs
  it passed in (`localns`). A class an owner defines keeps
  `kiro_crew.session_allocation` as its `__module__`.
  `test/test_session_allocation_bindings.py` pins the member inventory, the
  binding and the reach. Every publication and removal of a key passes
  `advance_ownership_generation`, which is also where the registry the
  gateway's `DashboardState` holds marks a provider it just published
  (`kiro_crew.keepalive_route`): `/api/session-keepalive` reads that registry,
  so only such a provider's handle times calls on Kiro Crew's own servers, and a
  manager no `DashboardState` holds (`kirocrew run`, `kirocrew eval`) marks none
  ([acp-client](acp-client.md), "Per-call silence timer")
- `session_pool.py` — warm-provider spawn, inventory, claim, health, and discard
- `session_background.py` — persistent and multiplexed background runtimes
- `session_compaction.py` — context gates, compaction execution, verdicts,
  cooldowns, and guarded escalation
- `session_lifecycle.py` — refresh/reload, reset/remove/destroy/discard,
  identity retirement, stop, drain, and close ordering, composed from the
  `session_lifecycle_parts/` owners below
- `session_cleanup.py` — cleanup-task state, watchdog hooks, idle/RSS/stuck-turn
  policy, and process/filesystem sweeps; `SessionCleanup` binds members by name from
  `session_cleanup_sweeps.py` (the leftover sweeps), `session_cleanup_reconcile.py`
  (what a tick records about the runtimes it reconciles and reaps) and
  `session_cleanup_idle.py` (the idle sweep's policy)
- `session_idle_clock.py` — `last_activity`, the bounded clock the idle scan
  and its post-probe recheck read (see *Idle cleanup*); `session_cleanup.py`
  imports it as `_last_activity`. Also `SweepTally`, the sweep's one summary
  line: `session_parts/sweeps.py`'s `_expire_idle` creates it, the cleanup
  sweep records into it, and the caller writes it in a `finally` after the
  guards ran. It counts as expired only the resets that succeeded, names the candidates a guard kept, and names the key a raise or
  cancel stopped it at rather than calling that one kept

`SessionLifecycleService` is defined in `session_lifecycle.py`; its behaviour lives in
the `session_lifecycle_parts/` owner modules, one responsibility each. A member's body is
a module-level function there whose first parameter is `self` (annotated
`SessionLifecycleService` for type checkers only), and the class binds it by name under
one comment header per owner (`reset = _teardown.reset`, `staticmethod(...)` for a static
method), so `SessionManager`'s delegation and an instance patch of a member reach the same
function, and the service's state stays on the instance; each owner's docstring names the
instance fields its members write and read. A bound member's `__qualname__` and
`__module__` name its owner (nothing reads them); `_ReplayGap`, the one class an owner
defines, keeps `kiro_crew.session_lifecycle` as its `__module__`. Owners never import
`session_lifecycle.py` at run time and import only the owners listed before them in its
`_OWNERS`; the members log through the facade's `deps.logger` and the moved module helpers
under the `kiro_crew.session_lifecycle` logger. `session_lifecycle.py` keeps binding every
module-level name of the lifecycle service, with its explicit `__all__`, and a write
through it reaches every owner binding the same object (`kiro_crew._facade_mirror`); the
two drop counters the owners rebind at run time are served from their owner.
`test/test_session_lifecycle_bindings.py` pins the member inventory, the binding and the
reach.

| Lifecycle owner | Owns |
|---|---|
| `session_lifecycle_parts/stop_decline.py` | a Stop declined while the session's own compaction holds it: `compaction_in_flight`, `decline_stop`, the per-presser escalation markers and their bounds |
| `session_lifecycle_parts/parked_queue.py` | queued messages a stop or reset keeps for the key's successor: `force_stop_keeping_others`, `hand_queue_to_successor`, the bounded parked store (entries kept at a Stop's press park ahead of any parked during the stop), `adopt_parked_queue`, `allocation_identity` |
| `session_lifecycle_parts/parent_end.py` | ending a parent's sub-agent runs: the in-lock snapshot, the bounded shielded cancel, the teardown fence and the owes-child-work reads |
| `session_lifecycle_parts/teardown.py` | the per-key teardown verbs: `reset`, `remove`, `remove_if_unclaimed`, `destroy` / `destroy_if`, `discard_conversation` |
| `session_lifecycle_parts/identity_retirement.py` | account-identity retirement: `retire_kiro_identity_sessions`, `flag_identity_stamp_mismatches`, the read-only query for a holder whose stamp proves neither the live account nor another and the two idle-runtime reapers |
| `session_lifecycle_parts/turn_stop.py` | a key's turn across a Stop or a reset: Stop records, replay gaps, orphaned permits, `cancel_current` / `cancel_owned_turn`, `stop_turn` and the successor respawns |
| `session_lifecycle_parts/fleet.py` | every session at once: `refresh_defaults`, `reload_provider_factory`, `drain_active_turns`, `close_all`, `drain_all_providers` |

New lifecycle work goes to the owner whose row above names its responsibility, not to
`session_lifecycle.py`: the facade keeps only the owner protocols, the
`SessionLifecycleConstants` / `SessionLifecycleDeps` / `SessionLifecycleState`
dataclasses, `TornDown` and `_TeardownScope`, the class shell and its binding block. A new
`SessionLifecycleService` member's body goes to that owner, bound in the class under the
owner's header; a responsibility no row names gets a new `session_lifecycle_parts/`
module, appended to `_OWNERS` in import-layer order (an owner imports only the owners
listed before it).

`session.py` is itself composed from the `session_parts/` owner package. Each
`SessionManager` member's body is a function in the module that owns it, and the class
binds it by name (`m = _owner.m`, or `staticmethod(_owner.f)` for a static method), so
every member stays an attribute of the one class and its state stays on the instance.
Each state view (`_sessions`, `_lock`, `_pool_size`, ...) is a `StateProperty`, a typed
`property` its owner builds from the getter and setter. New work goes to the module that
owns its responsibility:

- `session_parts/policy.py` — the fixed limits, the session-key vocabulary, the
  compaction wait budget and damping thresholds, the background recycle thresholds and
  the model a new session falls back to
- `session_parts/provider_probes.py` — defensive reads of a provider's optional turn
  and identity probes
- `session_parts/record.py` — the `_Session` record, `FirstTurnState` and the temp
  files a queue entry owns
- `session_parts/state_views.py` — the manager's attribute views onto its
  collaborators' state
- `session_parts/claims.py` — registry reads, claims and leases, `get_or_create`, the
  per-key ending fence, turn admission, the circuit breaker, continuable and resumable
  conversations, and the message queue
- `session_parts/runtimes.py` — the background, warm-pool, companion and task-run
  runtimes
- `session_parts/turn_context.py` — context readings and compaction, the reinjection
  marker, and the history a turn still owes (with how each backend compacts)
- `session_parts/links.py` — Slack threads, outbound mirrors and the origin a session
  came from
- `session_parts/config_apply.py` — the live config apply, the published compaction
  threshold, the provider factory the gateway start hands over once its agent specs are
  settled (`install_provider_factory`; no session starts before it), and the cold-start
  queue widths
- `session_parts/teardown.py` — reset, retirement, destroy, discard, stop, cancel,
  drain and close through the lifecycle service
- `session_parts/sweeps.py` — the cleanup loop's wiring and watchdog hooks (with the
  process sweep architecture)

What stays in `session.py` is the wiring that reads the ACP layer: `__init__`,
`_allocation_deps`, `_lifecycle_deps`, the lazy ACP loaders and the members that call
them, because no module outside `acp/`, `providers/` and `agent_sdk/` may import that
layer (`scripts/check_agent_sdk_boundary.py`). So do the two members that name
`SessionManager` itself (`_resolve_agent_model` and its class-level cache), and the two
listener setters, whose bodies call the `session_map` functions of the same name that an
owner's own definition would shadow. Every owner
logs under `kiro_crew.session`, and `kiro_crew._facade_mirror` makes a patch through
`kiro_crew.session` reach every owner binding the name. A class that moved keeps
`kiro_crew.session` as its `__module__`; a bound member's `__module__` and
`__qualname__` name its owner, which nothing reads. `test/test_session_bindings.py`
pins the binding.

`POST /api/chat/slots` refuses to create a slot bound to a remote crew: a body
carrying `instance_id` or `adopt_remote_slot` is refused with
`400 remote_create_retired`. A session on a connected crew is created on that
crew and opened here through its window. A slot already on disk with
`executor: "remote"` still loads, as a read-only relay archive: a send, regenerate, rewind,
continue or checklist write, and a change of agent, model, effort or workspace, answer
`409 relay_archive_read_only` (`dashboard/relay_archive.py`). A cron run's transcript
(a sequence agent's `cron_<job id>_<agent>` or a stateless run's `cron_<job id>_<run id>`)
that the dashboard user reopens from History with no `linked_session_key` is read-only the
same way: the resume marks the slot `cron_run_read_only` (in memory, on the wire beside
`executor`), the same actions answer `409 cron_run_read_only`, the turn chokepoint refuses
any other start with its own notice row, and Resume all skips it.

A create body carrying `app_launch: <app>` is an app's page opening a person's chat
under that app's `permissions.chatLaunch`: right after the title check it is held to the
declaration (`dashboard/app_chat_launch.py`), and a key that took an app-owned or
non-chat slot, or a letter-case alias of a live slot, during the create's awaits is
refused again with no await before the mint.
Otherwise it is the same create. The rule:
[app-kit-platform §44](app-kit-platform.md#44-app-chat-launch-the-persons-chat-an-apps-page-opens-seam-level-10).

Cross-boundary calls that were observable on `SessionManager` route back through
the facade, and patchable module dependencies are resolved through injected
call-time functions. Persistence remains owned by the existing `SessionMap`
contract; this decomposition does not change its stored format.

The owner protocols and forwarding dependency adapters are transitional
compatibility boundaries, not extension points. New internal behavior belongs
on the service that owns its state; widen a protocol or adapter only when an
existing facade/import/monkeypatch seam requires it. Individual adapters may be
retired in follow-up changes after repository-wide callers and characterization
tests have moved off the corresponding legacy seam.

## Agent selection provenance

Each session owns one canonical `execution_context` in its ordinary metadata.
The frozen record binds `member_id` (or explicit Global/V1), `MemoryStoreRef`,
member/template namespace, provider template, privacy mode and app attribution.
A configured member has an immutable persisted ID independent of its editable
label. Templates, projects and display names cannot select member memory.
Discovery of a same-named member cannot reinterpret an existing template session.
Resolved dispatch bindings use the canonical `default` name for Global memory,
including when restored from a captured execution record. Equivalent aliases
therefore compare equally without changing the selected conversation identity.
A `template` record's provider template is dispatched exactly. A `member`
record runs the Bot conductor whenever the member's current `kiro_agent`
binding owns a Bot file, even when the record kept an older template; any
other member runs its recorded template
([crew-mode](crew-mode.md), `mate_worker.member_record_template`), and when a
new chat with that member would run another agent, the chat tells the user so
once per new agent (`dashboard/member_rebind_notice.py`).

Admission captures the record before asynchronous work and passes it directly to
provider allocation and prompt construction. Automatic selection publication
compares the captured record; an explicit concurrent choice wins over delayed
preparation. Rollback compares only the record this operation published, including
live restricted-session records. Slot/session locks, drained cancellation,
ordinary owner/app permissions and governance remain in force. A malformed or
missing member carrier reports memory unavailable and never chooses Global.
Existing ordinary V1 sessions retain their V1 behavior; old V2 grants are not
migrated or used as a second authority.

One record shape is backfilled instead of refused: a persistent session written
before the field existed (0.7.0.5), carrying `agent` and a `memory_store` that
names a declared V2 store but no `execution_context`. `read_session_execution`
derives the carrier from the store's `owner_member_id` only when that id names
exactly one configured member, that member resolves to the same store, and the
record's `agent` names that member by alias or id; it then writes the carrier
into the record with a compare-and-set against the exact legacy shape it read,
so every later read decodes it like any other session. The derived identity is
never vouched -- the store came from the session's own record -- so the session
stands where a member session stands after a restart. A record with no `agent`,
an `agent` naming anyone else, an explicit template pick, a store the
start-of-process migration could not attribute, a `member_id` marker, or a
restricted mode is left unchanged and still refused, and the refusal names the
remedy that works for that store: open a new chat with the same member (or
archive this one) when the store has an attributed owner, or the legacy store
repair `kirocrew doctor` names when the start-of-process migration could not
attribute it. A successful backfill logs one INFO line naming the session.

A persistent fork whose existing template carrier has an empty selection name
can be repaired during contextual agent binding when it stores a configured
member alias as the template id. Generic reads decode existing carriers without
repair. `resolve_session_agent_bindings` explicitly supplies its captured project
through `read_session_execution(repair_project=...)`. Binding resolution without
a project argument supplies explicit `None` and admits only an empty durable
scope. The active and durable project scopes must agree before discovery. Eager
spawn passes its captured project on both binding-resolution calls. The linked
parent must be readable, have no carrier, name the same agent, and not be
explicitly template-stamped. A name that also resolves to a
materialized template in the child's project scope is ambiguous and is left
unchanged. Event-loop reads defer repair to an off-loop reader, where template
discovery can inspect disk instead of treating a cache miss as absence.
Before a permanent repair, fresh strict reads of the user and recorded project
template directories must prove the name absent. A failed directory listing or
spec read/parse defers repair without changing the carrier; a later healthy read
retries. Existing discovery probes may exclude byte-proven AppleDouble sidecars
and plain Markdown documents; a filename prefix alone proves nothing.
The proof is local to the repair and cannot be replaced by resolver
warm-ups or a stale ready snapshot.
The member must resolve to the same V1 store the child already names;
restricted sessions and V2 stores are refused. The repair compares the child's
carrier, agent, parent link, privacy mode and raw project value before saving only the
corrected carrier, and reads back a concurrent winner. New forks preserve the
parent's `agent_kind` on the child so the selected namespace survives persistence.

Persistent sessions serialize this record in their existing owner metadata.
Incognito and Temporary sessions keep it in live session state only. Their
TRANSCRIPT is persisted like any other session's -- the user reopens an
incognito or temporary chat from History, before or after a restart -- and what
the mode withholds is everything derived FROM it: consolidation, lessons,
memory injection, the session summary, workflow and task snapshots. The
harness's OWN record of the session is deleted when the provider shuts down
(`AcpProvider.cleanup_session`): kiro-cli's `sessions/cli/<sid>.json` + `.jsonl`,
on the claude backend Claude Code's `projects/<project>/<sid>.jsonl`,
`<sid>/` and `file-history/<sid>/` (`agent_sdk/claude_transcripts.py`), or on the
codex backend every rollout file for the thread under `CODEX_HOME`
(`agent_sdk/codex_transcripts.py`). The
metadata line is the file's privacy contract, and both slot save and
turn-start binding treat it as a ratchet. When a writer tightens a line held by a
live slot, the slot follows that mode on the event loop and its restricted-key
marker is re-derived, so export, summary, memory injection, and learning gates
observe the same restriction. Transcript-derived durable and egress publication
then revalidates the chained live lines through `ConversationLog.publication_hold`.
Export and transfer pass the exact chain returned with their assembled rows, so
any membership change before publication is retryable. Export commits its
synchronous response under the hold, while transfer releases it immediately
before its awaited tunnel send. The network transmit is the accepted residual
window; no threading lock crosses an await. The binder folds a
carrier-less line's canonical
on-disk mode into a new execution before choosing its publication branch, so a
persistent same-key replacement takes the live-only restricted branch and cannot
write an owner store onto that line. When a live carrier already exists, the
turn-start read-back reads the metadata line off-loop, folds its mode into that
carrier, and republishes only the stricter carrier before memory context is built;
an unreadable line is a transient read failure, not a mode -- the fold is withheld
for that turn and the next turn's read-back tries again, since every mode the fold
publishes is a one-way ratchet no path can widen -- while an absent line adds no
mode.
The slot save likewise records the STRICTEST
mode it can see (the slot's own, or the live carrier's when the two disagree for
a moment), never a looser one. Incognito may read memory;
Temporary does not. Both refuse learned-memory writes. Children inherit the
strictest admitted mode, even after a parent closes; replacing a parent cannot
broaden their policy. If an existing persistent session becomes restricted, its
existing owner record atomically tightens only retention metadata, and restart
cannot recover a weaker mode. A new restricted session does not create a durable
owner record, and its metadata line names NO `memory_store`: with no carrier on
the line, a store name would read back as the legacy owner claim the identity
backfill refuses for a restricted mode, and the restart would refuse the chat.
Left out, the restart reads the session as unbound and the first turn re-selects
the member from `agent` under the retained mode -- the same live-only carrier the
session ran under before the restart. Because `agent` is a mutable alias, a DM
re-selection must prove the chat still runs as the member it ran before: a DM
slot KEY encodes the member's immutable id (the metadata line is agent-writable
and is never an identity source), so a DM re-selection whose resolved id differs
from that encoded id is refused -- the thread belongs to a specific member and
the alias now names another; the member's memory stays intact and a new
conversation binds it cleanly. `agent_kind` stays on the line: it is a
display fact, not an owner claim.

Tab close and idle archival snapshot the live restricted identity before yielding;
cleanup does not read durable session metadata. Tab close retires its nudge loop
before other asynchronous work. After the last consumer and provider stop, cleanup
releases only the captured identity, preserving any replacement session carrier.

**Conductor mode** has no field of its own. It is a chat on a conductor template
(`kiro_crew/crew_mode.py`): a chat is in conductor mode exactly when it is a root
session on a conductor template, in the `template` namespace. Every conductor is Crew
Mode: `crew_mode.conductor_agents` is the one set, every
shipped conductor (the conductor of conductor mode, team lead, pipeline, security and ledger
conductors) plus the configured `agent.crew_mode_agent` and `CONDUCTOR_ALIASES`. A
chat on the agent its own stamp names is conductor mode too (`crew_mode.runs_crew_mode`):
the stamp (`crew_mode_agent`, on the metadata line and the slot row) only marks the
chat as conductor mode until the migration moves it. `agent.crew_mode_agent` is the one
place that names the conductor; when it changes, or an update ships a new default,
`dashboard/crew_mode_migration.py` moves every conductor mode root onto it through
`switch_slot_agent` (busy roots at their next idle point), keeps the work ledger keyed
on the session, and writes one `crew_mode.migrate` audit line per move. The config
watcher starts the migration as a background task (`schedule_on_config_change`), off
the applier's 10 s bound, so a cancel never lands inside a switch; a cancel inside
the switch's reset still rolls the commit back. One migration runs at a time (a
lock). Every root not on the target is owed the move before any await, so a cancel
leaves the unvisited ones owed, and the 15 s loop re-runs the reconcile while the
recorded name is not yet the target. A reconcile runs only once the dashboard's
start-up restore has rebuilt the slot set and finished, and the session tree's
lineage is settled or the crew log is off (`_slots_restored`, `_lineage_ready`): over a
half-built set, or on a headless gateway that never began one, every root would be
trivially on the target and the name recorded against slots it never saw, and over an
unseeded tree the root rule falls back to the birth stamps, which an adopted worker
lacks, so it would be read as a root and moved. Refusals that clear on their own
(`turn_in_flight`, `slot_subagents_running`, `background_jobs_running`: the move's
reset would stop a KAS background job the root still runs, `session_rebound`,
`history_unavailable`, and `crew_mode_locked`: the configured name moved on mid-pass)
are retried at the next idle point; any other refusal is audited, named in one
dashboard notice and not retried by the loop (a config change or restart tries
again). A pass that sees the configured name change stops there, leaving the rest
for the task that owns the new name, so no false notice is posted. A name found
unusable is re-checked on every idle-loop tick, so a
template installed later is picked up without a config edit; each check refreshes
the agent snapshot once before refusing, so a template written by hand or by
kiro-cli counts too. The recorded name
advances only when every live root is on the target. A configured name that is not an agent template that resolves in the
`template` namespace (a typo, or a name that is only a Bot's; a Bot sharing an
installed template's name does not make the template unusable) moves nothing: it is logged as an error, named in one notice, and
`crew_mode.crew_mode_agent()` keeps answering the conductor last applied, so new
conductor mode chats still turn on. The error, its `crew_mode.migrate` audit line and
the notice go out once while the same name stays unusable, not on each idle-loop re-check
(`crew_mode_migration._reported_unusable`), the shipped default included: with no
conductor applied yet it is its own fallback, so `crew_mode.set_unusable` records
nothing for it. A migration move counts no `turned_on`. The start pass
learns closed roots from saved metadata (`crew_mode_migration.learn_closed_roots`,
`crew_mode.note_roots`), off the boot path, and pushes a slot frame when a newly
learned root holds a live slot, so a worker whose root's tab was closed before this
process ran stays out of the session list by the persisted lineage. The start pass
writes no stamp: a conductor root from before conductor mode had a switch is a conductor mode chat by
its template alone, and the stamp means the chat TURNED conductor mode on, which is what
gates the folder rule, so backfilling it would take an old chat's folders away on a
restart; the migration's own move keeps an empty stamp empty for the same reason, so a
root it moved onto a conductor the config later stops naming is an ordinary chat again
(nothing hidden, nothing lost: the person can switch it). History and the session
search still list a conductor mode root's dispatched sessions. A remote peer's `crew_root` and `crew_mode_root` stamps survive the peer
row allowlist (`crew_mode_root` only as a real `true`). Once the root has a user message (in its window, in rows trimmed to disk, or in its
transcript, size-rotated archive included, which the switch reads off the loop when the window shows none: a tab can
hold none of its rows, like a closed chat's workflow result tab), switching it to any other agent is refused `409
crew_mode_locked` (`agent_switch._crew_mode_lock_refusal`, read before agent resolution
and again in the no-await window that commits the switch, so a first message that lands
while resolution awaits still locks it), and a provider-side switch
mid-turn is vetoed in `chat_runner`; a switch onto the configured conductor in the
`template` namespace is the one exception, whoever asks (the migration, or a person
moving a root the migration never visited). Before the
first user message a switch onto a template that is not a conductor passes: that is
conductor mode turned off. The agent
catalog (`GET /api/agents/catalog`) carries `crew_mode_agent` and `conductor_agents`, so a
client reads them instead of naming a conductor itself.
Turning conductor mode on is an ordinary
`POST /api/chat/slots/{slot}/agent` naming the configured conductor in the `template`
namespace; the agent picker is the way in. The dashboard asks before it turns
conductor mode on in a chat that has a user message, since that switch cannot be
undone, and names a `409 crew_mode_locked` refusal in one plain sentence (see
[learn-cron-dashboard](learn-cron-dashboard.md), Chat).
Which agent conducts is read where it is used: `crew_mode.crew_mode_agent()` asks
the live config watcher's snapshot (primed from the boot config, refreshed on each
edit of the file), and the agent catalog and the agent switch remember the
config they loaded, so a custom `agent.crew_mode_agent` is in force
from gateway start.

**Crew members never ask the person.** A crew member's question or blocker is its
conductor's: a `work_report` `question`/`blocked` lands on its ledger item and wakes
the conductor, which answers or asks the person in its own chat and relays the
answer. The two rules below are defined and tested but off
(`crew_mode.APPROVAL_ROUTING_LIVE` is `False`) until the Crew panel that shows the
person a crew member's question lands and turns them on, as the conductor mode decision
records (each part inert until the UI that uses it arrives); until then every
conductor and crew member asks as today. A crew member's `ask_question` is refused on both ask routes
(`409 crew_worker_asks_conductor`, `ask_question._crew_worker_refusal`) with the
`work_report` instruction as the tool's answer, so no live question card reaches
the person; with the root's tab closed the refusal stands and says so
(`conductor_open: false`). Who is a crew member is read from the lineage the slot
frame reads (`crew_mode.live_stamps` over `crew_filing._frame_parents`): the
session tree's edges over the birth stamps, so a session its conductor released
asks the person again and an adopted one is sent to its new conductor. A
conductor's own READ of one of ITS crew members, `session_status` or
`session_read_message`, is approved without a card
(`tool_approval._crew_root_own_worker_call`): the verified `kirocrew-dashboard`
identity and a verified `target` that is a live session whose gateway-vouched
creator is this root (`_vouched_creator_of`: the settled session tree's edge, else a
birth stamp this process minted, never the saved `created_by` a restore reads from
editable transcript metadata). A `session_send` or `session_close` from
`kirocrew-conductor` or `kirocrew-team-lead` into a session that caller created is
also approved without a card (`tool_approval._conductor_own_child_call`,
rfc-conductor-own-child-verbs.md): the same verified-identity, exact-key target and
vouched-creator fence (`_targets_own_child`), keyed on the caller's agent rather than
on Crew Mode, behind `agent.conductor_own_child_verbs` (default on; a malformed
value, an unreadable config or a discarded `agent` section reads as off). Its audit
row carries `reason=conductor_own_child`. An operator `hooks.confirm_tools` pattern that
names the call, or a confirm list that could not be read, keeps it asking. A send runs as the target's user turn under
the target's own grants and approval mode. `session_stop`, a send or close to any
other session, and any other call, a subagent's (a `sub_session_id` or a native KAS
child's `native_child_call`) or one on the claude backend (whose requests do not say
which session sent them) included, keeps asking; on that backend the switch has no
effect, and its help text says so with the `hooks.auto_approve_tools` route. A `blocked`
or `question` report on a conductor mode board counts
once in `kirocrew.crew_mode.worker_waits`, and a close counts the run in
`kirocrew.crew_mode.runs_finished` and `steers_per_run`
(`metrics.crew_mode.board_is_crew_mode`).

**Card trust reaches the worker's subagents and its sessions.** `approval_posture`
holds the two decisions on whether a slot's `_trust` passes to what it starts.
`trust_reaches_subagents` is any `_trust`, a card-scoped one (`_trust_card_scoped`,
the "Trust this crew member" grant on the conductor's approval card) included: every
writer of the stored `approval_policy` (`tool_approval._persistable_session_policy`,
the mode route, the card's Trust) reads it, so a card-trusted worker's `spawn_run`
is auto-approved and each subagent is born `auto`; the Slack/background
parent-trust gate counts the card trust as a slot trust (`_slot_is_trusted`), and
the override-derived trust reset counts it as standing trust. For a channel-born
worker that stored `auto` is also what `messaging.approval` reads for the
conversation's own text approvals, which the card trust already covers.
`trust_carries` is the same `_trust`, card-scoped included: `session_create`, forks
and the workflow ceiling read it, so the sessions a card-trusted worker opens start
trusted, as a conductor on Trust's do. A revoke clears `_trust` and writes `""`, so a subagent
spawned after it asks again, and one already running loses its `parent_policy=auto`
grant on its next tool request ([subagent](subagent.md) § Revoked parent trust).
Trust is never written to the transcript or its metadata; an owner's mode is kept
across an exit the user did not choose through a signed record only (below). A pending
approval's slot row carries `trust_grantable` (the slot approve route's own proof
that Trust may be offered) and, for a coordinator request such as a spawn,
`request_instance` (names THIS record, since the id can recur), so a card that
relays the decision can pin it.

**Who wrote in a chat is kept across a planned restart, whoever its mode comes from**
(`dashboard/kept_wake_marks.py`). A background job's wake takes its chat's grants unless
someone other than the owner and the chat's verified creator wrote there
([acp-client](acp-client.md)), and a restored chat reads as if someone had. The last
step of each planned exit (the graceful shutdown, the dashboard's re-exec, Slack's
`/kirocrew restart`) writes the open chats nobody else wrote in to the signed
`kept_grants.WAKE_MARKS_RECORD`, off the loop and bounded at 1 s. The sessions are closed
by then, so no engine takes a turn, and a chat someone writes in while the disk works
withdraws the record, as a refused exec does. The next boot ends the record before it
restores a chat (`kept_grants.void_record`: emptied in place, then deleted, so one refused
step leaves nothing to read later) and then clears the mark of each chat it named that
still addresses the same session. A running gateway keeps nothing of it on disk, so a
crash, a stop the user chose, a write the disk refuses or a record it will not delete
leaves the chats marked.

**A chat's once-a-session answers are kept across a planned restart**
(`dashboard/kept_session_yeses.py`,
[2026-12-28](../../decisions/2026-12-28-a-planned-restart-keeps-a-sessions-yeses.md)).
The planned restarts are a restart card's press and the overnight update
(`keeps_yeses`). On a gateway the desktop app hosts, the overnight update is the app's
own: `runtime/update/overnight.js` marks its relaunch (`noteOvernightRelaunch`), so the
stop before it sends `POST /api/shutdown` with `{"restart": true, "overnight": true}`;
that sets `_shutdown_is_overnight`, and the gateway's exit path copies the yeses right
after it records the running chats (`_overnight_yeses`) and writes them right before
the wake marks. The app's other relaunches and its Quit send no `overnight` and keep
none. A chat whose engine session is resumed after one is the same session,
so the kinds its Trust already asked about once (`session_approvals`) and the mode's
AWS confirms (`aws_vend.state._mode_confirms`) come back with it; a person's own AWS yes
does not. Settings' Restart, a bare `POST /api/restart`, a bind refresh and Slack's
`/kirocrew restart` keep none.
The restart copies them before it closes the sessions (`capture`) and writes the signed
`kept_grants.SESSION_YESES_RECORD` only right before the wake marks
(`save_before_restart`; every stop that keeps them writes the two through
`save_with_wake_marks`), so a crash anywhere earlier writes nothing. The next boot ends
the record before it reads it (`take`) and hands each restored chat its kinds only while
it still addresses the session they were given in (`give_back`). A record older than
30 minutes, a boot after a crash or a user stop, and a tampered record give back nothing.

**A restart card's asking chats each get one turn after the restart**
(`dashboard/pending_restart.py`, [learn-cron-dashboard](learn-cron-dashboard.md), "A
change that needs a restart is one restart card"). The restart writes the card and the
note each asking chat's agent left into the same signed
`kept_grants.SESSION_YESES_RECORD` (`restart_card`), under the same guards; the next
boot's `restart_resume.resume_after_restart` starts one hidden `card_result` turn naming
the card in each asking chat, in a chat the restart cut once its resumed turn is over.
A record over 30 minutes old, a user stop and a tampered record bring back no note: the
boot reads the card's settings back (`code: restarted_later`) and each asking chat gets
one turn naming which read as set and which need a restart from Settings. The record is on disk before the restart
ends, so the turns follow on every launcher: an exec in place, the new process `execv`
starts on Windows, and the desktop app's start after the gateway's exit code 80
(`test/test_restart_card_launchers.py`).

**A chat's Trust or Read mode is kept across an exit the user did not choose, and
a chat that lost it says so** (`dashboard/chat_trust_restart.py`; the store and the user-stop
mark are [security](security.md), "Grants kept across an exit the user did not
choose"). A kept mode belongs to one chat and waits for that chat: until the restore has
built it, the chat's entry stays in every write of the record (`_Writer.pending`), so a
stop or a kill in those seconds loses none. It ends, on disk before the answer, only by
what would also end the mode of an open chat: a pick in that chat, `POST /api/chat/mode`
for every chat, an All chats press (below), a new approval mode of the Bot it belongs to
(below), a policy that denies the mode, which also reports the chat, or YOLO for the whole
gateway, which ends a kept Approve for me as it ends that mode in every open chat, and no
other mode (`end_in_missing_chats`, for both). A mode a policy took from a chat that is back
goes to no other chat of its session that comes back after the policy allows it again
(`_keep_for_late_sharers` copies what the first one holds). A pick in one chat ends no other chat's
entry. When the chat is back its live mode is
what the record says of it. From its slot until then a pick in it counts too, whatever its
path: Trust or Reads on a tool card, Approve for me turned off (`note_mode_pick`), and the
chat's own YOLO, which ends a kept Approve for me and leaves a Trust or Reads under it. A
chat whose file the restore could not read keeps its entry
and takes the mode when it is opened later (`chat_opened_late`). The periodic flush, the shutdown save every restart runs
(`save_all_slots_to_history`) and a write the gateway loop schedules right after any
slot's mode changes write the open persistent chats holding a mode to the signed
chats record (`kept_grants.CHATS_RECORD`). A mode pick (one chat's, Approve for me's,
All chats') also writes it before it is answered (`record_acknowledged`, which
samples again when another change fenced its write out), so a crash right after
the answer keeps the mode it acknowledged. A card's Trust whose press
settles the card is written before the press is answered (`mode_scope.record_or_notify`); a
card's Reads takes effect and is written when the chat's turn takes the card's answer,
after the press is answered. A refused write raises the not-saved notice and refuses
nothing (refusing would also refuse the card's pending call), so a crash before that
write starts the chat with less than the owner chose, never more. Each entry holds its session key and whether it is kept: an owner's
own mode is, a worker's inherited posture (`_posture_inherited`), a
crewmate chat on the mode its Profile seeded (`_member_approval_seeded`) and a card-scoped crew-member trust
(`_trust_card_scoped`) are not. A crewmate chat is kept while it holds the mode the owner picked in
that chat (`_own_mode`: Normal, Reads, Approve for me, or a Trust with its owner marker). One
function stores it, for a finished pick in that chat that is still the newest one
(`mode_scope.keep_own_mode`), and every other write of the chat's mode clears it
(`chat_trust_restart.clear_own_mode`). Its entry
names the Profile mode last compared with the chat (`over`), and says `keep: false`, so a release that does not read
`over` keeps no mode it cannot compare with the Profile. The restore gives the pick back while the Profile
still has that mode, and marks the chat seeded, so its next turn does not seed over it. A Profile that
changed while the gateway was down ends the pick, and the chat takes the Profile's mode at its next
turn; one that cannot be read ends nothing. After a pick made while the settings that name the Bot
could not be read (`over: "unread"`), only a stricter Profile ends it. A release from before `over` wrote a Bot chat's mode with
`keep: false` and the own-pick mark: such a Normal, Reads or Approve for me is read as `"unread"`, so the
stricter of the pick and the Profile holds at the first start after the update; such a Trust is
not given back, nor a mode in a chat that is not a Bot's (a worker that follows its creator). A Bot's worker is
known by the copy of its execution that only the gateway writes (`_durable_vouch`), never by the session's own record. Nothing is written before this process's boot has
taken the previous record. `_restore_dashboard_sessions` takes it before the open-tab
restore and, after it, gives each kept chat its mode back with the picker's own
writes (every slot sharing the session, the stored `approval_policy`, the
inherited-posture walk for its workers), audited as `mode_change:<mode>`. A kept mode is
the chat's own, so a worker that takes one back stops following its creator again, a
worker whose own pick was Normal included. A kept chat
gets no note and no row: its tools run as they did before the exit, so there is
nothing for the owner to act on. A kept chat is
refused, and gets the turned-off notice instead, when it now addresses another
session or the ceiling denies the mode. After a stop the user chose, nothing is kept
and nothing is posted.
Every other recorded chat that came back without its mode gets one system row saying
it was turned off, and the bell gets one `agent` note per mode for all of them
(`meta.slot` the first such chat, `meta.approval_mode`): it names the chat when one
lost the mode and counts them when more did (`chats_note_copy`). Each chat is checked
again when its row is written, so one that got its mode back meanwhile (a pick, or an
old YOLO's move to Trust on all chats) gets no row and is not counted; the note is
posted after the rows and names only chats whose row landed and that still lack
the mode when it is posted. The rows and the note
are written by a task the restore starts and does not await (`report_task`), so the
boot, and the session list it completes, never waits on a chat's window read; the
modes themselves are given back before the restore returns. Until that task is
done, each chat it reports stays in the record, marked report-only (`keep` off), so a
restart during the report leaves the next boot to report that chat and restore none;
a stop that cancels the task keeps them, a mode pick that reaches the chat (or All
chats) drops it, and the task's end drops the rest with an awaited rewrite. A
report-only entry never counts as a mode turned off, so neither adding nor dropping
one unlinks the record: only a renamed-in-place rewrite replaces it, and a crash at
any point of the report leaves the kept chats on disk. Nor does a recorded chat
with no open slot (a tab that did not come back), and the restore gives a kept
Trust its owner marker before the mode, so restoring it never reads as narrowed. An
unsigned `chat_trust_held.json` an earlier release left at the data-home root is read
once for that notice and deleted. A chat whose tools still run
unasked with nobody acting is owed no notice. An app-owned chat (`_app`) is never
recorded, because its mode is the app's to set and the app sets it again. A chat a live
auto-approve grant reaches (`is_yolo_active` and `yolo_reaches`, the tool gate's own
test) is skipped: boot arms a declared grant (`agent.dangerously_skip_permissions`,
`gateway --approval yolo`) again before the restore, so its tools ask for nothing, and
the note's remedy, Trust on that one chat, would end a declared grant for every other
chat. A chat the launch grant does not reach (channel-linked) is still told. A
crewmate's conductor chat or worker is skipped when its Profile
(`agents.<name>.approval_mode`, unset read as `trust`, clamped by policy) seeds the
recorded mode back at its next turn (`crewmate_approval.seed_for_turn`); a Profile that
seeds less still gets the notice.
Both notices name the live chat's own title, never text from the record.
Neither row is activity to the readers that place or badge a chat: a boot wrote it while
nobody wrote in the chat, so the slot
row's `last_turn_ts` (what the session list orders an idle chat by), `last_activity_ts`
and `unread_ts` skip both kinds (`system_notices.is_restart_notice`, read by
`slot_row_memo.summarize_rows`); a chat whose only rows are a boot's (Trust picked before
its first message) is ordered by its creation (`created`), since an empty `last_turn_ts`
would send the dashboard on to `last_ts`, which is that row; the
live `chat_message` badges neither (`chatMessageMarksUnread`, whose
`RESTART_NOTICE_KINDS` is the twin of `system_notices.RESTART_NOTICE_KINDS`), and the
chat keeps its place in the list and its read state across the restart. A kept row an
earlier release wrote (`meta.approval_mode` and no `meta.kind`) counts as one too, so
a chat that restarted on such a release does not stay ranked by that restart; a sidebar
row restored without its window keeps that row's `approval_mode` in its tail
(`restore_drivers._TAIL_META_KEYS`), so the lazy and the loaded summary classify it alike. A
crewmate DM thread's row is likewise not recorded as a `member/message`, and the roster's
cold read (`last_speech_info`) skips it, so the Crewmates roster's recency stays
([member-event-log](member-event-log.md)). The command palette's Recents and the other
`slotRecency` readers rank an idle chat by `last_turn_ts` and a running one by its live
`last_ts`, so they stay put too. `last_ts` still counts the row, so a read covers it. The
lifecycle readers of the newest durable row (`is_interruption_stale`, the idle expiry and
window release in `slot_retention` / `slot_window_release`, `session_status`'s activity
age) still count it; a chat restarted more often than their windows is kept by them. The kept system row an
earlier build wrote carries `meta.kind = "trust_kept_notice"` and `meta.approval_mode`;
no card reads that kind and no build writes it now.
The turned-off system row carries `meta.kind = "trust_reset_notice"` and `meta.approval_mode`;
the dashboard draws it as a localized card (`pages/chat/TrustResetNoticeCard.tsx`)
with one **Turn Trust back on** (or **Turn Reads back on**) button, gone once the chat holds
the mode again. The button is the person's pick: it dispatches the composer picker's
own `changeApprovalMode`, so `POST /api/chat/mode` and `apply_approval_mode` run with
every caller check, and the inherited-posture walk re-raises the chat's workers whose
creation edge the crew log records, exactly as a picker pick does. A conductor mode lead
is an ordinary owner chat here, so it gets the card. A crew window's peer rows leave
it out (`PEER_SAFE_ROWS`), because the pick would go to this gateway.
`test_chat_trust_restart_notice.py`, `test_kept_grants.py`,
`test_to_dict_board_fields.py` (the row times and the kind-set twin) and
`TrustResetNoticeCard.test.tsx` pin it.

**An All chats press never waits for the startup restore** (`dashboard/late_press.py`).
It sets the chats that are back and answers, with `later`, how many are still to come. A
chat is back once it has its approval mode, not once it has a slot (`_is_back`).
Before the answer no chat that is not back can return with more than the pressed mode: a
wider kept mode is narrowed in the record (Reads stands in for Trust when Reads was
pressed, any other entry ends) and its own YOLO ends. That holds after the restore too, for
a chat whose file it could not read, however long after the press the chat opens.
`finish_late_press` puts the chats
the restore built since on the mode once, when the last one is back, through the press's
own writes; a chat with a pick newer than the press keeps it, one made while the press is
being saved included, and the other chats take the press. Which missing chats a press
reaches is judged by the session they run on, their Slack link and, from the execution
record, whether they are a Bot's (`pending_modes.bots_of`), which a press never touches; a
judgement that only takes away, so a chat whose record cannot be read is reached. In the
moments before the start has read what the last process kept (`pending_modes.until_read`,
0.2 s after the accept) a press waits for that read, since it could not end what it does
not know: at most 8 s, then `409 session_loading`. The page never asks an approval mode
again by itself: said later, it would land on top of the mode picked meanwhile. Which of two
changes is newer goes by when each came in (`late_press.arrive`), not by when it got to
write: a press can wait for that read and for the press before it, and a pick for its chat to
come back. A mode picked for one chat while the press waits is newer than the press and stays,
in a chat that is not back too. A pick that waited for its chat lands over nothing newer
(`mode_scope.overtaken`, `409 pick_superseded`): a mode for every chat, an All chats press
that reaches the chat, a policy that denied the picked mode and allows it again, or, for
Approve for me, YOLO turned on for the whole gateway. Normal always lands. A press counts from
when it comes in; one that is refused counts no longer. A worker is a chat it reaches, since a
pick in it ends the worker's following its creator; a Bot's session is not.
A later pick
for every chat ends a press still on its way (`late_press._standing`), All chats Off ends one
that would raise (`late_press.forget`), and a policy that denies the pressed Trust or Reads
ends it even when the
policy allows the mode again before the chats are back. YOLO turned on for the whole gateway meanwhile ends a
press of Approve for me, as it ends that mode in every open chat; any other press goes on and
sets each chat's own mode under it, and does not end it, because the press is older. A mode
for every chat, a policy and YOLO end the press also while `finish_late_press` writes the
chats. A refused press puts the kept modes back as it found them, and the press it would have
replaced goes on (`LatePress.before`), unless one of those ended that one since it came in; a
refused All chats Off leaves it too. A press that broke off with an error, perhaps after its mode was
saved, brings no older one back. A Shared Crew teammate's press
([shared-crew](shared-crew.md)) asks their admission again at each of these writes too, the
ones after the restore included, and names them in the audit; it ends when their access does.
`POST /api/chat/mode` for every chat with a mode that lets more run waits for every chat
instead (8 s, then `409 session_loading`), and is refused (`409 pick_superseded`) when a mode
was picked in a chat or for all of them meanwhile; Normal acts at once. A mode picked in one
chat, Approve for me turned on or off in it, Trust or Reads on a tool card, and a mode set
from a Slack code channel or by a workflow wait for the read of what the last process kept
(`mode_scope.until_kept_is_read`): before it the pick could not end what its own chat kept
without ending it for every chat. When the 8 s run out Normal still acts, and then every kept
mode ends; a picked mode that lets more run is refused (`503 mode_not_saved`, on a tool card
`409 session_loading`, and the card stays), and one set from a channel or by a workflow goes
on as Normal does.

**A mode picked on a conductor reaches its workers that come back later**
(`early_posture.note_walk`, `finish_walks`). The pick hands the mode to the inheriting
workers that are back; at the restore's end, before anything works without a person, the
same walk runs once more for the ones built since, with the same right to raise. The newest
pick below a chat is the one that counts, and a worker with a mode of its own keeps it.

**A Bot's new approval mode** (`PUT /api/agents/{name}`) also ends what its thread and its
workers kept and have not taken back (`pending_modes.end_for_bot`), with the save and on
disk before the answer: they come back without a mode of their own and take the Profile's
at their next turn. The save waits for the Bot's thread while the restore runs, and is not
held back by a thread whose file cannot be read.

`test_modes_while_chats_come_back.py` and `test_modes_of_missing_chats.py` pin these.

**A person's steer is a ledger event.** The work ledger accepts a `steer` event
(`work_vocab`: actor `person`, kind `steer`, the person's own text redacted and cut
to 500 characters) on an item: it moves no field, a `steer` newer than a crew
member's `question` report answers it on the board (`_is_outstanding`), and it
outranks the conductor's decision. `work_ledger_worker.record_person_steer_result`
is the one write (probed to fit one crew-log line before the cache commits, then one
`work/recorded` entry into the crew member's live crew-log unit, else the board's);
the route that types into a crew member and calls it lands with the Crew panel, so
nothing writes a `steer` yet.

A root session whose page is `goal-board` or `work-kanban` gets one more
`[DASHBOARD]` line (`BOARD_IN_PANEL_LINE`): the page is the task board, so the
reply does not redraw the board or a per-task status list; other pictures (a
comparison, a flow, a before/after) are still drawn as widgets. The switch to the
conductor adopts `goal-board` on that page while nothing else is adopted, and each
turn's `[DASHBOARD]` block then names it, so the conductor's task board lives there
instead of in its replies.
A person who wants every new chat
on the conductor sets it as the default agent (`agent.default_agent`); every chat
then already starts on the conductor, and a new one can still move to another
agent template from its picker until its first message.

## Private member session ownership

The section name is retained for existing documentation links. Member memory is
application routing, not a confidentiality boundary against arbitrary code under
the same OS user. There is no separate protected session/run grant, memory PID
ancestry database, member HMAC capability, namespace mount or Seatbelt memory rule.
Ordinary transport authentication, owner/app permissions, audit integrity,
credential redaction and the host sandbox remain independent requirements.

The member and store in an admitted session stay fixed. An explicit provider
switch may change a template only through the session selection path; it cannot
select another member store. A new member choice opens a new conversation where
required by the dashboard ownership contract. Restoring history restores its
canonical record, rather than resolving the latest display alias or project.
Cron, workflow and subagent owners carry the same record in their own durable
state so they do not depend on the lifetime of an originating chat.

Permanent rules, briefing and profile documents are read directly using stable
member identity. They remain available when the learned database is unavailable.
Normal member prompts do not inject learned/core rows; explicit recall reports
an unavailable or mismatched database without falling back to Global.

Essential-context receipts belong to the serving provider, not a shared builder
or logical key. Inner client, native session ID and process-instance identity
prevent replacement providers from inheriting receipts. Compaction invalidates
receipts and late pre-compaction completions cannot restore them. Fresh/resumed
member lifecycle rules still control reinjection. Member prompt documents are
prepared before process launch; a warm runtime prepared without them is bypassed.

## Member capability generations

Enrolled members prepare capabilities only when allocating a new runtime.
`session_capabilities.prepare_runtime` reconciles ordinary Parent updates and
verifies the saved materialization off-loop before provider construction. It
passes the immutable template explicitly while preserving the canonical member,
member memory binding, history key, caller model and approval policy. An explicit
or resumed cwd wins; otherwise the member's configured workspace is used. A
resumed cwd is the one the session map recorded, kept only while it is still a
directory. A resumed cwd, or an explicit one from a caller that passes
`fallback_hidden_cwd=True` (the dashboard chat's turn and eager start, which show the
notice), is dropped when it is inside an earlier process's scratch tree; any other
caller keeps its explicit cwd, so a sub-agent's start there fails loudly instead of
running in another repository: the sandbox hides every scratch tree but the spawn's own
(and a `shared_scratch` tree it is handed, or the recorded tree a resume rejoins; a cwd that tree
kept is checked again when a provider switch or a failed join leaves the tree unbound), so a child started there could not read
its working directory and every MCP server it launched failed to spawn. The session
then starts in its default directory, and the provider carries a
`hidden_scratch_cwd_skipped` `startup_notice`. The chat's stored folder is never
changed, so each fresh start of that chat falls back again; the dashboard shows the
notice, translated, at most once per chat per gateway run (an in-memory flag on the
slot, `_hidden_scratch_notice_shown`), and the turn describes the folder the session
runs in (`chat_turn.turn_project_fallback._fallback_turn_project`).
With `agent.sandbox` off after the governance floor nothing is hidden and the cwd is
kept, unless the `agent.harness_sandbox` floor of the backend the provider factory selects
for that session or the chat's own floor raises its tier (a floored session starts sandboxed,
so the cwd is judged masked);
it is kept on native Windows, where a Kiro spawn is delegated to Kiro's own
sandbox and no scratch-root mask is applied
(`session_allocation_parts/scratch_cwd._stored_cwd_is_hidden_scratch`). A scratch
cwd that no longer exists (the scratch sweep removed or quarantined its tree) is
dropped as above on every platform, sandbox on or off, with the same notice. The
cwd may name a different project than the one the capabilities were saved in
(a folder's project directory, for example). Startup is refused with
`project_identity_changed` only when that project resolves a different Parent:
a project-scoped Parent belongs to its own project, and a global Parent stays the
saved Parent until the cwd's project shadows its name with a project template.
When no caller model is supplied, allocation resolves the member's model pin by
its canonical alias, including members that have not enrolled capabilities. The id
it hands the provider is stamped on the registered session, because the allocation
returns only the provider and its first-turn observation: a caller recording what
the session was asked to run reads that stamp
(`SessionManager.allocation_requested_model`) rather than resolving a second time,
so the id sent and the id recorded are one value. An empty stamp means the
allocation resolved nothing, or that a registration site which resolves no models
made the session.

Enrolled allocations bypass warm and shared processes. Full-spec loading is
supported by the dedicated Kiro backend; other harnesses refuse explicitly rather
than falling back to the default agent. A successful mode handshake, fresh process
instance, live session id, and post-start saved-byte/ownership/governance checks
are all required before `_Session.loaded_capabilities` is stamped. MCP hot reload
is not evidence that prompt, resources and the rest of the spec were loaded.
The applied view also checks that each enabled MCP connection in that saved
version has reported ready through the provider's own MCP report. Missing reports
remain unverified, authentication requests remain pending, and initialization
failures or unresolved tool refs report failure. Later ready reports can clear
that state without restarting the conversation; raw provider errors are not
included in capability status responses.

`SessionManager.capability_runtime_view(member, saved_revision)` delegates to
`SessionAllocationService`, which projects its owned `SessionRegistryState` on
the event loop through `session_capabilities.runtime_view`. The projection reads
live occupants and failed allocations from that same state and returns fresh
response rows, never mutable registry dictionaries. Dashboard handlers do not
access the manager's private registries. Old live sessions report pending and keep
their current turn and context; saving never resets them or requests history
replay. A changed process, handle, active template or governance generation removes
the applied claim. Replacing a provider clears its stamp. Failed starts leave a
bounded retryable diagnostic; a successful retry replaces it with the real session.
The owner capabilities GET and PUT handlers call this helper on the event loop
for the saved revision. Preview never claims runtime adoption. A failed saved-byte
or source validation remains failed even if an older provider is still alive;
persistence alone cannot claim application.

## Background Session

`get_bg_session()` awaits the bounded KAS floor verdict for the main backend
before selecting the shared-runtime or provider-backed path, outside its runtime
lock and start admission. Background one-liners use `agent.acp_backend`, not the
member backend. The persistent provider path also waits before its start permit
and provider factory.

`BACKGROUND_KEY = "_bg"` is a persistent shared session for lightweight
background work. It is:

- **Created on first use** on a backend whose background one-liners run on
  the shared multiplexed runtime (`kiro`, the default): `start_pool()` defers it
  and `get_or_create(BACKGROUND_KEY)` runs `_ensure_background` on the first
  background turn, so a gateway that never takes one holds no idle `_bg`
  process. On every other backend `start_pool()` creates it at startup
  alongside the warm pool. Before the provider factory runs,
  `_ensure_background` awaits `agent_discovery.warm_agent_specs()` (one `parsed_agent_specs` parse on
  `mc-discovery`, never raises) so the factory's synchronous, on-loop model lookup
  finds a warm snapshot and `_bg` is created on its agent's own pin rather than on
  `agent.model`; the lookup itself touches no file on the loop (see
  `_resolve_named_agent_model` in `config.md`). A start that fails is logged and
  leaves no `_bg` session. When the refusal carries the `kiro_cli_missing` tag
  (no Kiro CLI installed, the normal state right after a fresh install, which the
  dashboard's Set up Kiro page handles) it is one warning line with the
  refusal's message; any other failure is logged with its traceback. An
  `_ensure_background` start is shut down instead of registered when `_bg`'s
  ownership generation moves after it takes its start permit (every reset of
  `_bg` moves it, even with nothing registered yet), so a reset leaves no older
  provider from that start for a later claimant; its caller finds no `_bg`
  registered, as after a failed start.
- **Ended when idle** on a backend with the shared multiplexed runtime
  (`_bg_runtime_backends()`): `_expire_idle` ends it on the idle limit of a
  chat (`session_idle_clock.idle_limit`), without `on_session_expire` (it is no
  chat to consolidate), and the next background turn creates it again as on
  first use. A claim marks the session used before it suspends, and the sweep's
  reset re-reads `last_used` under the registry lock, so a claim that saw `_bg`
  live keeps it. On every
  other backend it is never expired (`sweeps._idle_kept_keys`): every one-liner
  runs on it there, and a person can wait on one.
- **Serialized** by the per-session semaphore (one background task at a time)
  — applies to the **non-kiro** `_bg` path only; see "Multiplexed _bg runtime"
- **Shared by**: the `llm_helpers` background helpers and TaskRunner lesson
  extraction (NOT cron — see below). The heartbeat runs on its own persistent
  key, `HEARTBEAT_KEY = "_hb"` (also in `_PERSISTENT_KEYS`), not on `_bg`.

This eliminates the cost of spawning/tearing down a kiro-cli process for
every background task. Background tasks acquire the semaphore,
do their work, and release — the process stays warm.

### Context Overflow Protection

History extraction uses its own `CONSOLIDATE_KEY = "_consolidate"` session,
created lazily with `kirocrew-lite`. Cheap skill dedupe and merge judges keep
using `_bg`; their turns do not wait on the extraction semaphore. The dedicated
provider adds one resident extraction process while present; context recycling
can briefly overlap it with its replacement. It can
idle-expire under the configured session timeout, and the next extraction
creates a fresh provider. The held turn semaphore protects active extraction
from idle expiry; reset rechecks that semaphore before retiring a candidate.

The extraction key is stateless: it bypasses native session-map resume and the
warm pool. Reusing a live provider can retain context between turns; stateless
does not mean a fresh native conversation on every call. `background_turn`
accounts against the selected key, releases its semaphore, and applies the same
context recycling policy with the extraction agent. Private V2 memory keeps its
per-store `memory-consolidation:` session and cleanup path; one consolidation
pass reuses that session for all of its calls on the store and retires it when
the pass ends.

`recycle_background()` is called after every background task completes.
It checks context usage and **recycles** (kill + fresh spawn) the session
if needed — no compaction, since background tasks are stateless:

- A turn refused as too long for the model's window → recycle, whatever
  percentage is reported, on the shared-conversation path only (backends outside
  `_bg_runtime_backends()`). After a refusal the reported percentage is still the
  last successful turn's, so the threshold alone kept a conversation that every
  later turn was refused on until the gateway restarted. The verdict reaches
  `recycle_background()` two ways: `run_bg_oneliner()` passes
  `context_overflowed=True` when its own turn raised it, and `stream_and_collect()`
  leaves it on the provider (`mark_context_overflowed`) because its callers, such
  as history consolidation, may swallow the error before `background_turn()`'s
  recycle runs. `llm_helpers.is_context_overflow_error()` is the one predicate: the
  classifier's `context_overflow` tag, or the backends' "Prompt is too long" /
  "context window overflowed" / "maximum context length" text, since the claude
  adapter puts its refusal in the JSON-RPC `message` the classifier does not read.
  Runtime-capable backends keep the criteria below unchanged.
- At ≥ 70% context → recycle (same threshold as chat's default compaction)
- A reported 0% that the provider flags as *unknown* (`context_usage_unknown` —
  the backend compacted in place) → recycle
- After 40 prompts (`_BG_BLIND_RECYCLE_PROMPTS`) → recycle (blind backstop).
  This backstop is **not** gated on the reported percentage: background turns are
  tiny text prompts that never approach 70%, so keying it on "the backend reports
  no metadata" retired it permanently as soon as any real percentage was read,
  leaving the provider with no lifetime bound for the whole gateway uptime.
  `recycle_background()` counts the turn itself (`check_context_usage` is a
  chat-turn hook and never advances `_bg`), and the log names the backstop rather
  than the percentage that did not trigger it.
- Process-tree RSS grown over `session.watchdog_rss_max_mb` → recycle. When
  that knob is 0 (which turns the chat-session sweep off) or above
  `BACKGROUND_RSS_FALLBACK_MB` (1536 MiB, below the 4096 default), the ceiling
  is that fallback, so this runtime keeps its own lower bound either way. The
  reading is judged by the rule the chat-session sweep uses
  (`session_rss_rebound.judge_rss_reading`, with footprints kept in
  `BackgroundRuntimeState`): a runtime first read over the ceiling, as a
  harness that launches the user's MCP servers is, is held at the footprint
  its second reading takes and recycled only past twice that; one read under
  the ceiling is recycled at its next crossing. The readings come as each turn
  ends, so the second one is taken no sooner than `RSS_SETTLE_SECS` after the
  first. A replacement is a new process and takes its own footprint; no
  recycle record is kept, so the rebound rule never applies here.
- Below thresholds → the process stays warm. After every fourth `_bg` prompt
  (`_BG_NEW_CONVERSATION_PROMPTS`) a new conversation then starts on it
  (`_start_new_conversation`, through `provider.new_conversation()`), so a turn
  resends at most three earlier ones, plus any that were already waiting. The start
  is a task of its own that holds the turn permit: the turn that caused it returns
  its answer at once, and the next turn waits for the start: about half a second,
  counted in that turn's own time limit. The prompt count runs
  on, so every criterion above still applies. A backend with no such reset raises
  `NotImplementedError` and keeps its conversation. A failed start leaves the entry
  in place: its client either kept the old conversation or starts its process again
  at the next prompt.

Callers: heartbeat callback, taskrunner lesson extraction, `background_turn()`,
and `run_bg_oneliner()` whenever its handle is a `_ProviderBgSession` (marked
`shares_background_conversation`). That handle's `destroy()` only releases the
turn semaphore, so without this recycle one-liner traffic (titles, nav labels,
folder icons, summaries) would grow the shared conversation unboundedly, with
no context criterion ever evaluated. A runtime handle's session is
ephemeral and carries no marker, so it is not followed by a recycle.
A prompt on that conversation can end without an answer: its caller's timeout cut it,
or the agent refused it. The agent may still answer it, and nothing tells that text
from the next answer. Claude Code also hands it to the model in one message with the
next prompt. So each turn on the shared session calls
`session_background.leave_unanswered_prompt` once it holds the turn permit:
`_ProviderBgSession.prompt`, `background_turn` (a channel title, a skill judge) and the
task runner's lesson. It starts an empty conversation when `provider.prompt_unanswered`
says so. A backend without a reset on its live process, or one that fails it, gets a new
process (`AcpProvider.restart`), which does not load a session id kept for a reload,
and the old conversation's record is deleted from the harness's store.
A `background_turn(fresh_conversation=True)` on `_bg` (the skill dedupe and merge
judges) replaces this recycle only when the provider swaps conversations in place
(`swaps_conversation_in_place`). On a backend outside `_bg_runtime_backends()`,
`_bg` is the entry those `_ProviderBgSession` handles wait on, and
`_start_fresh_conversation`'s reset fallback would pop it under them, so a `_bg`
that cannot swap in place recycles here as before.

A dashboard turn refused as `context_overflow` on claude is made smaller and goes
on (`overflow._overflow_recovered`). First the images are taken out of the
native transcript in place (`claude_image_strip`), which keeps every word: the
session is reset, the file rewritten, and the replay resumes it. With no image to
take out, `/compact` runs in the live session. The automatic replay tries
neither step again until a turn lands; nothing is discarded, and a conversation
that stays too big ends on the error card. A rewrite that failed leaves the next
message a person sends its own try. A non-persistent chat or one with attached sub-agents is not rewritten.
Only the history after the last `compact_boundary` row is read or changed, and
only the blocks Claude Code sends (message images, tool-result images, the Read
tool's image record); recorded tool arguments stay. A Stop or a newer message
before the rewrite cancels it. On claude the `/compact` verdict is that turn's
own end, so a refused or stopped `/compact` fails at once instead of waiting
for a status frame. The one-shot is spent only by a compaction that completed.
A `/compact` that ran out of wait time still marks the skills context for the
next prompt, since it may finish before then.

### Multiplexed _bg runtime

`get_bg_session()` acquires a `_bg` handle, dispatching by the background
backend (`_configured_bg_backend_raw()`) and returning
`AcpSessionHandle | _ProviderBgSession`.

**The background backend.** It is `agent.acp_backend` as loaded, the backend
chats resolve to, unless an edition registered a background backend policy
(`background_backend.register_background_backend_policy`, resolved by
`background_backend_for`). The public core registers none, so here background
turns always follow chats: a stored Kiro CLI pick moves both onto KAS together once
kiro-cli's v3 engine started (`kiro_cli_pick_backend`). A policy is asked with the
chats' backend and the `agent` section; the first that answers (or raises) decides.
Its answer counts only when it is in `selectable_backends()` and on the same side of
the shared-runtime set (`ACP_BACKENDS_ACP_RUNTIME & ACP_BACKENDS_SESSION_EVICTION`)
as the chats' backend, so `_bg_backend_supports_runtime()` never changes: task-run
steps (`session_allocation`), the boot start of the background session
(`session_pool`) and the cold model probe keep their path. An unusable answer, or a
policy that raises, keeps the chats' backend and is logged once per change. A policy
is asked on every background acquire, some under `_bg_runtime_lock`, so it must be
cheap and pure. Every reader of the background backend follows the answer: besides
those below, the knowledge pool's KAS path (`knowledge/llm_pool._session_path_serves`,
which reuses the shared runtime when it runs KAS), the cold model probe (it probes
only the backend the shared runtime runs), the user rate-limit pause and the tier
(`_configured_bg_tier`).
The shared `_bg` runtime, the pre-spawn spec read and the
stale-backend retire read the background backend through
`_configured_bg_backend_raw()`; a factory-built background session (`_consolidate`,
a member consolidation key, the provider-backed `_bg` entry) gets it as
`backend_override` (`_bg_backend_override()`, `None` when it equals the setting),
which still crosses the one selection gate (harness parity H3). The zero-tool checks
key on the backend the session actually got, so they are unchanged. A background session keeps the backend it was created on for its whole life: the
record holds that `backend_override` (`_ensure_background_single` records it for the
`_bg` entry, `get_or_create` for the others), `recycle_background` builds its
replacement with it, and every successor the allocation builds from the record (a
sandbox-tier re-claim, a compaction restart, a rescued respawn, a reset) carries it
through `allocation_identity`. Known limit: a claim does not compare a live
session's backend with the override it asks for, so a policy whose answer changes
moves a key only once that key's session is gone (closed, evicted, or the shared
`_bg` runtime retired on a backend change). The post-start zero-tool check runs on
every session as on any other. Dispatch is via
`_bg_backend_supports_runtime()` — positive membership in
`_bg_runtime_backends()` — the intersection of `ACP_BACKENDS_ACP_RUNTIME`,
`ACP_BACKENDS_SESSION_EVICTION` and `selectable_backends()` — never an
inequality (harness parity). The selectability term is defense-in-depth: a
runtime-capable harness that is not operator-selectable must not be spawnable
here from a config object that skipped the loader's normalisation.

The eviction term is what decides whether a harness that runs on the shared
runtime may also serve this path. Background handles are the high-churn ones —
title generation, suggestions, folders and nav each take their own ephemeral
`sessionId`, many per conversation, at a rate the user never controls — so a
teardown that does not evict is unbounded growth here. Membership in
`ACP_BACKENDS_SESSION_EVICTION` is the claim that the teardown verb Crew sends
actually frees one session, and it is earned by measurement. Codex is a member
on that basis: its teardown is the standard `session/close` sent as a request,
after which the same `sessionId` no longer answers `session/set_config_option`
(measured live against codex-acp 1.11.0). `session/cancel` would not qualify:
after it the session keeps answering and a further `session/prompt`'s
`cachedReadTokens` shows the context resident — `cancel` interrupts a turn, it
does not end a session. The delivery is part of
the fact: the same `close` sent as a notification is ignored and evicts
nothing, which is why the harness declares `notification=False` and why a gated
live test re-measures both on every install with the adapter.

The background path is not the only reader. `AcpSessionProvider.new_conversation`
— the warm-reset primitive the workflow pool reaches for — reads the same set,
because the whole reason that path is cheap is that `old.destroy()` reclaims the
previous session on the already-running process. On a non-evicting harness that
call frees nothing, so each pool reset would leave one more resident session, and
here the "person opens chats" bound does not apply: a pooled workflow resets at
whatever rate its steps run. Nor can a recycle rule be relied on to rescue it,
because a rule that measures a narrower scope than where the sessions live
never sees the growth, leaving the age ceiling as the only reaper. So a
non-evicting backend is REFUSED there before any session is created, and
`WorkerPool.reset` takes its existing hard-reset fallback — slower, and correct
for every harness. Refusing before the `session/new` rather than after is the
whole point: creating first would leak exactly the session the refusal exists to
prevent.

- **runtime-capable backend** (`_bg_runtime_backends()`) — each caller (title
  generation, suggestions, folders, nav) gets its **own** ephemeral `sessionId`
  multiplexed on a single shared `_bg_runtime` (an `AcpRuntime` spawned under
  the CONFIGURED backend), created lazily under `_bg_runtime_lock`.
  `create_session()` runs **outside** the lock so independent callers aren't
  serialized. The runtime is respawned-and-retried once on `AcpRuntimeDead`
  (`max_retries=1`, 2 attempts total).
- **any other backend** — falls back to a `_ProviderBgSession` over the shared
  `BACKGROUND_KEY` `_Session`, serialized by its `Semaphore(1)`. This branch
  serves every selectable backend outside `_bg_runtime_backends()` (today
  claude, opencode, pi, goose and deepseek).

Two conditions displace the cached `_bg_runtime`: a **backend switch** and
**staleness** (`AcpRuntime._is_stale()` → `"age"` past 6h, `"handles"` when the
root holds more than `_MAX_HANDLES` (50,000) kernel handles, Windows only, or
`"rss"` past the runtime's RSS ceiling across the descendant tree; on macOS each
pid of that tree is measured by its `phys_footprint`, falling back to its `ps` RSS,
because `ps` RSS omits the compressed and swapped pages an idle grown runtime
mostly consists of). `get_bg_session()` builds the runtime with the ceiling
`_rss_recycle_reason()` applies to the provider-backed background tree after a
turn (`_rss_ceiling_mb()`:
`BACKGROUND_RSS_FALLBACK_MB`, or `session.watchdog_rss_max_mb` when lower), read
at spawn. The `AcpRuntime` default of 500 MiB sits under a fresh KAS tree (about
670 MB, 524 MB of it the node engine), so it parked every runtime at its first RSS
probe, about 325 s after spawn. A host harness may still narrow the ceiling at
spawn (claude and codex measure a smaller scope against their own number).
The handle ceiling exists because the per-directory handle leak in #25770 grows a
runtime to multi-GB private bytes with a working set small enough for the RSS
probe to miss. The displacement policy has ONE implementation,
`_detach_bg_runtime_locked(runtime, cause, *, park_only=False, kill_now=False)`:
the runtime is
killed if idle, and **parked on `_draining_bg_runtimes` if it has live or
initializing handles** (a session whose `session/new` answered, in
`_unclaimed_new_sessions` until `create_session` returns its handle or
`terminate_session` tears it down, counts as initializing, so its harness's
`after_session_start` step does not read idle), except that `get_bg_session()` passes `kill_now` for the
`_BG_KILL_NOW_STALE_REASONS` (`"handles"` only), which kills it busy or idle:
past the handle ceiling the process is the danger, and a park would keep it
growing while it drains. `"rss"` is deliberately not a kill-now reason: killing on
it would end the live titles, summaries and history consolidations of a runtime
that has merely grown; a runtime stale by RSS parks, bounded by the park limit and
cap below.
Parked runtimes never receive a new session (only
`_bg_runtime` is offered to callers), their in-flight work finishes untouched
(killing mid-turn would abort an in-flight title generation), and
`_reap_drained_bg_runtimes_locked()` kills each once its last handle drains.
Either way the slot is freed in the same lock hold that spawns the replacement,
so the very next background call runs on a fresh process even while the old one
is still draining. `cause` is threaded into every log line the displacement
emits, because a staleness recycle and a backend flap have different remedies
and must not read alike.

Two paths reach it. The backend-switch adapter
`_displace_bg_runtime_locked(runtime, cached_backend, configured_backend)` is
called from `_retire_stale_backend_bg_runtime()` and from the `acp_backend`
mismatch check inside `get_bg_session()`'s runtime branch (the mismatch outranks
staleness). The staleness probe sits in that same branch and is run on **every**
eligible runtime, busy or idle, using the full `_is_stale()` predicate rather
than the cheap age-only `_stale_by_age()`: waiting for a zero-session window is
not a bound, since a multiplexed runtime under sustained background load never
has one, and RSS — not age — was the growth mode observed (multi-GB over ~24h).
The cost of probing the busy path too is that `_bg_runtime_lock` is now held
across `_is_stale()`'s offloaded RSS read for busy runtimes as well; that is
bounded by `_RSS_PROBE_MIN_AGE_SECS` (5 min), below which the probe returns
without any executor round-trip, and a runtime that answers "stale" is displaced
rather than re-probed. A park is **bounded twice** by
`_reap_drained_bg_runtimes_locked()`: a runtime parked longer than
`BG_PARK_MAX_SECS` (15 min, stamped at park time) is killed even while it still
reports a session, and past `BG_PARKED_MAX` (2) parked the oldest are killed,
busy or not. The cap skips a runtime still inside its identity park grace
(`identity_park_grace_remaining`), which a later pass caps, and a failed cap kill
moves on to the next oldest. Both kills end any turn still running on the
runtime (a history consolidation, which has no timeout, past 15 minutes; or the
oldest of three quick displacements), and each is logged with the session count
read before the kill; bounding the process is worth that trade. Without them a retiree whose busy probe kept answering true (or
raising) stayed parked and sweep-shielded until the gateway restarted, while each
replacement grew and was parked in turn. The
`%d _bg runtimes are parked draining` warning still marks displacement
outpacing the drain.

A runtime built with no work directory (the shared `_bg` runtime, and every other
keyless `AcpRuntime` or `AcpClient`) starts in `config_dir() / KEYLESS_WORK_DIR_NAME`
(`bg-runtime`), an empty folder of its own, never in the data home's `workspace`:
kiro-cli holds handles per directory under its cwd (#25770), so a large
`workspace` tree there is what makes the leak above expensive.

Parked runtimes stay shielded from the orphan-PID sweep
(`_companion_runtime_pids`), block the account-identity sweep's completeness
(`_retire_kiro_bg_runtime`) while they drain, and are reaped by a periodic
watchdog hook (`bg_drain_reap`) as the backstop for an idle gateway where no
other trigger runs.

That same hook carries the **idle-staleness sweep**,
`reap_idle_stale_bg_runtime()`, and it is not housekeeping. Both displacement
triggers above live on the REUSE path in `get_bg_session()`, and the shared
runtime's pid is sweep-shielded for its whole life, so a runtime that stops being
reused is never asked `_is_stale()` again and is reaped by nothing else: it lives
until the gateway restarts. Measured on an operator host: 11 agent runtimes
holding 6.0 GB, six of them 14.5 h old and five of those over the 500 MiB
ceiling, against 4 live slots. The sweep asks the question off the reuse path,
under `_bg_runtime_lock`, and retires only a runtime with NO active or
initializing session. A KAS runtime is also retired once it has held no session
for `BG_EMPTY_RETIRE_SECS` (120), counted from the first sweep that found it
empty (`session_background_fabric.empty_long_enough`) since `get_bg_session` last chose it: an empty engine still holds about 224 MB, and one
that served many sessions keeps the heap they grew.

It PARKS rather than kills, through `_detach_bg_runtime_locked(..., park_only=True)`,
and that flag exists for one reason: `get_bg_session()` pins the runtime under
the lock, RELEASES the lock, and only then calls `create_session`, which is where
`_session_inits_in_flight` rises. A kill inside that window surfaces as
`AcpRuntimeDead` on a caller that did nothing wrong; parking cannot, because the
drain reaper re-probes on a later tick, by which time the pinned start has either
registered (busy — it stays parked) or failed. The slot is re-read after the
awaited staleness probe, so a concurrent displacement that replaced it is never
acted on with the old reading. Both probes fail toward PRESERVING the runtime: a
session or staleness probe that raises retires nothing.

An **`agent.env` change** is the third trigger. The runtime carries the
environment it was spawned with, and the factory rebuild `refresh_defaults()`
runs for a `_FACTORY_CONFIG_PATHS` change never reaches it, so without this it
would serve the old map until it went stale. `SessionManager._on_config_change`
calls `retire_for_spawn_change()` after `refresh_defaults()` when the change
touches `agent.env`: under `_bg_runtime_lock` it parks the current runtime, busy
or idle, with `park_only=True` and the spawn-identity park grace
(`mark_identity_parked`), for the same claim window, and the next
`get_bg_session()` spawns a replacement that reads the new map. The persistent
`_bg` session of a backend without a shared runtime, and `_hb`, are registered
sessions (`_PERSISTENT_KEYS`) and keep the environment they started with, like
any running session. A change of `agent.codex_external_sandbox`, in either direction,
takes the same path for a runtime on Codex only (`backend=ACP_BACKEND_CODEX`), because
Codex is told of it at spawn. A stricter `agent.sandbox` parks the runtime the same way,
from `get_bg_session`'s reuse check (the fourth trigger; see
[A stricter `agent.sandbox` recycles a session at its next turn](#a-stricter-agentsandbox-recycles-a-session-at-its-next-turn)).

`close_all()` detaches both holders atomically under
`_bg_runtime_lock` and kills the detached snapshot; its counterpart `_closing`
gate in `get_bg_session()` — and in the idle-staleness sweep — refuses to spawn
or park once shutdown has started.
Note there is currently no dashboard edit surface for
`agent.acp_backend`, but a file or CLI edit does not wait for the next gateway
start: the config watcher dispatches it as a `_FACTORY_CONFIG_PATHS` change, so
`refresh_defaults()` rebuilds the factory and retires stale-backend background
runtimes on the write. A future edit surface gets retirement for free
by routing through it like the other `agent.*` defaults. The provider-path
retirement trigger is live whenever the switch is to or from one of the
provider-path backends above.

Both paths yield `AcpEvent` through the shared
`acp/_dispatch.parse_session_update` parser, so there is no behavioral drift
between them. Callers **MUST** call `session.destroy()` in a `finally` block
when done. See [acp-client.md](acp-client.md) for `AcpRuntime` /
`AcpSessionHandle`.

**Cheapest-model bg tasks**: the categorical/classification background tasks
(folder-icon `chat_folders_icons.py`, link-summary `chat_nav.py`, session title
`chat_title.py`, session-summary `handlers/sessions_parts/summaries.py`, STT endpointing
`stt_stream_endpointer.py`, and the lesson-contradiction check `dashboard/handlers/cron_lesson_supersede.py`,
plus tips generation) express a `"auto"` model preference and pass it to a
best-effort per-session `set_model`. The wire chokepoint
(`AcpSessionHandle.set_model` → `resolve_usable_model`) mirrors the interactive
`_wire_model_id`: it sends a served id (a persisted pin carrying a stale
`<namespace>::` qualifier is folded to the advertised spelling via
`resolve_pin_spelling`), sends `"auto"` only when the backend
advertises it, and for anything else — `"auto"` where a partition doesn't serve
it, or an unentitled concrete id — resolves to `""` and **skips the
send**, inheriting the session's served backend default. So these tasks never
put an unserved model or a literal unavailable `"auto"` on the wire (which would
fail with `Invalid model ID`). A reactive retry in `run_bg_oneliner`
(retry once with the first advertised model on a mid-prompt rejection) remains a
thin backstop for the fail-open case where the advertised set was unknown at
send time.

## Released KAS session records

On the `kas` backend the teardown verb, `_kiro/session/delete`, frees a session and removes
its record in one step. `session.kas_delete_delay_secs` (default `0`, at most `86400`) keeps
the record that many seconds instead, for the sessions that end as soon as their work is
done: a task run's planner, step and review sessions (`open_task_session` sets
`AcpSessionHandle.delete_delay_secs`) and a reused workflow worker's previous conversation
(`_WorkflowSessionWorker` sets it through `LLMProvider.set_delete_delay` when it starts and
again before each reuse, and `AcpSessionProvider.new_conversation` carries it to the next
conversation). The handle an MCP re-injection loads in place of either
(`apply_pending_mcp_reinjection`) keeps the delay. A tool that reads the engine's session
store can then still read a finished step. `open_task_session` reads the value off `SessionManager._cfg`, which the manager's
`session` applier keeps current, as each task session opens; the workflow worker reads it
with `KiroCrewConfig.load()` off the event loop before each reuse, as `agent_exec` reads
`agent.subagent_cwd_allowed_roots`. A change applies to task sessions opened after it, and
to the conversation the next workflow reuse ends.

- **Release.** `AcpSessionHandle.destroy` asks `AcpRuntime.release_session`, which sends the
  harness's release verb (`KasHarness.release`): `session/close`, only when this process's
  `initialize` answer advertises `sessionCapabilities.close`. The close frees the session in
  memory as the delete does and keeps the record. `new_conversation` on KAS sets
  `AcpSessionHandle.defer_record_delete` on the conversation it leaves, which releases it
  with the delete due at once, so the engine the next turn runs on does not read its whole
  store for that delete. The flag acts only where this process's sweep serves KAS
  (`released_sessions.sweeps`); on a gateway whose main backend is another one the sweep
  never sends KAS entries, so the delete is sent at once. A delay of `0` without that
  flag (or with it and no KAS sweep), an incognito or temporary
  session, a process the sandbox launched, an engine that does not advertise the verb, an
  entry that cannot be stored, or a failed close each end the session with the delete, as
  before. After a failed close the
  entry stays: the delete is best-effort too, so a record it could not remove is still
  removed by the sweep, and one it did remove is an id the engine answers success for. Every
  other harness has no release (`HarnessAdapter.release` answers `None`): its teardown
  already keeps the record.
- **One ending per handle.** The release runs as a task that `destroy` awaits through
  `asyncio.shield`, so a cancelled `destroy` cannot stop it between writing the entry and
  sending the close. The task is kept on the handle, and a second `destroy` waits for it
  rather than writing the entry again with a later due time.
- **Entry first.** Before the close is sent, `released_sessions.schedule` writes
  `released-sessions/<session id>.json` under the data home: the session, its backend and
  when its record is due, and optionally the `owner` transcript key it belongs to, which
  `released_sessions.expedite` makes due at once when that transcript is deleted. Other
  writers schedule a persistent KAS session's delete, whose teardown keeps the
  record (`kas_record_retirement`, #48691): a stateless cron run, owned by its run key;
  a persistent cron job's session once the reset after its run ended it, due now; and a
  session that never ran, due now: every session-manager teardown verb ends its provider
  through `kas_record_retirement.shutdown_retiring_unused` (and `close_all` marks before
  its flush, retires after its shutdowns). When the handle's `holds_engine_state` is
  still False (set before a `session/prompt` or a KAS command is written, before the
  Kiro Workflows launch route starts a run under the session, and by a load
  that replayed turns), the map's unlanded marker is written and flushed first, so the
  next start is fresh instead of a `session/load` that KAS would answer with a new empty
  record, and the delete is scheduled only after a confirmed shutdown, with the flag read
  again after the kill. An unclaimed warm-pool process takes the same delete when
  `_discard_pool_provider` ends it (TTL, health, identity or deferral discard) and when
  `close_all` drains the pool; no session key maps it, so no marker is written. A
  deleted KAS chat (`DELETE /api/sessions/{key}` and "Delete all", both through
  `slot_teardown._remove_slot_for_history_key`) deletes its own records, due now. The
  session map is agent-writable, so it supplies only candidates (the ids its keys of the
  chat's transcript stem map, plus the torn-down slot's id when `destroy_if` succeeded);
  before the teardown, after a crew-log flush, `kas_record_retirement.proven_chat_records`
  keeps an id only when its crew-log opening names one of the chat's keys and records
  `minted`. After the teardown `retire_deleted_chat` keeps it, writing nothing, when any
  key outside the chat maps it, the map is unreadable or its unit is trash-held, the
  torn-down provider's shutdown is unconfirmed, a live session serves it or an own key
  has a start in flight (one synchronous check, no `await` between its two reads); then
  marks every own key still mapping it unlanded, flushes and reads the mark back, runs
  the live and in-flight check again, and only then schedules the delete. A keep after
  the mark (a mark that did not read back, the second check, a delete that could not be
  scheduled) removes the markers it wrote, so a kept record stays resumable under its
  key. A gateway that exits between the two leaves an entry the next gateway's sweep
  finds, never a record nothing deletes.
- **Sweep.** The `released_sessions` cleanup hook (`released_sessions.sweep_on_tick`, which
  runs `released_sessions.sweep`) takes at most 50 due records per tick. On KAS it first
  removes from disk each record no engine holds (`kas_record_files.delete_unheld`): only
  `<kiro home>/sessions/<16 hex>/sess_<uuid>/`, resolved, when no live lease on this
  host names it, its bucket has no `workflows/` and no index row names it as a
  subagent's owner. That ends where the engine's own delete ends, and the engine
  re-walks a bucket whose directory changed. One sweep parses a bucket's index once
  for all of that bucket's due records, and again only when the file on disk is
  another one (inode, size or modification time). This reads a layout private to KAS
  (written against 0.66.157); a layout it does not recognise sends every record to the
  engine. A record no bucket holds is dropped; only a bucket that answers "no such
  entry" counts, so one that refuses the lookup leaves the record to the engine. The
  rest are deleted through the shared
  `_bg` runtime with `AcpRuntime.delete_session_record`, which sends the teardown verb by
  id. The process that released a session has usually exited by then, and the engine
  finds a record by its id from any process. No further engine delete starts once the
  sweep has spent 15 seconds on them (`_SWEEP_BUDGET_SECS`). The hooks after this one
  wait for the sweep, so an engine that stops answering costs a tick about the budget
  plus one delete wait, not one wait per record. Each delete waits up to 30 seconds
  (`_DELETE_TIMEOUT_SECS`), longer than the teardown timeout, because the engine scans
  its whole store on each delete and nobody waits on the sweep. A delete that fails moves
  its entry's due time 10 minutes on (`_RETRY_AFTER_SECS`), so the entries behind it are
  tried on the next ticks; the sweep stops the batch once the background runtime is
  dead. The check runs before each delete, once the background session is acquired, so
  the delete in flight and that session's own setup and teardown come on top. A delete
  the engine refuses does not stop the rest of the batch. An entry is dropped only once
  the record is gone (the engine answered, or it was removed or absent on disk), and
  only if, checked just before the unlink, it still records the due time the sweep read.
  Entries released on another backend wait until it
  is selected again; the first sweep that finds one due for over 7 days
  (`_STRANDED_GRACE_SECS`) logs one warning per backend, once per process, with the count
  and the switch that deletes them, kept until the sweep has drained them. When the hook
  starts while admission is closed for a shutdown or an update, nothing is sent
  (`SessionManager.admission_closed`). The delay is therefore the earliest time a record
  is deleted, not a bound: a backlog, a failed delete or a backend switch moves it to a
  later tick. Only a process running the session cleanup loop sweeps, so a standalone
  `kirocrew run` that ends before its entries are due leaves them for the next process that
  runs the loop, such as the gateway.
- **With the runtime fabric on**, `terminate_session` and `delete_session_record` end a KAS
  session through `kas_session_end_fabric.end`. The engine's delete lists the sessions of
  the folder, to look for sub-agents' sessions below the one it deletes, and keeps the list
  as `<bucket>/.index/index.json`; while that file exists, every engine of the Kiro home
  reads and writes the whole of it at each session start and change. So the session is
  closed instead, and once the engine has let it go (its lease file is gone, or another
  program's) `delete_unheld` removes the record, off the event loop and one at a time. The
  entry is written before the close, due 60 s later, and dropped with the record. The
  engine's delete is sent, without a close, for a record that is not found, for one that
  may have sessions below it (`workflows/` in its bucket, the `kas_subagents` preview on,
  or that preview's helper among the agents its own `session.json` names), and in a folder
  that has the list already: the session's row there holds the first words of the chat, and
  only the engine takes it out. It is also sent after a close the engine refuses. The
  caller waits its usual bound at most, and only for the engine: not for another program
  that has the record or a file of it open. The ending goes on without it until the engine
  has let the session go, however late, or is gone; another program it waits for 5 s. Two
  endings of one session on one engine are one. What an exit cuts off and what another program keeps
  open the sweep deletes. There a record that is held waits for a later tick, behind the
  due ones not tried yet, and is never sent to the engine, and a lease nobody has touched
  for an hour holds nothing.
- **Starting the loop.** `SessionManager.start_pool` always starts the cleanup loop, so a
  gateway that never allocates still runs the boot sandbox reclaim, the periodic sweeps and
  this hook. `get_or_create`, and `open_task_session` when it sets a delay, start it again; the start is
  idempotent. A workflow worker's session comes from `get_or_create`, which starts it.
- **Protection.** An entry has the host delete the record it names, so
  `released-sessions` is a data-home leaf written by Crew's own processes outside the
  sandbox (the gateway, or a standalone `kirocrew run`), registered where
  `panel-dismissals` is: `security/paths_lists._CREW_SECRET_LEAVES`, and in `sandbox`
  `_CREW_HIDDEN_LEAVES`, `_CREW_PRECREATE_HIDDEN_DIR_LEAVES` and `_CREW_NO_ALIAS_LEAVES`.
- **A run inside a sandbox.** A `kirocrew run` an agent starts inside its own sandbox sees
  the masked `released-sessions/`. On Linux the mask is an empty writable mount (tmpfs, or a
  temporary directory as a fallback), so an entry written there would go with the sandbox
  and leave a record no later process deletes. Such a process therefore ends its sessions
  with the delete whatever the delay says: `_release_ending` asks
  `sandbox_launch_mark.launched_in_sandbox()`, which `cli.main()` records before it drops
  the sandbox marker.

Measured against KAS 0.66.22 and 0.66.26, through kiro-cli 2.27.1 and 2.29.0: the close
answers `{}` and leaves `session.json` and `messages.jsonl`; a later prompt makes the engine
hydrate the session from disk; a restarted process loads it and replays the turn; and a
delete sent later by a process started in another directory removes the record. The
committed KAS capture (engine 0.63.3) advertises no `close`.

## Account-identity retirement (identity sweep)

A kiro-backed child authenticates from the CLI credential store as its process
starts and keeps that account for life, so an out-of-band account switch or
logout leaves running children answering turns on the previous account. The
retirement machinery detects and recycles them, in
`session_lifecycle_parts/identity_retirement.py` (`retire_kiro_identity_sessions`,
bound on `SessionLifecycleService`) driven by the per-turn gate in
`chat_turn/account_identity.py` (`_retire_sessions_on_identity_change`), against baselines
owned by `KiroPrerequisiteService`. The dashboard chat turn runs the gate itself
before it acquires its session (`_turn_admit`, in `chat_turn/turn_admission.py`,
through `_settle_live_session` in `chat_turn/live_session_settle.py`),
as the attended caller and before the slot switch lock decides whether the cold
start keeps that lock, and tells its claim so (`identity_checked=True`). Every
other acquire runs it inside the session manager: the dashboard installs it as
`SessionManager.identity_check_before_acquire`
(`chat_turn.account_identity.install_acquire_identity_check`, in both
`start_dashboard` and `start_api_server`, after the baseline seed), and `get_or_create`,
`open_task_session` and `try_acquire` await it first, before they allocate, claim
or take an idle session's lease and before they hold a cold-start permit, which
matters because the sweep collects every permit. The dashboard owns the check
because it needs the `KiroPrerequisiteService` baselines, which only those two
start paths seed, so the manager holds it as an optional callback. A
`SessionManager` built without them (`kirocrew run`, `kirocrew consolidate`, the
eval runner) has no account baseline to compare against and runs every acquire
unchecked, as its spawns run unstamped. `try_acquire` checks before the
lease because a sweep only flags a session someone holds, and it refuses a session
the check flagged (`retire_on_identity_change`) instead of taking it, since a channel
`/compact` or model switch takes its lease and then prompts or reconfigures that
session. It does not evict one: the sweep also flags an idle parent it spared for its
running sub-agents, and an eviction would shut the provider down under them. The next
real turn's claim retires it. Until then the session stays registered, so `has_session`
answers True for a session no reply holds. `is_retiring` (the same exact-key lookup as
`try_acquire`, no alias folding) tells a refused caller which case it has: the ten
channel `/compact` handlers answer a flagged session with
`messaging.commands.COMPACT_ACCOUNT_CHANGED_TEXT` (`COMPACT_ACCOUNT_CHANGED_REPLY_ZH`
on WeCom, Feishu and Weixin), which says the Kiro account changed and the next message
restarts the conversation, not that a reply is still running, and the Discord,
Telegram and Webex model pickers treat it as the retired session they already handle.
So a task-runner step, a workflow agent, a channel turn or `/compact`, a heartbeat or
Slack-thread auto-nudge cycle, a sub-agent completion and an agent cron run (`_acquire_with_model_fallback`
in `slack/gateway_runtime/cron_fire.py`, every `agent_sequence` step included) each check, and an
acquire path added later cannot leave the check out. A warm workflow worker
(`workflows/agent_pool.py`) acquires once and keeps its lease until its last task, so
it never acquires again: before each reused task it runs the check alone
(`run_identity_check`, the same rules as before an acquire) and takes its hard reset
when the check flagged its session (`is_retiring`), so its next task starts on the
current account. A dashboard channel member (`channel.py` `run_channel_agent`) keeps
its lease from spawn to death the same way: it runs the check before each inbox
message and replaces a flagged session through `_reset_busy_session`. An acquire the same task makes
inside an acquire (a won-race retry, a task session's fallback to a dedicated one)
does not check again; a task started meanwhile checks its own, because the marker
(`_ACQUIRING_TASK`) holds a weak reference to the task, not a flag. No check runs
during the final drain (`final_drain_started`: a shutdown or re-exec, when no session outlives the
process); during an update pause it still runs, because `try_acquire` stays open
then and must not take a session the check would retire. A check that raises, or
that has not finished within 30 seconds (`_IDENTITY_CHECK_BEFORE_ACQUIRE_TIMEOUT_SECS`),
is logged and the acquire goes ahead. Giving up the wait does not cancel the sweep,
which runs in a task of its own. An acquire that then cold-starts still queues for a
start permit, so while that sweep holds every permit it waits for the sweep. A sub-agent
that shares its parent's process opens its session on that process
(`runtime.create_session`) and a background one-liner uses `get_bg_session`;
neither acquires through the manager, and the next checked acquire's sweep or
stamp check retires or displaces the runtimes they use. Concurrent acquires share
one check: an acquire that arrives while the installed check is in flight waits for
it and takes its result, because a sweep drains every cold-start permit and the warm
pool and a fan-out would otherwise pay that once per session. It runs its own check
instead when the shared result is empty (a sign-out and an account the reader
cannot identify both read empty), when the store reads another fingerprint,
when a fresh store read since the shared one returned another account
(`KiroPrerequisiteService.identity_read_other_than`, which numbers every fresh read
and keeps the latest run of identical reads, enough to answer exactly however many
reads land in between; the interim latch cannot answer this,
because it ignores reads equal to the baseline, and those are the reads of the account
a pending sweep switched away from), or when, after that read, a claimable Kiro
process has a stamp that proves neither the live account nor another. An acquire that
takes the result still runs the stamp check, since a session can register after the
sweep's scan. Cancelling the acquire that started the shared check does not cancel
it, since it runs in its own task. An acquire that arrives
after the check finished retries an incomplete sweep, as each dashboard chat turn
does, except that on a proven switch between two real accounts a sweep held open only by sessions it flagged completes (`settle_flagged`), so nothing is retried for them; a flagged session is replaced at its own next claim. An unattended acquire normally retries it at most once a minute
(`_PENDING_SWEEP_RETRY_SECS`), because each retry drains every cold-start permit and
empties the warm pool again, and a holdout can keep the sweep pending for hours.
Inside that minute, an acquire that finds no check in flight may take the result of
the last unattended check, which is the only caller that records one. It does so only
while the sweep remains pending under that non-empty reading, the store still reads
it and has not read another account since, and no claimable Kiro process has a stamp
that proves neither the live account nor another, such as an empty stamp, a store or
vault source empty on one side, or an API key that differs on a child that receives the
key. Such a process forces another sweep,
which retires it once idle. A busy companion or background runtime forces that sweep
only once it is idle, because the sweep cannot retire it before then, unless it was
handed a Kiro API key that has been replaced since and both its spawn-time and the live
account readings include the key: the sweep takes that one out of the slot new work
claims (`spawned_on_other_credential`) while the sweep's own account change is still the
pending one. The holder guard
covers both an in-flight result and a
recorded result. It is checked after each store read, since a process can register
during that read. The pending marker is also checked after the recorded result's
store read. The stamp check
still flags a session stamped for another account and displaces such a runtime, without
a sweep. An acquire whose
recorded result no longer holds after the store read waits for any check another acquire
started meanwhile. One whose result still holds returns with it.
`_shared_check_still_covers` refuses an empty reading, so under a sign-out every
acquire still retries an incomplete sweep. The dashboard chat turn still retries on every turn,
except under a sign-out a complete sweep already covered (below). A `cron:` key never claims a warm-pool process
(`bypass_stateless`), so the child that can still hold the previous account is
the cron's own session: a fire whose sub-agents are still running skips the
reset in its `finally`, and the next fire of a `persistent_session` job, or of
the same step of a persistent `agent_sequence` job, reuses that live session. A host where only
crons run has no dashboard turn to retire it. Every caller but the dashboard chat
turn is unattended (`unattended=True`). An empty live fingerprint is never
reconciled and its sweep spares nothing. After a sign-out that is wanted, but a
store the reader cannot identify reads empty on every call, so an unattended
caller sweeping on it would retire every idle kiro-backed session on every acquire,
cancelling idle parents' `spawn_run` children. A cron's own session survives from
one fire to the next mostly while its sub-agents are still running, so retiring
even that one would usually end them.
So an unattended caller sweeps under an empty fingerprint only when
`identity_absence_is_definitive` says the read proved nobody is signed in, and
only until one sweep under that sign-out completes
(`identity_absence_already_swept`; a read that proves anything else starts a
new sign-out). After that sweep nothing that held the old account is left. A
session started since holds no account or brings its own `KIRO_API_KEY` (a
cron job's `env` block), which no sweep spares, so sweeping again would only
cancel its sub-agents. Otherwise it touches no session.
The dashboard chat turn skips that repeat sweep as well, after its stamp check:
under `identity_absence_is_definitive` with `identity_absence_already_swept` it
touches no session, so a send while signed out does not first drain and
cold-start every idle chat. It still sweeps on every turn under an absence the
read did not prove (a social login, an unreadable store), and it runs the first
sweep of each new sign-out, which is what retires a runtime still holding the
account just signed out of.

**Identity fingerprint** (`current_identity_fingerprint`): one string over
every credential source a child may have loaded, each kept as its OWN
component so a failed read drops a component rather than changing one: the
kiro-cli store's hashed stable claims, then `+key:<sha256>` for Kiro CLI's own
`KIRO_API_KEY` (read from the environment, falling back to the data home's
`.env`, as the `whoami` probe does), then `+crew:<digest>` for the Crew vault.
The key and vault components appear only when present, so a host with neither
fingerprints exactly as the store alone. An API-key host keeps no identity row
in the store, and without the key component it read as signed out on every
turn — every dashboard send retired idle sessions and cancelled their
`spawn_run` children. The key joins only a DEFINITIVE store answer
(read and audited with every credential row identified, or no store file at
all). Only a row whose value is a JSON object is a credential row: any other
value, such as the `kirocli:auth:last-forced-refresh-at` timestamp an earlier
login leaves behind, names no login and is ignored. After an unauditable,
unreadable or relocated store read, or one that found a login no stable claim
identifies (a social login), only the key
component is withheld and the fingerprint is exactly what it was before the key
was counted, because a child can authenticate from the store rather than the
key, and a key-only baseline would let a store account switch compare equal. A relocated host
where no kiro-cli store file exists at all (`relocated_store_is_absent`: every
moved data folder is there, and neither they nor the fixed anchors hold the
file) has no such store, so its key counts too: a profile with a redirected Roaming
folder and only an API key otherwise lost its chats' background work on every turn.
The relocated file is looked for and never read, and such a host still proves no
sign-out. A file that appears there later withholds the key again. The look runs only
when there is a key, on its own thread (`RelocatedStoreProbe`): a turn waits one second
for it at most, and while a look at a share that does not answer is stuck, no other one
starts and the key stays withheld.
With each value the service also records whether that read proved nobody is
signed in (`identity_absence_is_definitive`): the value is empty, the store's
answer definitive and from the only store the host can have (every anchor the
store can live at holds a file or `stat` reports it missing, and at most one holds
a file: with both Windows stores present the choice rests on write times that may
not be readable), the API key's `.env` absent or cleanly read, and the Crew vault's
entry map read with no identity entry, or missing. Every source reports a read
it could not complete, or a path it may not look at, as empty too, so an empty
value with any source unread proves nothing.
A child whose per-session env overlay (`extra_env`, e.g. a cron job's `env`
block) names `KIRO_API_KEY` is never spawn-stamped and never spared by the
sweep: the fingerprint reads the gateway's credentials, and that child may have
authenticated as a different account. A spawn stamp proves a wrong account only
through its store or vault component, never its key component: a harness that
strips the key (a Crew-owned KAS relay) is unaffected by a key rotation, which the ordinary
baseline comparison still reports.
**Read sharing**: every store read writes an `invoked` and a terminal SEL audit
row (`kiro_prerequisite.identity_fingerprint`). Status readers (`allow_cached`)
reuse a value read in the last 5 s, and those that miss it together share one
read, shielded so a poll whose client went away cannot cancel it for the others.
A caller acting on the answer (`allow_cached=False`: the turn gate, a probe, a
spawn stamp, the boot seed) always reads the store itself and never joins a read
already in flight, since that read may predate a logout
(`test/test_identity_fingerprint_read_sharing.py`).
Past the 5 s, a status reader still reads the kiro-cli store only when it
changed: `store_identity_fingerprint` keeps the store's last definitive answer
per path with the `(st_ino, st_size, st_mtime_ns, st_ctime_ns)` of
`data.sqlite3`, `-wal` and `-journal`, taken before the read, and reuses it while
that stat is unchanged and the answer is under 60 s old. The vault and API-key
components are read every time. A caller acting on the answer reads the store
and refreshes the kept answer. An answer that is not definitive, or a stat that
cannot be taken, is never kept. The KAS route check
(`kas_route.kiro_cli_signed_out`) reuses the same kept answer. A poll answered
from it reads nothing and writes no audit row. A rewrite that keeps all four
stat fields of every file (two writes inside one tick of the filesystem clock,
a deferred timestamp update, a cached network-filesystem stat) is seen at the
60 s age. A test that rewrites a store and re-reads it expires both caches
(`_expire_identity_cache`).
**Boot-seeded baseline** (`seed_sessions_baseline`): the running-children
baseline is adopted from the store at gateway startup, before anything can
spawn a kiro-backed child, so every child postdates the read. This removes the
once-per-lifetime unset-baseline sweep, whose completion precondition (nothing
busy, nothing mid-start) is routinely unsatisfiable on a live gateway —
retired idle sessions are eagerly respawned by dashboard slots, the next sweep
reads incomplete, and the baseline never advances, recycling healthy children
forever. The seed refuses (keeping the fail-safe sweep) under `assume_ready`,
when a baseline is already recorded, when the identity cannot be fingerprinted
(an unreadable store with no API key, or any store read that is not definitive),
and when the read hangs past a 5s bound.

**Interim latch** (`_maybe_latch_interim_identity`): a bare baseline
comparison is blind to an A→B→A round trip, so any fresh read (status polls,
turn gates, probes) that observes a different account than the baseline arms a
sticky flag forcing the next turn gate to sweep even after the store switches
back. Observations that could be transient read failures refuse to latch —
component LOSS is indistinguishable from a blip, while a component that
appears or changes cannot be one — so an unreadable store can never arm it.
Each qualifying observation also bumps an observation GENERATION; the gate
captures the generation right after its initiating read and hands it back at
reconcile (`note_sessions_reconciled(live, observations_before=...)`), which
keeps the latch armed when a newer observation exists: that account was
observed after the sweep's coverage, and a child spawned under it may be
unstamped and otherwise invisible.

**Spawn-identity stamps**: every spawn site bracket-reads the store
immediately before `start()` and after, and records the account on the
provider (or the shared `AcpRuntime` for demuxed sessions) only when both
reads agree — a disagreement or failed read refuses the stamp, and either read
observing an interim account feeds the latch. Stamps are first-stamp-wins (a
warm-pool provider keeps its fill-time record), the stamp read is shielded
from orphan cleanup by `_starting_pids`, and every stamp await sits under a
teardown guard so cancellation cannot leak a started child. An unstamped
child keeps exactly the pre-stamping protections.

**Live-account spare** (`spawned_under`, inside the sweep): a session or
companion runtime whose spawn stamp EQUALS the live fingerprint — the whole
fingerprint, every component — provably authenticated as the live account and
is skipped by `retire_kiro_identity_sessions`: not retired, not flagged, and
not counted against completeness (the runtime reapers take the fingerprint as
`live=` and apply the same test to their post-conditions). For a child that
never received `KIRO_API_KEY` (a Crew-owned KAS relay and every foreign backend
strip it at spawn; a cli-owned KAS relay is handed it, like kiro-cli) the key component is left out of that comparison, so a key rotation
does not retire its idle parent and cancel its running children. Without it the
sweep retired every kiro-backed idle session and could complete only when
every kiro-backed holder was idle at once, which a busy gateway never is:
each turn re-swept, and an idle parent whose `spawn_run` children were still
running was retired with them — every subagent on the host died as
`AcpProcessDied ... (provider shutdown)` on every turn any chat took.
The spare is the strict converse of the mismatch gate: a mismatch
is proven component-wise (a read can only LOSE components), a spare needs
exact equality, an unstamped child is never spared, and an empty live
fingerprint (unreadable store, and the sign-out path, which sweeps with no
fingerprint on purpose) spares nothing. The sweep's release is pinned to the
runtime it inspected (`release_subagent_runtime(key, expected=runtime)`): it
decides from a snapshot and then waits for the per-parent spawn lock, and a
respawn holding that lock installs a live-stamped replacement under the same
key before letting go, so a pop by key alone would kill the runtime the spare
exists to keep. A release whose pin no longer matches pops nothing, returns
`False`, and leaves the replacement to the post-condition.
A channel member holds its lease for the channel's life (`lifecycle_lease`), so
the sweep always reads it as busy. One stamped with the live account takes the
same spare; one on another account is flagged. A flagged session is refused at its next
claim and replaced on the live account. The turn gate passes `settle_flagged` with
`spare_children` (a proven switch between two real accounts), and then a sweep whose
only holdouts are flagged sessions completes: the pending fingerprint clears and the
gate logs the names at INFO. A busy holder whose own stamp lost a credential component
is not counted as flagged, and after a sign-out or a dropped credential source the
flagged session keeps the sweep incomplete. An incomplete sweep records what it is waiting on (`identity_sweep_waiting_on`:
session keys tagged `busy` or `channel member`, or the runtime that stayed up),
and the turn gate logs it at WARNING so an operator can find the holdout.

**Live-children deferral** (`spare_children`, decided at the async teardown): an
idle parent whose stamp does NOT match the live account but which is still owed
sub-agent work — a child live or queued in memory, admitted into the teardown
fence since it opened, or a durable-only row in the task store; a finished
child's terminal report still delivering (`has_unfinished_report_for`); or a
pending-work term (`has_pending_work_for_async`: a finished child whose report is
not registered yet, a live follow-up watcher) — is not retired on the per-turn
sweep. It is deferred the way a busy session is (flagged
`retire_on_identity_change`, kept in the map, old-account sid cleared, recorded
`<key> (subagents)` so the sweep reports incomplete). The gate fires on every chat
turn and before every other acquire, so without the deferral an idle parent with running children was
retired and its children cancelled as `AcpProcessDied ... (provider shutdown)` on
every turn. The deferred parent is refused its next turn by session
allocation (`retire_on_identity_change`) and evicted by `_evict_stale_session`,
which shuts the parent's provider down WITHOUT `_cancel_parent_children`, so the
children survive and their completions reach the successor under the key.

The decision is made at the ASYNC teardown, not from a probe taken earlier: under
the registry lock a `spare_children` candidate is NOT retired — its teardown
fence is opened (the `_teardown_fence_lock` the admission path records a new child
into before its store write) and it is left registered, so nothing irreversible
happens for it under the lock. Off the loop the sweep asks whether the parent is
still owed work (`_parent_owes_child_work`: a child in memory, in the fence or in
the store, an unfinished report, or a pending-work term); any of them, or a
failed store read, defers it, and the next sweep re-checks. A terminal report's
delivery is bounded by `_ON_DONE_TIMEOUT` (queue plus injection), so a report
deferral ends when that delivery resolves or times out. Only a parent owed
nothing is retired, under a re-taken lock that leaves a successor registered
under the key alone and defers again if a turn took the parent's semaphore during
the read, or if in-memory work appeared meanwhile (`_parent_owes_child_work_now`:
a live or queued child, an in-memory pending-work term, or a report that began
delivering). `remove_if_unclaimed` asks the same two readings at the same two
points. The probe is
side-effect-free (not the teardown `snapshot_teardown_children`, which arms the
delivery gate, clears follow-ups and cancels follow-up watchers).

**Cost of an incomplete deferral.** Without `settle_flagged` (a sign-out, a dropped
credential source, a priority switch) a deferred parent keeps the sweep incomplete
(it is recorded `<key> (subagents)` and the pending fingerprint is NOT cleared),
so the gate re-runs `retire_kiro_identity_sessions` at the next dashboard chat turn,
and at the next acquire the manager checks once a minute has passed since the last
unattended check that left it pending, or sooner when a claimable Kiro process has a
stamp that proves neither the live account nor another, and re-checks that parent. The incomplete sweep is its own trigger. That re-check runs inside the start-permit barrier
(`owner._start_sem.drain()`): the barrier makes the registry scan authoritative
over cold starts, and the off-loop `_parent_owes_child_work` read for each
deferred candidate is awaited while it is held, so each cold start waits behind
that read until the candidates resolve. The deferral is intended to be
SHORT-LIVED relative to a `spawn_run` child: it clears the moment the parent is
either owed nothing — no child, no unfinished report and no pending-work term
(committed and retired) — or takes a turn itself (which retires it through the
`retire_on_identity_change` eviction path). A queued store row is one of those
terms because it is an accepted child the teardown would cancel: it holds the
deferral until the sub-agent refill, the dispatcher for claimable `subagent`
rows, starts it, and from then on it counts as a live child like any other. It is NOT bounded
by a timeout — a parent with a long-running (hours-long) child stays deferred, and
re-checked at each dashboard chat turn and normally at most once a minute by another
acquire for the child's whole life. A claimable Kiro process whose stamp proves neither
the live account nor another causes an earlier retry, because the stamp check cannot
judge it. A busy companion or background runtime does so only once it is idle (unless it
was handed a Kiro API key replaced since and both its spawn-time and the live account
readings include the key: the sweep takes such a runtime out of the slot new work
claims), because the sweep cannot retire it before then. The account change is not
reconciled for that key until then. This is accepted because the alternative the
deferral replaces is worse: without it the parent is retired and its children are
cancelled as `provider shutdown` on EVERY turn, not deferred on every turn. The
per-check cost is kept small — the in-memory and fence checks are synchronous, the
store read runs on the writer thread and only its existence is tested (it lists the
parent's pending rows, the same reading the teardown's own cancel uses, and the
probe answers on the first row), and a childless or
turn-taking parent drops out of the candidate set — but it is a real cost at every retry
on a host that holds a long deferral, and the barrier is held across it. A caller
that wants the account reconciled sooner retires the parent itself (its next turn,
or an explicit close); the sweep does not force the issue while children run.

The deferral is SCOPED by the live fingerprint AND by the parent's own spawn
stamp. `spare_children` defaults to False, so the sign-out path
(`_retire_runtimes_after_sign_out`, which sweeps with no fingerprint) keeps the
cancel behaviour — on sign-out the account is gone, so an idle parent and its
children MUST be retired, or the children keep running on the signed-out
account's in-memory credential. `chat_runner`'s per-turn identity-change sweep
passes `spare_children=bool(live) and not service.identity_component_dropped(live)`:
an empty live fingerprint is an external `kiro-cli logout` (which never reaches
the sign-out handler, so the per-turn sweep is the only path that catches it) or
an unreadable store, and `identity_component_dropped` additionally forces the
cancel path on a PARTIAL loss — a credential source present in the retire
baseline but gone from `live` (a logout that leaves the Crew vault populated, so
the combined fingerprint is still non-empty). Inside the sweep a second,
per-holder check uses the parent's OWN spawn stamp: a parent whose spawn identity
lost a component (`identity_component_dropped(spawn_identity_of(provider), live)`)
is retired and its children cancelled, because the baseline advances only on a
complete sweep and so lags a source added-then-removed inside an incomplete one,
while the spawn stamp is the identity the children actually loaded. So children
are cancelled on sign-out, an empty/unreadable fingerprint, a dropped baseline
component, OR a dropped spawn-stamp component; only a whole switch between two
real accounts defers.

**Per-turn stamp gate** (`flag_identity_stamp_mismatches`, before the
unchanged early-return in the turn gate): a session whose stamp provably
differs from the live account is flagged `retire_on_identity_change` and its
resume sid cleared (mirroring the sweep — the flag makes `close_all` skip the
pointer re-map, so an uncleared sid would survive restart and hand the
replacement child the flagged account's conversation). A proven-mismatch
companion runtime — busy or idle — is displaced out of its claimable slot
(`_subagent_runtimes` / the `_bg` slot) and parked: `_draining_subagent_runtimes`
for companions, the existing `_draining_bg_runtimes` for the background
runtime. Kills happen only on a LATER drain pass, once idle and past a park
grace (`identity_park_grace_remaining`) that outlasts the sub-second window
where a just-claimed runtime still reads idle. The companion drain reap
removes only the entries it actually killed — the kill awaits, and a rebuild
from a pre-await snapshot would drop a concurrently parked runtime from the
only list that still references it. Parked runtimes stay PID-shielded, count
against sweep completeness, and are torn down at `close_all`.

The gate never waits for the background runtime's own start. That start holds
`_bg_runtime_lock` for a second or more, and it runs when the first page of a gateway
start opens, which is when a person's first message passes the gate. While the lock is
held the check of that one runtime is left to `_check_bg_stamp_after_start`: a task that
stands in the lock's queue before the gate returns and before anything else that is ready
runs, so a background session asked for later still finds the runtime checked. One such task waits at a time and compares against
the account the newest caller read.

## Key Behaviors

- **Empty-response recovery ladder** (dashboard chat runner, depth-0 turns
  only): a completed turn with no visible output, no refusal left
  unexplained in-band (`host_refusals._open_refusal_reasons`), and no
  cancellation is treated as a transient provider failure and recovered
  through a bounded three-rung ladder driven by `slot._empty_response_retries`,
  with `slot._empty_episode_productive` carrying one episode-scoped fact the
  counter cannot (rungs 2 and 3 below), and `slot._empty_episode_refused`, set and
  cleared at the same places, a second one: a turn of the episode had a tool call
  blocked and was told why, so every later continuation still says it did not run:
  1. **first empty** → the ORIGINAL message is silently re-queued at the
     front of the slot queue (no visible card). Reached ONLY by a turn with no
     activity — see the productive-turn exclusion below;
  2. **later empties** (the same-message retry also produced nothing) → a
     synthetic continue nudge (`_EMPTY_AUTO_CONTINUE_MSG` — a DIFFERENT
     message, since re-sending the identical prompt tends to reproduce the
     identical empty generation) is queued on the SAME live session, with a
     transcript-visible notice card. The budget is
     `session.empty_response_max_continues` (default 1 — one nudge, notice
     "auto-continuing once"; above 1 consecutive failures keep continuing and
     the notice shows "recovery N of M"). Gated by
     `session.empty_response_auto_continue` (default ON; the gate fails open).
     It gives way like every other continuation: to a Stop on any surface, and to a
     follow-up or steer the user already sent. That is checked when it is queued,
     then by the recovery-replay ledger (`ReplayFamily.NO_REPLY` in
     `dashboard/recovery_replays.py`) at the queue drain and at the turn's consume
     seam, and last when its prompt is about to be sent, where the record is
     forgotten. The ledger also drops it from a chat that moved to another session
     after the turn ran. A continuation that never runs hands its budget and the
     episode's two flags back, whatever took it from the queue: the drain and every
     turn's start forget a record whose entry is gone, so a hard-kill Stop, a rewind
     or an admission sweep needs no refund of its own.
     A continuation is queued only for the conversation that holds the request
     (`_keeps_its_conversation`): not after the turn called `reset_conversation`, nor
     once a cron result bound the chat to another session while the turn streamed. The
     provider-budget and post-compaction continuations ask the same. A turn whose
     last tool call the gateway refused for capacity queues nothing here, and neither
     the provider-budget nor the post-compaction continuation: the L1 retry
     (`_capacity_retry_owed`) continues that turn, and names the call to repeat. A turn
     that only reads Kiro Agent's own turn gets none of the three: it sent no request.
     A Stop hook's `decision: block` instruction is queued behind the continuation, so
     the interrupted request finishes first; a hook that asks again before its
     instruction ran has asked once, and that instruction keeps its place. A
     continuation the runner writes (this one, the post-compaction and the
     provider-budget ones, a promise-only one) is the rest of the turn it continues, so
     it leaves the Stop-hook and refusal-recovery run counts alone and neither cap is
     lifted by it.
     Text the turn showed before its last tool call keeps its own footer, and a turn
     that recorded no such reply attaches none; the continuation's footer covers the
     continuation alone.
     Like rung 3's card, the notice and
     the queued body are split per EPISODE: a continuation that streams nothing
     after a productive turn of the same episode keeps the productive notice
     and `_ACTIVITY_NO_REPLY_CONTINUE_MSG`, never "returned nothing" and
     `_EMPTY_AUTO_CONTINUE_MSG`;
  3. **budget exhausted** (the nudges also produced nothing), or rung 2 gave way to a
     Stop or to the user's own message → terminal notice card
     asking the user to send a message; the counter resets so the next
     genuine user turn gets a fresh budget. The card's sentences are the
     constants in `messaging/empty_turn_copy.py`, shared with the channel
     driver's empty-turn verdict so a channel thread mirrored into the dashboard
     reads one story. The card's wording is cause-aware,
     mirroring rung 2's split, and the split is decided per EPISODE, not per
     turn: the card says the turn ended without a closing reply and that
     completed steps will not re-run whenever THIS turn was productive **or**
     any earlier turn of the same episode was (never "returned nothing", which
     is false for such an episode and — read back by the model via the
     transcript — invites a redo of landed side effects). The episode half is
     what `slot._empty_episode_productive` carries: set at rung 2's productive
     branch, and cleared BOTH beside the counter on a landed turn AND at the start
     of any dispatch the drain did not re-queue as recovery. `_synthetic_payload` is
     true for a CONTINUATION-tagged entry and for an untagged one, which falls through
     to the entry's kind — so the auth-required and poisoned-conversation requeues
     count even though they carry the user's own text. It is false for an
     ORIGINAL-tagged verbatim replay, which only rung 1 queues, and rung 1 requires the
     counter below 1 while the flag is only set with it at 2 or more, so the flag is
     already clear on that path. The second clear keeps
     the flag to its own request: a LATER request's turns must not inherit this
     episode's evidence.

     The episode is deliberately NOT keyed on the two continuation bodies. The
     runner queues other recoveries of its own in the same episode (a post-token
     retry, a compaction continuation, a Stop hook's instruction), and those turns
     are the SAME episode, whose productive first turn has already run its tools, so
     they keep the no-rerun wording instead of inviting a resend. A body test also
     could not be identity on its own, since the bodies are fixed runner-authored
     strings a user can paste. The rest of the split is needed
     because
     the counter cannot separate the two paths that both arrive at 2 (a
     productive turn's `= 2` jump and the plain ladder's two `+= 1` steps), and
     the per-turn `EmptyTurnActivity` is rebuilt every turn, so a productive
     turn whose continuation returns nothing would otherwise be described by
     its empty continuation alone. The predicate is monotone: it can only move
     a card from the counter wording to the productive wording, never back, so
     no already-correct card changes. For an episode that was NEVER productive
     the recovery clause appears only when the counter shows budget was spent,
     and claims only that automatic recovery was attempted — the counter counts
     budget, not which rungs ran (with the auto-continue gate off, give-up
     arrives at one with no auto-continue). Give-up with the counter at zero is
     reachable non-productive only on nested depth>0 turns, where the card
     reports only the empty turn (the gate-off zero-counter path is productive
     by construction and takes the productive wording).

  **A PRODUCTIVE turn never reaches rung 1.** "Empty" at this branch means only
  that the FINAL assistant segment is empty, which is not the same as "the turn
  did nothing": `assistant_text` is reset at every tool boundary, so a turn that
  streamed an answer and then called a tool arrives here with its answer already
  flushed, persisted and on screen, and a tool-only turn arrives here having run
  real side effects. Rung 1 re-queues the user's own message, so for either shape
  it re-executes completed tool calls (a second `send_message`, a second write, a
  second PR) and re-derives an answer the user has already read — observed in the
  field as two consecutive billed `end_turn` turns, each with a preamble and
  successful tool calls, both classified empty and the first verbatim-replayed.
  `chat_utils.EmptyTurnActivity.productive` is the guard: a flushed visible
  segment, a dispatched tool call (a blocked one counts), or thinking. A productive
  turn skips to rung 2,
  which carries `_ACTIVITY_NO_REPLY_CONTINUE_MSG` instead (or
  `_QUIET_END_REFUSED_CONTINUE_MSG` after a refused quiet end, see "Who may end
  quietly", or, before either, `_REFUSED_CALL_NO_REPLY_CONTINUE_MSG` after a blocked
  tool call the model was told about in-band) — the same
  `EMPTY_RESPONSE_RECOVERY_PREFIX` marker (so no new recovery card or locale pair
  is needed) with a body that does NOT claim the turn produced nothing, because
  that body is read by the model and would invite it to redo work whose side
  effects already landed. Its notice card differs for the same reason. The ladder
  bound is unchanged: a productive turn spends the same budget, it simply never
  spends it on a replay. `_produced_visible_output` deliberately does NOT cover
  this case — its narrow meaning (only the mid-turn resets that are not tool
  boundaries: steer cut, compaction, clear, agent switch) is load-bearing for the
  promise-only guard.

  **A turn the engine cancelled by itself is one of these.** A turn that did work
  and came back `cancelled` takes this branch only when nothing stopped it
  (`turn_settle._cancelled_unasked`): no Stop on any surface, no message that took
  the turn over, no close, restart or replaced session, and no cancel or process end
  Kiro Crew sent (`AcpEvent.engine_cancelled` False, see "stopReason Parsing" in
  acp-client.md). It shows the same notice and continues once, never more, whatever
  `session.empty_response_max_continues` allows: that one continuation spends the
  whole episode and is marked on its queue entry. No other automatic prompt follows
  it: the recoveries of a turn that ended by itself ask `cancel_continued`, those of an
  error or a refusal ask `ends_on_error`. Only a Stop hook the person set up can still
  ask for more, within its own cap. An edited entry or a different turn does not inherit the mark.
  It continues only when the transport
  knows the engine ended it (`engine_cancelled` True) and the harness keeps a cancelled
  turn in its conversation (`keeps_history_on_cancel`). Otherwise it shows the give-up
  notice and sends nothing. A cancelled turn that did no work, or whose last segment is
  a reply, stays silent, and so does an observe turn, which sent no prompt
  (`test_engine_cancelled_turn.py`).

  **A terminal directive is not an empty turn.** One directive is a turn's
  intended last act (`session_directive_apply.TERMINAL_DIRECTIVES`): a
  `nothing_to_do` quiet end, the sanctioned way for a turn that ran tools
  and found nothing the user needs to read (a patrol cycle with no change, a
  cron wake with nothing to report) to end without a reply. The runner reads the
  applier's structured `DirectiveOutcome.ends_turn` — set only where the effect
  landed, never derived from the outcome prose — into
  `_terminal_directive_applied`, and the empty-response branch is skipped for
  such a turn: no notice card, no synthetic continuation, no recovery budget
  spent. The tool card's applied outcome (`QUIET_END_OUTCOME_PREFIX` plus the
  model's optional `note`) is the low-key, inspectable record that the turn
  ended on purpose; nothing is rendered as an assistant bubble. A linked Slack
  thread has no tool card, so the reply leg posts that outcome line there as the
  turn's reply, except on a Bot's Heartbeat wake, which mirrors only a real reply
  (see [slack-gateway](slack-gateway.md), "Linked Thread Sync"). A refused
  directive leaves the flag unset so the model
  falls back to a plain-text reply. The turn-end contract the base prompt states
  — a closing text, or `nothing_to_do`, never a bare stop after an ordinary tool
  — is enforced by exactly this asymmetry: the bare stop keeps the ladder.
  Model activity AFTER the terminal directive (a text chunk, another tool call)
  is a contract violation the runner counts and reports once at turn end as a
  privacy-safe WARNING (`Turn-end contract violation`, counts and the directive
  kind only); it does not fail the turn and does not re-arm recovery, because
  re-arming would turn the quiet end the model asked for into a notice card.
  A turn that ends by itself with a tool row after its quiet end marks the newest
  one `meta.quiet_end_settled`, which `is_turn_interrupted` reads as a finished
  turn. A turn cut in that later work has no mark, so the chat still offers Resume.
  Late TEXT is dropped at arrival: not accumulated, not streamed as a
  `chat_chunk`, not persisted as an assistant row, so a quiet end renders no
  assistant bubble whatever the model goes on to say.
  The drop keys on the structured `ends_turn`
  signal, never on the text's wording. Late text that arrives while a
  person's steer is still pending (`slot._pending_steers`) may be their answer,
  so it is held instead: the backend's consumption echo releases it as the
  reply, and every later chunk is kept (codex echoes only at the terminal, so
  there the reply appears at the turn's end instead of streaming); a turn that
  ends without that echo requeues the steer as its own turn, which answers it,
  so the held text stays dropped and counted. Tool calls are never held: the
  text held so far goes out just before the next tool call renders
  (`_release_held_text(before_tool=True)`), so the transcript keeps the model's
  order. Text written before a tool call is the model's work, not the
  placeholder, so it is kept even when the echo never comes; only text with no
  tool call after it is dropped. That is a known trade-off: a turn whose steer
  is requeued keeps the text it wrote before a tool call.
  **A background job's notice is new input.** KAS gives the end of a job that
  finishes while a turn runs to that turn's next model call, so a turn can read
  one after its quiet end. The first reply text or tool call after the notice takes the
  quiet end back (`_ChatTurn.leave_quiet_end`): that text is the reply, the usual
  empty-reply handling applies again, and a later `nothing_to_do` ends the turn
  anew. When nothing but blank text or the backend's placeholder follows the
  notice, the quiet end stands. The event names
  such a notice by its KAS id (`AcpEvent.job_notice`,
  `kas_background_jobs.is_job_notice`), never by its text. A Slack thread's plain
  monitor wake follows the same rule and posts only the text after the notice
  (`DirectiveTracker.restarts_reply`); a turn
  `TurnDriver` runs keeps every text after any steer it took in.
  **The end token.** The `nothing_to_do` result asks the model to reply with
  exactly `session_directive.QUIET_END_TOKEN` and nothing else, so
  the backend's history ends on an assistant message. A history that ends on
  the tool result instead is filled by the backend's alternation repair with a
  self-describing placeholder (`(No assistant response was recorded...)`) that
  the model then copies after each later quiet end, billed every patrol cycle.
  The ACP layer drops the token where the model's text arrives (`acp/end_token.py`,
  see [acp-client](acp-client.md), "Quiet-end token drop"), so the runner never
  sees it: it is not late text, not counted as a contract violation, and a
  refused quiet end whose model wrote it reads as the empty reply it is today.
  **The placeholder at a turn's start.** The model also repeats that
  placeholder as the FIRST text of a later turn (after a quiet end, a
  tool-only turn or an interrupted one), where no `ends_turn` signal exists.
  There the dashboard runner keys on the wording (`messaging/alternation_echo.py`,
  which the channel turn driver shares: [messaging](messaging.md), Layer 2):
  a segment that opens like `(No assistant response was recorded` is held off
  the wire and the window while it could still be that text. It is dropped
  when the segment ends (a tool call, the turn's end) as the whole placeholder,
  and any words after it in the same segment are kept. Every placeholder right
  after the first is dropped too (a filler held for a person's steer, then the
  reply to that steer opening with it), and the words left go through the hold
  again. A segment that stops matching is replayed in order. A turn is judged
  as if the dropped placeholder never came: one whose only text was the
  placeholder gets the usual empty-reply handling, the same as a turn with no
  text at all. A row an
  older build stored with only that text (`is_stored_echo_row`: an assistant
  row, no `variants`, no `meta.file_changes`) keeps its place on disk and is
  sent by `_prepare_messages` with the content U+200B, the say-nothing reply
  the client hides; the sidebar summary (`summarize_rows`), `is_speech_row`,
  the Sessions-list preview and the channel backfill pass over it, and
  Regenerate targets it only when its turn has no other reply, keeping no
  variant of it. The page and the crew window draw no Regenerate for such a
  turn: the reply above it belongs to an older turn and a press re-runs the
  newest one. The backend's own history keeps its placeholder.
  **Who may end quietly.** The applier's one gate is who opened the turn: a
  monitor wake (`_directive_self_wake`) or a headless producer (cron, crew, app,
  task runner — `_directive_user_origin` False) may; a turn a person opened
  (`_directive_user_origin` True, or any channel turn) is REFUSED
  (`QUIET_END_REFUSED_USER_TURN`), so the ladder, Resume and the channel notice
  run as before and a model that dodged a question fails VISIBLY, not silently.
  The runner records the refusal on the turn (`_terminal_directive_refused`),
  and rung 2 then queues `_QUIET_END_REFUSED_CONTINUE_MSG` in place of
  `_ACTIVITY_NO_REPLY_CONTINUE_MSG`: the same marker, with a body that names the
  refusal and asks for a text reply, so the recovery turn answers instead of
  calling the refused `nothing_to_do` again.
  A workflow's turn that Kiro Agent sent no reply to is finished too: it sent no
  prompt, so its notice row (`is_workflow_no_reply_row`) ends it and offers no
  Resume.
  A quiet end is also a FINISHED turn for the interrupted-turn scan: its tail
  (`[nudge, tool…]`) is shape-identical to a gateway that died mid-turn, so
  `state.is_turn_interrupted` and its mirror `selectTurnInterrupted` treat the
  applied directive's tool row (`is_quiet_end_row` / `isQuietEndRow`) as a
  terminator like the Stop card — otherwise every quiet patrol cycle would offer
  Resume and flag the session as interrupted. Two structured facts, both
  required: the row's persisted TRUSTED identity (`meta.tool_name` +
  `meta.mcp_server`, never its title), and `meta.ends_turn = True`, which the
  runner stamps only on the rows of a directive whose `DirectiveOutcome.ends_turn`
  was True (persisted, and patched live over `chat_message_update`) — a refused
  call carries the identity and no flag. And only when it is the turn's LAST
  tool row: a tool row later than it means the model kept working past the
  directive, and a gateway that died in that work must not hide behind it.
  The same scan treats the terminal card a spent retry ladder leaves on a model
  the backend refused for capacity or a rollout (`meta.kind =
  "model_unavailable"`, `is_model_unavailable_row` / `isModelUnavailable`) as a
  terminator: Resume would send the turn back to the refused model, so the card
  offers the model picker instead. It settles only its own turn: a newer opener,
  a drained sub-agent completion (`role="subagent"`) included, is judged as before.
  A sub-agent card written under the assistant role (a restart's orphan notice, a
  report that could not be delivered; `system_notices.is_gateway_subagent_card` /
  `isGatewaySubagentCard`) is no reply, so the same scan looks through it: the
  rows above it say how the turn ended. Every scan that picks the recovery for the
  newest turn reads it that way (the sign-in and other error cards, the repeated
  session start count, the unsent-message resend, the usage-limit wait), so Resume
  never replaces the action an error row asks for.
  The usage-limit wait (`limit_continue.usage_limit_row`) looks through the card only
  when the row carries the gateway's own tag (`meta.subagentCompletion`): a model's
  reply worded like the card is an answer and ends the wait, so the page offers no
  automatic continue past it (`isUntaggedSubagentCard`).
  `test_nothing_to_do_directive.py` pins the two constants against the
  selectors mirror. The Bot chat draws nothing for it: tool rows are
  machinery there
  (`crewmateBubbles.MACHINERY_ROLES`), so the quiet turn leaves that surface
  exactly as it was. The Bot chat drops a `notice` row by an ALLOWLIST of
  machinery `meta.kind`s (`crewmateBubbles.CREWMATE_HIDDEN_NOTICE_KINDS`), never
  by role: the ladder's own cards — the continue and give-up rungs and the
  post-compaction resume — carry `meta.kind = "empty_turn"`
  (`chat_utils.EMPTY_TURN_NOTICE_KIND`), and the automation arm/revision/stop
  refusal (and a person-only directive's refusal) carries `meta.kind = "arm_refusal"`
  (`session_directive_apply.ARM_REFUSAL_NOTICE_KIND`); both are the runtime
  talking about its own machinery, so a person reading a Bot has nothing to
  do with them. Every notice OUTSIDE that allowlist still draws, because it
  names something the person may have to act on (a dropped queued message, a
  model-fallback hint). The refusal still reaches the Bot: it is also
  queued into the Bot's NEXT turn with `chat_utils.AUTOMATION_NOTICE_KIND`,
  so it drains as an `inject` row (never a `user` row shown as the person's own
  bubble) the turn carries, and the Bot can stop and re-arm the loop
  itself. A Bot's worker session (`members.is_crewmate_worker_session`) gets the
  same delivery: nobody reads its transcript, and its Bot learns of it only
  through the worker's own reports, so a refusal it never sees is a lost watch.
  The notice and the delivery cover every arm, revision, stop or project change
  (`set_project`: a running background job, a bad path, a failed save) that did not
  land, whether it was refused, returned an `Error:` or raised. In every other
  session the agent gets one line at the start of its next prompt
  (`refused_request.tell`, in the gateway's own notices), because a `notice` row is never
  replayed to the model and its tool said only "requested". That line, and what a Bot
  reads of a failed project change, is fixed host text chosen by the kind of failure. It
  repeats no path, name or error text, which a repository or another person can have
  written; the notice row does. It also never says that the person knows, because a
  Bot's chat hides that row and a linked Slack thread gets none: it asks the agent to say
  so. It is no other sender's words: a scheduled job's
  report turn keeps the job's mode, and a Slack member keeps their own cards. Each refused
  request gets its own line, so two refused loops are two lines and a third that lands
  arms neither. A project change is the exception: only the newest counts, so a later
  refusal replaces its waiting line, and one that lands, or the person's own, drops it. A
  channel turn's settle takes the lines it read off the queue by their text, so one
  dropped meanwhile leaves the rest settled
  (`queue_drain.read_tab_notices`). A
  turn with no slot (a messaging channel) gets neither, and cannot switch projects.
  `chat_tag`, `chat_rename`, `suggest_followup` and `section_marker` failures past the
  user-origin gate show on their tool row alone. A stop that did
  land is delivered too, in those two kinds of session only, as
  `Automation loop stop applied: <outcome>`
  (`session_directive_apply.STOP_OUTCOME_NOTICE_PREFIX`), because the stop tool
  answers only "requested" and the agent could not otherwise tell a stopped loop
  from a running one. `test_monitor_outcome_reaches_agent.py` pins all of it. That inject row is model-only machinery: the Bot chat hides it
  via `MACHINERY_ROLES` and every other surface suppresses it too
  (the app-sdk registry's `automation_notice_inject` draws nothing), so the raw
  `[Automation notice] …` text never appears as a row beside the refusal's own
  `notice` bar. Regenerate on the answer to that turn refuses
  (`automated_turn_reply`) and removes nothing. The Sessions page keeps drawing
  the `notice` bar as today.
  `ask_question` needs no exemption here: the tool BLOCKS and returns the
  user's answers as its own result, so the turn that asked continues and ends
  with ordinary visible output rather than parking on an unanswered card.

  **Turn-end diagnostics.** The branch emits ONE privacy-safe WARNING per empty
  verdict, after the rung is chosen, naming a closed `cause` and `rung` plus
  booleans: `provider_empty`, `tool_only`, `thinking_only`, `visible_partial`,
  `no_terminal_event`, `synthetic_completion` or `other`
  (`chat_utils.classify_empty_turn`, ranked most-specific first), and `replay` /
  `continue` / `give_up`. `EmptyTurnActivity` carries whether a terminal
  `EVENT_COMPLETE` arrived, whether the provider SYNTHESIZED it, the terminal stop
  reason normalised onto a closed set (`chat_utils.normalize_stop_reason` — an
  omitted reason answers `absent`, which is a distinct observation from a clean
  `end_turn` and must not be laundered into one, and an unrecognised backend
  string answers `other` rather than being echoed), whether text streamed, whether
  a visible segment was flushed at a tool boundary, whether tools ran, whether
  thinking ran, and whether the provider reported ANY billing dimension. Every
  field is a bool or a closed constant by contract: no prompts, responses,
  thinking, tool arguments or results, paths, identities, token counts or costs.
  The predecessor logged only `Empty model response (attempt N)`, which could not
  separate a provider that generated nothing from a turn whose answer a tool
  boundary flushed away from a turn no terminal event ever closed — three faults
  with three different owners, and one field incident hit all three in three
  consecutive attempts.

  Recovery rungs 1–2 skip persistence/consolidation/success-recording (the
  empty turn is never saved) and preserve all other retry budgets. Synthetic
  recovery messages (`_SYNTHETIC_RECOVERY_MSGS`: the post-transient CONTINUE
  instruction and the empty-response nudge) are excluded from the
  genuine-new-turn allowance reset, so a recovery turn can never refresh its
  own budget; on the queue-drain path they classify as **recovery**
  STRUCTURALLY — ``queue_insert`` tags the entry ``kind="synthetic_recovery"``
  and every queue consumer (merge predicate, sub-agent hold, drain-role
  assignment, reset-notice consumption) dispatches on that metadata, never on
  content equality, so classification survives queue transformations and a
  user pasting the recovery text verbatim still classifies as plain user
  speech. The transcript append uses the `inject` role (never `user`, so an
  internal orchestration instruction is never persisted as user-authored
  history or mirrored to linked channels), draining one does not cancel a
  pending synthesis, and the tag is merge-breaking so a nudge is never folded
  into a `[N queued messages merged]` user turn. At `_prompt_depth > 0` the ladder is disabled entirely (terminal
  notice on the first empty) to prevent nested-turn re-queue loops.
- **Leaked tool-call notice** (dashboard chat runner, depth-0 turns only): a turn that ends normally with an invoke block emitted as
  TEXT and zero tool calls executed — the model wrote its invocation into the
  prose channel instead of dispatching it (observed with deferred MCP tools
  whose schema is not yet bound, and with large nested arguments) — surfaces
  a visible notice card and is marked un-landed (no success recording, no
  budget reset, no consolidation), so an unattended monitor/autonudge cycle
  that leaked never lands silently. Detection is machine-shaped
  (`chat_utils.has_leaked_tool_call`): an unquoted invoke open tag plus a
  parameter or close tag, with fenced code blocks and inline code spans
  stripped first so a pasted transcript or explained example never matches;
  the gate (`should_notice_leaked_tool_call`) is claimed ahead of the
  promise-only guard. Deliberately **notice-only** — no continuation is
  queued, because an injected "re-issue that call" would carry runtime
  authority into sessions where the call auto-approves (slot trust, global
  yolo, or a static agent tool allowlist, the last invisible at the runner
  layer, so no fail-closed downgrade condition exists) and the leaked block
  may be untrusted external content the model merely reproduced. A loop loses
  one cycle, visibly, and retries on its own schedule. Scope limit: the
  notice/un-landing applies only to ZERO-tool-call turns — a mixed turn that
  executed tools and then leaked its final dispatch as text lands normally
  (un-landing a turn whose earlier calls had real side effects would
  misdescribe it) and gets its own notice card, worded for that shape:
  the earlier calls were ATTEMPTED and may already have taken effect, so the
  reader is told to check what landed rather than that nothing ran
  (`should_notice_mixed_turn_leak`). Neither card offers a plain re-send as
  the fix: the leaked text stays in the chat's own context and
  the model tends to repeat it, so both say the model wrote the call as text
  and point at a new chat (or a compaction) if it happens again. Nobody reads
  that card on a turn no person started (a cron, monitor, autonudge or sub-agent
  wake, or a turn the agent started itself), so after either card on such a turn
  the chat's next turn carries one note in its pending context
  (`LEAKED_TOOL_CALL_CORRECTION`, source `Kiro Crew`): the last reply wrote a
  tool call as text, it did not run, do not repeat that text. It asks for no
  call to be made, so the notice-only rule above holds, and a note still
  waiting is not queued twice. A turn a person started gets the card alone.
- **Leak dropped at a compaction boundary**: a REAL
  (non-synthesized) mid-turn compaction terminal is a segment boundary, so the
  runner clears `assistant_text` there — text streamed before the
  summarization belongs to the window that was just summarized and must not
  carry into the segment flushed afterwards. Both gates above read that
  accumulator AT TURN END, so a leak that streamed BEFORE the boundary was
  invisible to them and both declined on an empty segment, while the raw
  invoke block had already reached the user (chunks stream to the wire as they
  arrive) and the boundary flushes nothing. The turn then took the
  post-compaction continuation arm precisely BECAUSE the segment was blank, so
  the session showed raw machine syntax followed by "continuing
  automatically", ran no tool, and accounted for neither. The scan therefore
  runs AT the boundary, before the clear, and only the resulting boolean
  travels to turn end (`should_notice_compaction_dropped_leak`); a scan placed
  after the clear reads an empty string and silently restores the defect, which
  is why the ordering carries a source-level ratchet, and the recorded fact
  ACCUMULATES (`or`) so a turn crossing two boundaries does not lose the first
  one's leak to a later clean segment. Strictly notice-only and weaker than both
  siblings: it un-lands nothing and sets no flag a recovery arm reads. Because it
  owns no turn outcome it is evaluated OUTSIDE the `if`/`elif` chain its siblings
  sit in — every arm of that chain owns the outcome and two are recoveries (the
  L1 infrastructure retry, the promise-only guard), and since these gates exclude
  neither shape, an exclusive slot would starve a turn that both dropped a leak
  and needed a recovery. One turn still gets one leak card, enforced by a flag
  the siblings set (`leak_already_noticed`) rather than by position. It needs no
  tool-count gate (that gate protects un-landing, and there is nothing here to
  un-land).
- **Deferred follow-up notice** (dashboard chat runner, which Slack-born turns
  share; depth-0 turns only): a normal turn whose closing two
  sentences promise to come back LATER ("I'll report back when the build
  finishes", "I'll keep an eye on the pipeline") while nothing will wake the
  session gets one notice saying no follow-up is scheduled. "Nothing will wake
  it" means both: no call this turn to a wake-arming tool
  (`chat_utils.WAKE_ARMING_TOOLS`: monitor, cron, hook, spawn, workflow and
  task-runner starts, matched on the bare tool name; `wait` is excluded because
  it blocks inside the turn; a call whose frame names no tool, as on
  claude-agent-acp and opencode, counts as a wake), and `background_wake_absent` proves no active
  monitor loop, attached child run, sub-agent result being delivered, entry
  of any kind waiting in the slot queue (a cron notification, a hook
  continuation), pending follow-up watcher, MCP resource subscription this
  session holds (an unreadable subscription store counts as one), pending
  workflow, pending synthesis or
  enabled cron job this session created or whose runs land in it owns a later
  turn. A probe failure
  answers "something may be scheduled", so the notice never makes a claim the
  runtime could not check. An enabled Stop hook (stored or the agent spec's
  own) also keeps the notice quiet: the hook fires after the ending chain and
  may queue a continuation the chain cannot see yet. Detection (`has_deferred_followup_promise`) needs a
  first-person future commitment followed by a follow-up verb, strips quoted
  code and the `[OPTIONS:]` trailer first, and skips a follow-up gated on the
  person's own next message ("let me know when you're ready and I'll report
  back") or a negated one. Notice-only: the turn may have run tools with side
  effects, and arming a wake on the model's behalf is a cost and authority
  choice this arm does not make. It is an `elif` after the foreground-progress
  notice, so one turn gets at most one of the two.
- **False current-tool-blocker recovery** (dashboard chat runner, depth-0 turns
  only): a normal turn that successfully completed only host-owned read/search/fetch
  preparation tools and then claims that *this turn* exhausted its tool budget or
  can no longer execute tools is not allowed to land as completed work. Kiro Crew
  receives real tool failures through refusal/error/result frames; a call
  lacking a terminal `status=completed` result has no final completion proof
  and remains ineligible. With no such failure and exact completion evidence, that
  self-referential blocker is model-authored rather than a runtime verdict. The
  turn uses the existing promise-only one-shot continuation and non-landing
  accounting, so the next turn tries the pending action instead of asking the user
  to type "continue." One provider-canonical identity and call id are retained per
  dispatch; the id set must exactly equal the final `status=completed` result set.
  Only the fixed non-MCP builtin allow-list is eligible. Its five shared
  read/search/fetch identities come from the host approval gate's proven
  read-only registry; `introspect` and `tool_search` are explicit replay-only
  discovery extensions and do not widen that auto-approval registry. This replay gate
  deliberately does not inherit the separate approval path's `tool_kind`
  classifier: replay can repeat an already completed turn, so it requires a
  positive Kiro-backend capability (declared fail-closed on the provider ABC),
  `tool_identity_trusted=true` minted from an adapter-authored canonical
  tool-name marker (`_meta.kiro.toolName` on the eligible Kiro backend),
  stable canonical identity, host ownership, and final-result proof.
  A familiar non-empty `tool_name` is not provenance. The
  allow-list is specific to Kiro's canonical builtin identities; KAS and other
  selectable backends remain manual until they expose equivalent identities and
  round-trip tests. Agent-influenced ACP `tool_kind`, MCP tools, unknown identity,
  duplicate/missing ids, and every count/status mismatch fail closed. The blocker
  must be a full match of one of the two captured incident statements; other
  wording, appended instructions, or announced actions is ineligible, including
  prose copied from a fetched document. Blocker-adjacent wording that misses the
  exact grammar remains ineligible but emits a text-free WARNING after otherwise
  proven read-only preparation, making recurrence drift observable without
  granting replay authority.
  Recovery is limited to authenticated-human turns and replays that exact
  original user message, captured at runner entry before cancelled-turn,
  subagent-failure, or silent app-context enrichment. Its provenance is
  preserved; model-authored blocker, action text, and injected context never
  become the next prompt or mirrored user speech. This remains safe with static
  `allowedTools`, MCP `autoApprove`, and hook grants: those mechanisms may skip a
  tool approval, but the retried authority is still the user's own request. The
  queued replay preserves the triggering row's validated attachment lists so
  `[attached_file N]` and `[attached_dir N]` markers still resolve losslessly,
  including paths containing whitespace. It carries a distinct structural kind so
  a Stop, follow-up, or steer arriving after enqueue purges it before dispatch and
  resets the one-shot budget. Rebinding the slot to another session while the replay
  waits also purges it and resets that budget. If the single replay ends in the same
  blocker, the spent-budget arm emits a give-up notice and never queues a second replay. No
  host-authored fresh, resumed, or compacted-session context tells the model that
  tools became unavailable or assigns a per-turn tool budget; provider failures
  continue to use their control frames. This remains an interim mitigation for an
  unsupported model self-report, not a diagnosis of a resume-path provider
  failure. Phrasings beyond the two captured full statements deliberately remain
  manual; a new recurrence must be diagnosed before the grammar expands. Any
  identity or completion shape outside the proven allow-list falls through to the
  landed-turn behavior, preventing a completed mutation from being replayed. The
  normal Stop, user-follow-up, pending-steer, approval/refusal,
  and one-shot gates remain unchanged; trusted or global auto-approve sessions
  retain the existing notice-only downgrade.
- **Compaction threshold precedence** (`SessionManager.effective_autocompact_pct`): the session's own override (the context popover slider, `set_autocompact_pct`), else the default the session's crew member declares (`agents.<name>.autocompact_pct`; 0 or a negative value inherits, a positive value is held to the global's 5–90 range at load), else the global `session.autocompact_pct`. The crew is the identity the allocation resolved (`_Session.capability_member`), read against the manager's live `_cfg`, so a config edit reaches running sessions on their next reading and a session with no crew follows the global. The value cannot live in the kiro agent JSON, which kiro-cli rejects on any unknown field. `GET/POST /api/chat/slots/{slot}/autocompact` report it as `agent_pct` with the crew's redacted name as `agent` (both null when none is declared; a slot with no live session answers for the crew its next session starts under, resolved as that session's first turn resolves it (its execution record, else the namespace the slot was stamped in), so a template pick names no crew even when a crew shares its name) so the popover shows which default a cleared slider returns to. GET also reports `harness_managed`: the backend id when the session compacts on its own (a member of `ACP_BACKENDS_HARNESS_MANAGED_COMPACTION`, KAS), else null, read off the live provider's `harness_managed_compaction_backend` or, with no live session, from `select_provider_backend` for the session's next start. GET also reports `manual_compact_unsupported`: the backend id when the session takes no manual `/compact`, else null. The read does not decide this itself: it calls `_manual_compact_unsupported_backend`, the function the turn's manual-`/compact` gate calls, which reads every input itself, so the two cannot disagree. A positively live provider answers for itself (`manual_compact_unsupported_backend`), a Claude Code provider reads null (it compacts natively), and a dead or missing session leaves it to the backend a slash command on the session resolves (`_slash_command_backend`), named when that backend is outside `ACP_BACKENDS_COMPACT`. The popover's **Compact now** control is offered on the chat page only: not in a chat embedded in another page, not in a pane (Split View, a Bot's thread), not in a worker's chat whose conductor is closed, which sends nothing, and not while a question card waits for an answer, since a press would be taken as that answer (it releases a blocking card, and its user row retires a stateless one). It is left out for a named backend. It is held, with the reason on the line under it, while the composer takes no send (disconnected or locked, in the composer's own words), while a response runs or a stop lands, while a send of the chat still awaits the server's confirmation (`selectPendingTurn`: the mark the chat page's send leaves with `startLocalTurn`, which the turn's first frame, its end or a refusal lifts; no timer does), and while the slot's row counts no messages. Otherwise a press sends the chat's own `/compact` as a send that carries nothing of the composer's, so the turn's manual-`/compact` gate (`providers.md`) stays the authority and a control shown in error is answered by that gate's reply. The send names the open chat as its target, so it never starts a new chat, and it reports its own refusal: a refused press leaves no `/compact` row in the transcript, and the reason shows in the refused-press notice above the composer only while that chat is open, titled "Couldn't compact"; a refusal that arrives after the person left that chat is not shown. A Stop that lands while the press still waits for the chat's send revision is not a refusal: the `/compact` row goes and no notice shows. The control has a read of its own, apart from the threshold slider's cached one: it asks the same route once each time the popover opens (no retry) and keeps no answer (`gcTime: 0`), because the answer turns on the chat's agent, harness and live session, which the composer cannot see. While that read is out a placeholder holds the control's place (none where the slider's last read named a backend with no `/compact`); a backend it names draws nothing; any other answer, or a failed read, draws the control. Nothing an earlier open read is drawn or acted on, and the slider's read and writes are untouched. Only while the session follows the global (no override and no agent default, `harnessManagedNoteBackend`), the popover shows a note that the backend compacts on its own and that setting a threshold there compacts sooner, in place of the "Following global" line, and the threshold reads "Set by <backend>" rather than the global's number, because the turn-end gate declines Crew's `/compact` for such a backend at the global threshold and honours an explicit one (the global is not shown as if it applied). The `kirocrew chat` REPL compacts at the same number for the crew its run resolves to.
- **Idle compaction before cache expiry** (`session.idle_compaction`, off by default; `session_idle_compaction.py::IdleCompaction`, held by the coordinator as `CompactionCoordinator.idle`, which owns the timer, the generation check, the live-signal probes and `compact_if_idle`): a dashboard chat that goes quiet is compacted once, a little before its backend's prompt cache expires, so the next turn does not re-send the whole history at the uncached rate. Each idle compaction is an extra model call and loses detail, which the setting's help says.
  - **Lifetime per backend** (`agent_sdk.backends_turns.PROMPT_CACHE_LIFETIMES`): kiro 300 s, codex 1800 s, claude 300 s or 3600 s only when the backend's launch environment names `CLAUDE_CODE_PROMPT_CACHE_TTL` `5m` or `1h` (300 s whenever `FORCE_PROMPT_CACHING_5M=1`), every other backend skipped. The claude launch records the lifetime its final environment named, Crew's own `session.claude_prompt_cache_ttl` default included, as `prompt_cache_lifetime_secs` on its adapter (`ClaudeLaunch` on the per-chat client's `_process_adapter`, `ClaudeHarness` on the shared runtime), and `provider_prompt_cache_lifetime` reads that record (the decision and its cost: [rfc-idle-compaction-before-cache-expiry](../../request-for-change/rfc-idle-compaction-before-cache-expiry.md) section 5.2.1); without one it rebuilds the environment from the gateway environment, then the client's `agent.env` snapshot, then the session's own variables. The timer fires at the lifetime minus 45 s for a lifetime of 600 s or less (255 s on kiro), else at 90% of it (27 minutes on codex, 54 on a one-hour claude cache), counted from the start of the turn's last model request, not from the turn end.
  - **Anchor** (`session_idle_compaction.provider_request_floor`, reading `EssentialDelivery.request_floor`): the provider's prompt delivery records the start of each stream before its send and keeps it only once the stream yields model output (a stream with none, such as `/context`, leaves the previous value, and a stream the caller marks `requests_model=False`, kiro's native `_kiro.dev/commands/execute` path, never moves it), and moves it to the moment a tool call ended once model output follows that end, so it is never later than the last request's start. `arm_after_turn` arms for `floor + fire time - now`; when that is not positive, or the provider has no floor, it arms nothing and logs it.
  - **Arm**: `check_context_usage` calls `IdleCompaction.arm_after_turn`, which arms one per-session timer at turn end, after ending the previous one, when the setting is on, the key is `dashboard:`, the threshold check declined with `below_threshold` or `cooldown` (so a threshold compaction started on this reading is never followed by an idle one), the reading is confirmed and at least `session.idle_compaction_min_context_pct` (default 50, clamped at load to 40 through 90), and the backend's lifetime is known. The timer uses an injectable monotonic clock and scheduler (`CompactionDeps.idle_clock` / `idle_schedule`; default the loop's `call_later`).
  - **Cancel**: every `get_or_create` and `try_acquire` on the key (a claim), every `_advance_session_generation` (reset, recycle, removal), and a config change that leaves the setting off (`config_apply._on_config_change` calls `IdleCompaction.cancel_all`). Each arm takes the next number from one counter shared by every key and records it as the key's generation; a cancel drops the key's entry, so the table holds only keys in an idle stretch. A fire names the generation it was armed with, so a stale fire returns `stale`. A fired timer is consumed before its check runs, and the idle compaction's own `/compact` never reaches `check_context_usage`, so an idle stretch is compacted at most once.
  - **Fire** (`compact_if_idle`): the asynchronous sub-agent probe runs first (an error reads as attached). Then, with no await before the commit: the setting and generation; the coordinator's own gate ladder called as `_gate_rung(..., skip_threshold=True)`, which drops only `below_threshold` and still answers `cc_managed`, `background_compaction`, `compact_unsupported`, `unconfirmed`, `in_progress` and `cooldown`; then `pending_verdict` and `unmanaged`, so the idle trigger never reaches the recycle arm; the minimum context; and the live signals: a held turn permit, a live `turn_owner`, `lifecycle_turn_active`, a non-empty session queue, a recycling marker, `provider.has_active_turn()`, the completion-injection probe, and the dashboard's idle probe (`set_idle_compaction_probe`, installed with the sub-agent probe by `wire_session_subagent_probe`; `dashboard.chat_utils_completion.idle_compaction_blocker` refuses a session with no open tab, a running or reserved slot turn, a starting wake, a slot queue, an open question card, a slot compaction, synthesis or sub-agent delivery in flight (not a synthesis held armed by a person's Stop, which starts nothing until the next turn, or by a Pause all, which starts nothing until Resume all or the member's own Continue), a pending approval naming the slot, an unfinished workflow run for the session (`workflow_service.registry.has_pending_work_for`), or an active auto-nudge or monitor loop due before the prompt cache expires: the manager calls the probe as `probe(key, cache_left_secs)` with the seconds `IdleCompaction._cache_left` reads off the same anchor as the expiry recheck, and the loop refuses when its `next_due_ts` is within them on the dashboard's wall clock, when it has no deadline (`next_due_ts` 0) or when the time left is unknown, so a loop due after expiry lets the chat compact between ticks). A missing or raising probe answers busy. Last, the cache anchor is rechecked (`_cache_expired_ago`): when `provider_request_floor + prompt_cache_lifetime_secs` is no longer in the future on the timers' clock, a callback the event loop delivered late declines as `expired` (the age adds the time the host spent suspended since the arm, `IdleCompactionTimers.suspended_since_arm`, read from `platform_compat.boottime_now` beside the monotonic clock), logged once at INFO, because a compaction after the cache expired saves nothing and its notice would be false; an unreadable floor or lifetime is not read as expiry. Any decline ends the stretch; the next turn re-arms. On success it commits `_set_compacting` with `compaction_triggers[key] = "idle"` and awaits the owner's `_compact_session(key, pct)`, whose arms read the trigger from `compaction_triggers`.
  - **Idle arm of `_compact_session`**: never waits for a held permit (`busy`), never rotates (it runs `native` whatever `session.compaction_method` names), never recycles an unmanaged backend, and never takes `_await_cotenants` or the history-dropping `_restart_held` on a failed in-place `/compact`. It also skips `_reset_still_critical` on a still-critical reading. A reported `failed` status arms the ordinary cooldown and fires the callback with `success=False` and the `compacted_idle` outcome through `_settle_idle_failure`. The dashboard notice says that the idle compaction changed nothing. A user Stop settles through `_settle_cancelled`.

    A `/compact` that reports no terminal status enters `_settle_idle_unconfirmed` with the permit held. `IdleCompaction.quiesce` cancels it through `provider.cancel` and drains a late status through `provider.wait_for_compaction`. `IDLE_COMPACT_CANCEL_ACK_SECS` bounds the cancel acknowledgement at 5 seconds. The drain uses the lower value of `IDLE_COMPACT_DRAIN_SECS` and `compact_wait_timeout_secs()`. This is 10 seconds unless the configured compaction budget is lower. A late `completed` status is success. A late `failed` status is failure. If no terminal arrives, Crew keeps the session, arms the cooldown, reports `unconfirmed`, fires the `compacted_idle` failure callback, and releases the permit. Crew does not tear down or restart the session because those actions can lose conversation history.

    Only a provider whose `compacts_inline` capability is False records an unresolved terminal (`_reports_async_compaction_status`, read through `capabilities_of`; a provider with no capability record records nothing). Of the backends with a prompt-cache lifetime, that is kiro, which reports through `_kiro.dev/compaction/status`. The abandoned compaction can still complete, and the reader that drops its status cannot reach the session, so `CompactionCoordinator.consume_needs_reinjection` also asks the reader (`stale_compaction.take_provider_context_reinjection`): every prompt built while the status is owed carries the session's startup context, because the late `completed` can land in the pre-turn drain after the prompt is built, and one more prompt does after a reader dropped a `completed`. Claude and codex report terminal results inline, so their idle paths record nothing. The quiesce drain runs before the record is set. An abandoned compaction increments the per-reader count at most once. A user Stop records one unresolved terminal when it ends an idle compaction without a terminal. A threshold Stop records nothing.

    The count has no time limit. Every queue reader that consumes or discards `_kiro.dev/compaction/status` applies the count first. This includes prompt dispatch, `wait_for_compaction`, the pre-turn drain, MCP readiness waits, MCP initialization drains, and the dedicated client's steer and initialization drains. While the count is more than zero, the reader discards each compaction status. Each discarded terminal decrements the count. A discarded `failed` status cannot arm `_COMPACTION_FAILED_TURN_BUDGET`. Thus it cannot produce `STOP_REASON_COMPACTION_FAILED` or a later session reset.

    A shared runtime sends a compaction status with no session identifier to each session queue as an ownerless frame. If a handle has an unresolved count, an ownerless terminal decrements it and is discarded. The terminal can belong to a co-tenant, so it can end the debt early. With a zero count, the ownerless frame is yielded and its existing per-turn ownership guards apply.

    A discarded `completed` status clears `_compaction_failed_at` and resets `last_prompt_stats` only when its frame is owned, and every discarded `completed` status advances the reader's delivery generation. `stale_compaction.sync_provider_compaction_delivery` runs at the start of each provider stream. It invalidates essential delivery when a generation changed, and on every stream while a reader behind the provider has an unresolved count, because the stream can consume the late `completed` after the receipt check. The session handle's pre-turn drain is one such reader. A discarded `failed` status changes no turn state.

    `CompactionCoordinator._compact_in_place` reads `provider_has_unresolved_compaction_status` before it takes the turn permit. Its first threshold refusal for each debt logs at WARNING. Later refusals for the same debt log at INFO. It returns `busy` without a send, callback, cooldown, or restart while ownership is unresolved. A later threshold reading retries.

    `stream_command("/compact")` and `compact()` on `AcpProvider` and `AcpSessionProvider` call `stale_compaction.provider_refuses_compaction` first. It consumes, without blocking, the owed statuses that wait on an idle reader: the handle's `_queue`, and the dedicated client's `_buffer` and `_mcp_notifications`. Other frames keep their order, and the notification floors still mark the same frames. A reader inside a turn keeps its frames. A refused `compact()` sends nothing and raises nothing, and the next `wait_for_compaction` returns `{"type": "failed", "summary": UNRESOLVED_COMPACTION_ERROR}` once. The next dispatch drops a refusal that no wait collected. Every channel `/compact` command and hard-threshold compaction follows `compact()` with that wait, so it reports a plain failure, and its exception arm, which calls `discard_conversation`, does not run. A refused `stream_command("/compact")` raises `AcpError`. The dashboard catches this error and appends a terminal error notice. It does not reset the session.

    `AcpClient._reset_state` calls `stale_compaction.clear_stale_compaction_state`, which clears the count, the warning bit and the delivery generation, because a replacement process cannot send the old terminal. A session handle never binds a new native session, and a replacement handle starts at zero.

    If the harness never sends the terminal, Crew compaction stays refused until the session is replaced or the dedicated client's process restarts, and each turn sends the complete essential context. A completion consumed in the pre-turn drain causes one more complete send on the next turn. Statuses still in the process pipe, or held by a pending request, are not read before the refusal. kiro-cli can still start a compaction by itself, although no capture shows it doing so (`agent_sdk/backends_turns.py`). If it starts one while the count is more than zero, the next status reader discards its statuses, and that terminal pays the debt, so Crew compaction resumes. With no such terminal, the context of that session can grow to the provider window. A discarded completion still resets the meter and invalidates essential delivery, but Crew does not surface its status. A drain interrupted by a force Stop settles as `cancelled`. A drain whose key changes hands settles as `absent`. A turn that claims the session while idle compaction holds the permit waits behind it.
  - **Metric**: `kirocrew.context.compactions` carries `trigger` (`threshold` or `idle`), read from `compaction_triggers` by `_fire_compact_callback`.
  - **Computer use**: on every `success=True` call, threshold or idle, compacted, recycled or reset, the `SessionManager` delegate `_fire_compact_callback` (`session_parts/turn_context.py`) calls `computer_use.index.forget_shown(key)` before the callback. It drops the tree lines that session's model was shown and keeps its snapshots, so with `computer_use.refresh_diff` on the next action refresh of each window is the whole tree, never rows changed since lines the compacted conversation may not hold ([computer-use](computer-use.md#a-refresh-that-lists-only-the-changed-rows)). It never creates the shared index.
  - **Notice**: a successful in-place idle compaction reaches the compact callback with outcome `compacted_idle` (`COMPACT_OUTCOME_COMPACTED_IDLE`), which `_fire_compact_callback` picks when the recorded trigger is `idle`. The dashboard row then reads "Compacted at N% while this chat was idle, before its prompt cache expired." A threshold compaction keeps `compacted` and "Auto-compacted at N%."
  - **Restart**: nothing is persisted. A restored session has no timer until its first turn ends, so its idle clock runs from after the restore.
- **Crossing the threshold mid-turn** (`SessionManager.compaction_due_after_turn`, `chat_turn.recovery._notice_compaction_after_turn`): compaction still runs only after a turn ends. A dashboard turn whose reading crosses the effective threshold while it is still working gets, ONCE per turn, at the first tool-result boundary where every tool row above is done and no text segment is pending, one `kind="compaction"` row marked `meta.notice="compact_after_turn"` ("Context at N% (limit M%) — will compact after this turn", rendered by `CompactionCard` from the catalog as a calm info row with a clock glyph). With a rotation method configured (`session.compaction_method` `soft`, read once per turn at admission into `_ChatTurn._rotation_method` and narrowed after the session claim to `""` unless the coordinator would rotate this session: its threshold compaction reaches the method ladder (`SessionManager.reaches_method_ladder`; a Claude backend, a `cc_managed` one, a harness-managed backend such as KAS at the global threshold and a KAS chat the `background_compaction` preview covers never do) and `compaction_seed.supports_seed` accepts its key, `_rotation_method_for_session`), the row carries `meta.compaction_method` (`COMPACT_AFTER_TURN_METHOD_KEY`) naming it for the card and `meta.rotation_method` (`ROTATION_NOTICE_META_KEY`) for replay filtering, and the card says the chat "will be compacted" (`after_turn_rotation`) instead of "summarized": a rotation writes no summary, and "compacted" stays true when `native` runs in its place. With `native`, a method that cannot be read, or a session that always runs `native` (a Claude backend, KAS at the global threshold, a cron-linked or other linked tab), the row carries neither method key. It is a display row only: the model is not told anything and the turn runs on unchanged. `compaction_due_after_turn` reads the gate's own side-effect-free rungs (`CompactionCoordinator._gate_rung`, which `_compaction_gate_decision` delegates to after settling a pending verdict) and changes nothing; it is False while a pending verdict waits (its settlement can arm a cooldown) and on the recycle arm (a restart, not a compaction), so Claude-Code backends, harness-managed backends at the global threshold, uncompactable backends, an unconfirmed reading, a compaction in flight and an active cooldown get no row. Slash-command turns are skipped. The threshold and the end-of-turn trigger are unchanged.
- **Context compaction**: at ≥ configured threshold (`session.autocompact_pct`, default 70%, valid 5–90), compacts **in place** on a member of
  `ACP_BACKENDS_COMPACT` — kiro-cli, claude, codex, opencode, mimocode, goose, pi, copilot and strands, plus KAS,
  whose harness-managed case is the first bullet below. They divide by WHERE
  the
  done signal lands, which is `ACP_BACKENDS_INLINE_COMPACTION`: kiro-cli sends a
  `/compact` **prompt** (`session/prompt` + `_kiro.dev/compaction/status` watch —
  never the string form of `_kiro.dev/commands/execute`, which kiro-cli 2.14.0
  exits rc=0 on) and its result arrives afterwards, while claude, codex, opencode,
  mimocode, goose, pi, copilot and strands finish the whole compaction inside the prompt turn. claude, opencode and mimocode emit no
  status at all, goose emits only a `Compaction complete` chunk, pi only a `Compaction completed` chunk, copilot only a `Compacted conversation history` chunk and strands only a `Conversation compacted` chunk (written by Crew's gate module, which serves the command because the Strands CLI's project-mode ACP parses no slash command: `agent_sdk/gate_extensions/strands/kiro_crew_strands_gate.py`); codex reports the compaction as a `tool_call` pair, marked
  `_meta.contextCompaction` on 1.11.0 and unmarked on 2.2.2 (both translated by
  `_dispatch.parse_codex_compaction_update`; the unmarked shape only for
  `ACP_BACKENDS_UNMARKED_COMPACTION_PAIR`), that arrives before the prompt
  response, so its terminal is read from the stream like kiro-cli's.
  For the two that emit nothing `wait_for_compaction()` answers `completed` from the
  capability
  rather than from the queue — but only when the turn reached its own end
  boundary uncancelled, since a cancelled turn compacted nothing and a false
  `completed` resets the meter AND arms the cooldown. Awaiting the queue for an
  inline member instead spends the full compaction wait budget
  (`COMPACT_WAIT_TIMEOUT_SECS`, raised per host by `session.compact_wait_secs`)
  and then
  recycles a session that had just compacted correctly. That answer lives on the
  WAIT, because every route to a compaction reaches it — the channel entry
  points and the task runner's context-overflow compaction through
  `provider.compact()`, the dashboard `/compact` as a chat turn, the
  autocompact through `stream_command("/compact")`. The coordinator's claude
  arm calls `provider.compact()` without the wait, so it consumes the verdict
  that call captured instead: a `Compacting failed` is a failure there too, and
  a turn that reports no status is settled as a success. Every route passes
  the same budget, resolved in one place: each caller holds the session manager and
  reads `SessionManager.compact_wait_budget_secs()`, which resolves
  `session.compact_wait_secs` from the manager's config (re-adopted on every
  live change, so a standalone `kirocrew run`, which arms no live-config
  watcher, still honours it).

  A backend outside that set takes one of three arms, each a positive
  membership so that an unclassified harness cannot fall into a claim by
  accident:

  Before any of them, a harness-managed (KAS) dashboard chat that the
  background compaction covers
  (`background_compaction_scope.applies`: `session.background_compaction` is on, the default (an old `background_compaction` Feature preview switch is not carried over), the chat is not a
  cron chat, Incognito or Temporary, the autocompact setting is at least 50%,
  the window at least 400K tokens, the session has not fallen back to Crew's
  own compaction, for a failed summary's cooldown or for the rest of its life
  (`fell_back`), and the dashboard's turn end has taken the session on) is declined as `"background_compaction"`, ahead of the
  explicit-threshold rung below: its summary is written in the background and
  the chat switches between two turns
  (`dashboard/chat_turn/background_compaction.py`,
  `rfc-background-compaction.md`), so neither Crew's threshold compaction nor
  the idle trigger compacts it. With the setting off this rung never answers.
  The rung sits before the method ladder, so on a covered chat no
  `session.compaction_method` runs, `soft` included (see Compaction method).

  - `ACP_BACKENDS_HARNESS_MANAGED_COMPACTION` (KAS) is **declined** at the
    global threshold (`"compact_unsupported"`, see the gate ladder below), read
    through `harness_managed_compaction_backend`. KAS is also in
    `ACP_BACKENDS_COMPACT`, so a user's manual `/compact` is served (the session
    handle sends KAS's `_kiro/session/compact` verb), but at the global
    `session.autocompact_pct` Crew leaves it alone: it summarizes on its own
    initiative and its `summarization_completed` frame resets the meter, so
    declining leaves nothing unmanaged. An EXPLICIT threshold changes that
    (`CompactionCoordinator.crew_compacts_harness_managed`): when the session has
    a per-session override (`pct_overrides`, the slider) or its agent declares
    `autocompact_pct`, and the backend is also in `ACP_BACKENDS_COMPACT`, the gate
    does not decline. The reading goes on to the `unconfirmed`, `in_progress` and
    `cooldown` rungs, and Crew compacts at that threshold through
    `_compact_session` and `_compact_in_place` like any member backend. The
    explicit-threshold path also requires the provider's
    `harness_compact_verb_advertised` (the engine listed `_kiro/session/compact`
    at `initialize`); without it the reading is declined as at the global
    threshold. While that compaction runs the key is in `compacting`, so a
    reading taken meanwhile, including one after a summarization KAS ran itself,
    is answered `in_progress`. A `/compact` that fails on this path (KAS refuses
    the verb while its own summarization runs) is not recycled: the failure
    cooldown is armed and the callback reports `success=False`, because KAS's
    own summarization still bounds the context. When that failure carries no
    status from KAS (its wait timed out, or the stream ended or raised before
    KAS answered), KAS may still finish that `/compact`, and the next turn's
    pre-turn drain drops its late frames only after that turn's prompt is
    built. So such a failure also arms the one-shot re-injection flag, at the
    cost of one extra startup context if KAS never finished. A reported
    `failed` (a refusal) arms nothing. KAS runs this `/compact` as one
    summarization call under a fixed engine timeout
    (`KAS_COMPACT_ENGINE_LIMIT_SECS`, 300 s, a mirror of the engine bundle's
    constant), and it loads the session before that timer starts. So on KAS
    alone (`session_compaction_kas_budget`) the compaction runs under
    `max(budget, KAS_COMPACT_ENGINE_LIMIT_SECS + KAS_COMPACT_LOAD_GRACE_SECS)`
    instead of the host budget: a summary the engine finishes a few seconds
    past 300 s counts as a success, and a KAS timeout still reports itself at
    the engine limit. The permit wait keeps the host budget. A KAS failure that
    took at least the engine limit (`failed_by_timeout`: KAS reports its own
    timeout as a plain `failed`, a refusal arrives at once) also arms
    `CompactionState.timeout_backoff`: the gate answers `cooldown` until the
    reading grows `KAS_TIMEOUT_BACKOFF_GROWTH_PCT_POINTS` (10) past the one that
    failed or `KAS_TIMEOUT_BACKOFF_SECS` (30 min) pass, because the next turn
    end would send the same call on a larger context and run out the same
    clock. The entry is bound to the provider it was armed on, so a recycled
    session on the key is not held. Effective compaction or session teardown clears it.
    Every other backend keeps the host budget and the 60 s failure cooldown.
    A member of `ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION` (strands) takes the
    same failure verdict without being harness-managed
    (`SessionCapabilities.keeps_session_on_unhelpful_compaction`): a failed
    automatic `/compact` arms the 60 s cooldown, posts the failed notice once per
    failed try and
    is tried again at the first threshold reading after the cooldown. The
    session, its process and its history stay. Its `/compact` is Crew's gate
    module asking the session's own model for a summary, so it fails whenever
    that one call does, and before Strands joined `ACP_BACKENDS_COMPACT` Crew
    never ended a Strands session at the threshold. Every other member that is
    not harness-managed is restarted there (`_restart_after_failure`). A kept
    session keeps its process, and the Strands worker answers a prompt that
    arrives during a turn with an error. So when the wait for a member's
    `/compact` runs out, the coordinator sends `session/cancel` while the
    stream is still read and waits up to 5 s for the turn's end before it keeps
    the session (`session_compaction_kept_session.run_then_end_own_turn`); a turn that ended with `end_turn`
    in that window is counted as a compaction. A cancel that does not end the
    turn restarts the session, the one case that does. The same
    membership keeps the session in the still-critical case described below (a
    compaction that frees under 5 points at 95% or more): the cooldown
    `_judge_compact_effect` armed stands, the notice is the ordinary
    "Auto-compacted at N%.", and there is no reset. It does not reach a
    rotation: with `session.compaction_method` `soft` a Strands chat is rotated
    at the threshold like every other chat.
    A harness that refuses `/compact` because it has nothing to summarize has not
    failed (`session_compaction_kept_session.nothing_to_compact`; Pi answers with
    the error `Nothing to compact (session too small)` or `Already compacted`).
    The session stays, no failure is announced or counted, and the outcome is
    `"nothing_to_compact"`. The cooldown is armed, so the next turn end does not
    ask again. A critical reading resets nothing either, since a reset would
    lose the conversation. A chat whose recent tool output fills a small window
    so stays full until the person starts a new one. A channel message queued behind
    the `/compact` is woken (`_wake_drains`). A Stop during the `/compact`
    settles as `"cancelled"`.
    A harness-managed backend
    outside `ACP_BACKENDS_COMPACT` stays declined, with or without an explicit
    threshold.
  - `ACP_BACKENDS_CONTEXT_RECYCLE` (deepseek) is **recycled**. Its ACP surface
    carries no compaction of any kind, so declining bounded nothing and the
    context grew toward the harness's own window. `_recycle_unmanaged` reaches
    the same destination a failed compaction already reaches (`_restart_held`),
    on the reason rather than after spending the timeout that proves it: the
    successor starts first and takes the messages queued behind the session, and
    one that cannot start keeps the old session, with a notice that offers no
    `/compact`. Like that restart, it
    is first held by `_await_cotenants` while session-sharing sub-agents run on
    the parent's process; the hold's waiting notices and stop reason do not call
    it a failed compaction, since this arm attempts none. A force Stop that lands
    during the hold makes either restart stale, and the compaction settles
    `cancelled` (cooldown, no recycle). Every failure arm that writes the
    reinjection mark (the failed in-place `/compact`, before its restart or KAS's
    failure verdict, and claude's timed-out `/compact`) reads the Stop again once
    the write returns, so a Stop that lands during the write settles `cancelled`
    as well. The arm falls THROUGH
    the gate rung rather than returning from it, so `unconfirmed`, `in_progress`
    and `cooldown` still run first — an ambiguous reading must not spend a
    recycle. It is the `native` step of the compaction method on such a backend
    (`_run_method_ladder` below): a configured rotation method still runs first,
    since a rotation needs no `/compact`, and the default `native` reaches the
    unmanaged recycle where it always did.
  - A backend in none of the three is **declined and logged at WARNING**, naming
    the missing membership. Declining is the safe action, since the alternative
    ends a conversation and no harness earns that by never having been
    classified, but it is not a settled condition and the log says so. No known
    backend is in this case.

  Every surface that refuses a manual `/compact` picks among three sentences via
  `messaging.commands.compact_refusal_arm`, so a surface supplies wording only and
  cannot disagree with the others about which case a backend is in.

  The
  process and session ID survive, so queued/agentic work continues
  automatically. kiro-cli only: if the in-place compact fails, times out,
  or the provider lacks native support, falls back to the legacy
  **recycle** (kill session; context re-injected via
  `build_session_context()` on next message). When that recycle's
  successor cannot start, the old session is kept. If its `/compact`
  reported no status, kiro-cli may still finish it after the next prompt
  is built, so the kept session arms the one-shot re-injection flag as
  the KAS arm above does; a reported `failed` arms nothing. On claude a timed-out
  compact keeps the session, with the cooldown and the failure callback.
  Once the compaction held the turn semaphore, its `/compact` may already
  be on the wire and claude can still finish it, while the next turn's
  pre-turn drain drops those late frames only after that turn's prompt is
  built. So the timeout then also arms the one-shot re-injection flag, at
  the cost of one extra startup context if claude never finished. A budget
  spent waiting for the semaphore arms nothing. A recycle is never forced
  through a live turn — if the turn semaphore cannot be acquired within
  the budget, the attempt is deferred to the next turn-end check. A
  compaction whose IMMEDIATELY-MEASURED effect verdict (a confirmed reading
  taken right after the attempt, showing a real but < 5-point drop) is still
  ≥ `_POST_COMPACT_RESET_PCT` (95%) escalates to a reset with the native
  resume sid cleared in the same tick as the pop
  (`reset(clear_conversation=True)` via `_reset_still_critical` — promoted
  from the task runner's post-check), except on a member of
  `ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION` (strands), which keeps its
  session and the cooldown. Deferred (next-reading) verdict
  settles are deliberately damping-only: that reading includes the following
  turn's own growth, so it cannot distinguish a failed compaction from a
  successful one regrown by a large turn — it arms the cooldown but never
  resets. The escalation is AWAITED (the `compact_if_needed` seam returns
  `"reset"`), performed BEFORE the compaction callback fires (the callback
  awaits arbitrary surface I/O, and a turn completing inside that window
  must not be erased by a verdict measured before it ran), pins the measured
  session's identity (`expect_session`) so a stale escalation never destroys
  a replacement registered under the same key, and honors `skip_if_busy` (a
  declined reset maps back to `"ok"`; the still-critical session re-attempts
  the whole compact-and-escalate cycle at its next threshold crossing after
  the cooldown, with the mid-stream overflow guard covering the interim).
  The callback then reports the `reset` outcome (`success=True`), and both
  surfaces say the session was reset and starts without the conversation; a
  declined reset reports `compacted`.
  There is no prompt-count fallback on this path — the 40-prompt blind backstop
  belongs to `recycle_background()` alone (see "Context Overflow Protection").
- **Compaction method** (`session.compaction_method`, default `native`): the
  key names what runs. The methods are `COMPACTION_METHODS`: `native` and
  `soft`. The non-Claude branch of `_compact_session` reads the one configured
  value (`CompactionCoordinator._run_method_ladder`): `soft` runs first when it
  is configured, then `native` when `soft` cannot run or would not free enough
  context, so a session at the threshold is compacted by something unless a
  turn still holds the semaphore or a hold starts after the rotation commits
  (the `busy` deferrals below, re-attempted at the next check). With `native`
  the dispatch is the one without a rotation,
  exactly. A KAS dashboard chat background compaction covers
  never reaches the ladder: the gate declines it as `"background_compaction"`
  first, and `reaches_method_ladder` answers False for it, so its turns report
  no rotation. Before the dashboard's turn end takes a session on, and once a
  session falls back to Crew's own compaction, the ladder runs as configured.
  The key is set from Settings > Chat > Advanced (Context group), a
  `SettingsSelect` beside the Auto-Compact Threshold (`ChatPanel.tsx`,
  `configKey="session.compaction_method"`, saved through the panel's
  `optimisticConfigOpts` so the pick shows at once, option labels
  `pages.settings.chatPanel.compaction_method_*` in `en.manual.json`), through
  the dashboard PATCH allowlist (`dashboard/core_config_schema._EDITABLE_CONFIG`, an `enum`
  over `COMPACTION_METHODS`, so a method added to the tuple is writable without
  a second list); the pins are
  `test_compaction_method_config.TestTheSettingIsWritableFromTheDashboard` and
  the `ChatPanel — Context` cases in `SettingsChatPanelCoverage.test.tsx`.
  `native` is the in-place `/compact` above, with its own failure handling (a
  restart, or on KAS the cooldown and `timeout_backoff` above), and ends the
  walk whatever it returns. `soft` is a **rotation** method: it
  takes the turn semaphore under the same `COMPACT_WAIT_TIMEOUT_SECS` budget (a
  held turn returns `"busy"` for the whole walk, since `native` needs the
  semaphore too) and restarts the session ON PURPOSE the way every other
  compaction restart does: with the permit held it reads the Stop counter and
  names itself `turn_owner`, waits in `_await_cotenants` for the sub-agents
  that share the process (stopping them only past `cotenant_wait_secs`), then
  `_restart_held` starts the successor, hands it the turns queued behind the
  hold and recycles the old session. The rotation restarts nothing while its
  KAS session has a running background job, a job's wake is still on its way
  within `WAKE_GRACE_SECS`, or an engine-started turn has not been read. These
  states can deliver a wake or unread turn that starts a new job on the old
  session during the restart handoff. Nor does it restart while the installed
  idle hold (`set_idle_hold`) names the key, the hold `remove_if_unclaimed`
  and the idle sweep read: a Kiro Workflows run works or waits for a person in
  the session's process, or a background job runs there, and the restart
  would end it. `_background_work_held` reads `jobs_held` (the three job
  terms) and `_idle_held_keys()` before the cotenant wait, on every wait poll
  immediately before a deadline stop, and again immediately before
  `_restart_held`. The first read comes before the rotation commits: a hold
  there answers `unavailable` with nothing changed, so `native` runs beside
  the held work as it does when it is the configured method. A hold that
  starts during the wait ends it without stopping a sharing sub-agent and
  answers `busy`; the final read covers a hold that starts after the poll and
  answers `busy` too. `busy` arms no cooldown, so the next check reaches the
  first read again. A Stop during the
  cotenant wait settles
  `cancelled` with no restart and posts its own notice ("ended the compaction
  at N% before it rotated the session", `_AUTO_ROTATION_CANCELLED_NOTICE`,
  which does not say "condensing"). A Stop during the restart posts nothing
  more. The restart's own notice from `_recycle_held` is the rotation's one
  result, and the rotation arms neither the replay window nor the deferred verdict.
  The permit is released only when
  `absorb_orphaned_release` says this task still owns it and `turn_owner`
  still names this task (a hard Stop during the successor's start has already
  released it, and the successor's claim took the Stop's record); that release
  clears `turn_owner` in the same step, as every other holding's release does. After
  acquiring the hold, the coordinator revalidates the session under the
  registry lock and answers `absent` before recycling when the key changed
  owners. The cotenant poll also ends when the key no longer maps to that
  session, so a reset does not wait to the deadline or stop the key's sharing
  sub-agents. The coordinator checks again under the lock right before the
  restart: a reset that is not a Stop (a rewind, a model switch) can replace the
  session during it, and restarting then would recycle the stale session, post a
  rotation notice and arm the verdict on a successor the rotation never
  measured. A successor that fails to start leaves the old session on its key
  with the cooldown armed, and no verdict is armed for it. On a backend with no
  `/compact` (`_compaction_unmanaged_backend`) the rotation passes
  `_restart_held` `uncompactable`, as `_recycle_unmanaged` does, so that failure
  reports `restarted_uncompactable` and its notice offers no `/compact`. The
  successor is registered unclaimed, so its first real turn is still a fresh turn:
  `build_session_replay` re-seeds it from the transcript tail, and no model
  call is spent. The one-shot re-injection flag is not set for a rotation (the
  successor gets full startup context), and `CompactionState.rotating` marks
  the key from the held permit through the cotenant wait and the restart, so the
  `kirocrew.context.compactions` counter (`metrics.events.CONTEXT_COMPACTIONS`)
  counts an intentional rotation as the success
  it is while a failed `/compact` that had to recycle still counts as a
  failure. The counter keeps its `success` and `trigger` labels and adds none,
  so a default config's series is unchanged by the key. The compact
  callback (`CompactCallback`) carries `method` beside `outcome`: a rotation, a
  native summary and a plain recycle reach the dashboard notice writer through
  the same `success=True` call, so the notice names a rotation and what became
  of the history older than the carried tail
  (`session_compaction_methods.SOFT_HISTORY_FATE`: "gone from its memory"
  for `soft`) where the native line says the history is a summary and the
  restart lines say a compaction failed. When `soft` commits, it retires any
  pending `native` keep record before its first notice can consume it. The
  rotation notice speaks of the
  agent's MEMORY, not of the transcript: it opens with the restart lines' "The
  conversation above is still here", since a bare "older history dropped"
  beside an intact transcript reads as a deletion. A rotation IS a recycle to
  the `outcome` arm (`recycled`, or `restarted_uncompactable` on a backend with
  no `/compact`), so the dashboard notice reads `method` first
  and the `outcome` arms only for `native`; the other order would announce a
  failure the user never had. Every compaction notice tied to a rotation method
  carries `meta.rotation_method` (`ROTATION_NOTICE_META_KEY`). This includes the
  after-turn notice for a turn that read the method, the rotation's own outcome,
  its wait for sub-agents, a Stop during that wait, and a failed start inside it.
  The callback names the rotation method because `rotating` spans the hold, and
  the sub-agent wait passes it explicitly.
  Those rows are status for the person: counted by the successor's replay they
  would spend the tail budget the projection charged. The session replay leaves
  marked rows out in both `_merge_candidates` and `_quota_tail_newest_first`
  before applying row quotas and the character budget. A native after-turn notice
  carries no marker and is replayed. Marked rows stay out also when a
  successor's method is set back to `native` before its first turn, so it still
  carries the recent conversation. `is_rotation_notice` requires the whole shape
  the dashboard writes (an `assistant` row, `meta.kind="compaction"` and the key),
  so a client cannot hide its own message by setting the key alone. A native
  notice carries no marker and is always replayed. A rotation that waits for
  sub-agents posts its own waiting line (`_AUTO_ROTATION_WAITING_NOTICE`,
  "waiting for its sub-agents to finish before it rotates"), not the
  restart one, and a sub-agent it stops past the wait reports "stopped
  when an auto-compaction rotated the session" where a `native` restart's
  reports "stopped at a context restart". The channel notice writer has
  no rotation line: a channel session never rotates (the rotation needs the
  dashboard's seed probe, which refuses every channel key), so it only ever
  reports `native`.
  Before running, the rotation is judged like the in-place verdict:
  `project_pct_after(window, carried, overhead)` with `carried` = the
  successor's own replay tail, `context_assembly.replay.replay_budget_chars(window)`
  estimated at 4 chars/token (80K chars at the 1M reference, 16K on a 200K
  model, the window over the reference clamped to [0.2, 1.0] by
  `replay.replay_scale`, the same factor the replay's per-row inject ceiling
  shrinks by) and `overhead` =
  `context_assembly.budget.startup_context_chars(window)`. The startup figure
  counts every capped block the fresh builder admits from the same resolver:
  `base`, `lessons_startup`, `prefs_startup`, `skills`,
  `project_skill_bodies` and `steering`. The first cap is the Crew-owned
  discretionary pool. Fixed framing with no separate cap spends that pool.
  A member-owned session also adds
  `context_assembly.member.essential_envelope_cap(0)`, the fixed member
  envelope ceiling its fit functions read. The rotation resolves the startup
  caps and member envelope in one worker-thread call before the loop performs
  the arithmetic. The generated-prompt allowance
  remains outside the projection because the coordinator does not retain the
  builder's project and template inputs. The replay tail is charged separately.
  Uncapped per-turn blocks added by `build_message` and provider overhead are
  read by the successor's first confirmed reading in the deferred verdict below.
  A projection that does not land at least
  `_COMPACT_MIN_EFFECT_PCT_POINTS` under the session's threshold is
  `insufficient`; an unknown window (a provider reporting 0) or a session the
  dashboard holds no transcript for is `unavailable`. Availability is answered
  before the projection, by the seed probe (`CompactionState.seed_probe`): the dashboard
  replay is the only thing that re-seeds a rotated successor, so a `soft`
  recycle of a cron, hook, subagent or channel session would come back with no
  turns at all (and a Slack thread's own fresh-session bootstrap is a model
  call, which `soft` exists to avoid). The dashboard installs the one probe,
  `compaction_seed.supports_seed` bound to its state
  (`SessionManager.set_compaction_seed_probe`, from
  `wire_session_compact_callback`); it finds the key's open tab by the name
  the dashboard published for it (`session_surface.dashboard_tab_name`, which
  names a task-review tab `task-review-<token>`), else through
  `dashboard_slot_key`, and answers True only when both
  `slot_ownership.own_session_key(slot)` and
  `chat_utils.slot_history_key(slot)` are that exact key. The compact
  callback `_on_compacted` and `_on_compacting_changed` find a rotation's tab
  the way they find every session notice's (`session_events._displaying_slot`),
  so a rotation's notices, its context-bar reset and its compacting state reach
  the tab that shows the session, a task-review tab included. The idle check
  (`idle_compaction_blocker`) keeps `dashboard_slot_key`: an idle compaction
  never rotates. This positive
  test admits an ordinary `dashboard:<slot>` key
  and the `taskrunner:<task_id>:chat:<token>` key minted for a task-review tab.
  It refuses channel keys before lookup. A channel-born tab the dashboard could
  not bind is also refused. It runs under `dashboard:<name>` but writes the
  channel transcript, so replaying its session key would not carry that history
  and it keeps `native`. It refuses cron, hook, subagent, workflow and other
  externally linked keys even when `dashboard_slot_key` maps them to an open
  tab. A key with no tab is also refused. Either refusal hands the turn to
  `native`. A rotation that RAISES while the key still maps
  to the session the walk started with is logged at WARNING and counts as
  `unavailable`, so the promise that `native` runs last holds whatever a
  rotation does before the restart. Once the key maps to another session (the
  successor started, then `_recycle_held` raised), the exception propagates
  and `_compact_session` reports `failed`, as it does when the native restart
  raises: `native` never runs on the replaced session.
  There is deliberately no config key sizing the carried tail: the tail the
  successor replays and the tail the projection charges come from
  `context_assembly.replay.replay_budget_chars`. After `rotate` gets a
  `recycled` result, it records the projection's window on the successor's
  `_Session.rotation_replay_window`. The successor cannot run first:
  `_restart_held` releases its lease in the last synchronous step before it
  returns to `rotate`. On the first cold-start replay,
  `SessionManager.rotation_replay_owed` reads that window without clearing.
  `_session_replay_history` passes it to `build_session_replay` on the builder
  path; the legacy arm passes it through `_build_history_prefix`. Both pass
  `clip_newest=True`. `build_session_replay` redacts and folds content before
  an inject cap can cut it. After the cap, `replay_text` formats the role and
  content as one line, then runs that line through the later prompt path's
  transforms before measuring it. The builder render applies sender-tag and
  context-payload neutralization. The legacy render applies structural-marker
  neutralization only. `replay_text` sizes the newest-row and inject clips with
  the rendered truncation mark, so the carried tail never exceeds the figure
  the projection charged, even when `window_for_provider_client` cannot resolve
  the successor's live window. The final whole-replay transforms and both
  prompt-path neutralizers still run, but the rotation path has already applied
  the transforms for its path. A cut therefore cannot hide a credential or
  marker from the final passes. `consume_first_turn_history_owed` clears the
  field after
  the provider keeps that history or a reset drops it.
  `_Session.adopt_provider` clears it on a provider swap. The field lives
  on the session record, so a context-cap trim or teardown discards it with that
  session. Every other replay follows the ordinary path: the builder uses the
  live window, the legacy path passes no window, and both carry the newest row
  whole. `_ChatTurn._rotation_method` feeds only the mid-turn notice described
  above. A rotation is judged BEFORE it runs, by that projection, and the
  projection omits provider-side overhead the real usage
  figure includes; so a rotation also arms the same deferred verdict the
  native path uses (`pending_verdict[key]` = the pre-rotation reading), and
  the successor's first confirmed reading settles it in
  `_compaction_gate_decision`: the ledger entry is emitted and
  `_judge_compact_effect` arms the failure cooldown when the rotation freed
  less than `_COMPACT_MIN_EFFECT_PCT_POINTS`, exactly as for `native`. That
  reading includes the successor's first turn, which is why it only damps: the
  next walk after the cooldown may rotate again. The Claude and `cc_managed`
  branches are untouched: the method is a kiro path, selected positively. An
  idle compaction (`session.idle_compaction`) never rotates: a rotation is a
  restart, and the idle trigger takes only the non-destructive branch, so
  `_run_method_ladder` runs `native` for it whatever the configured method.
  Every attempted method logs one INFO line with its outcome. The arithmetic
  lives in `session_compaction_methods.py` (pure functions, no I/O), the
  ladder and the rotation itself (`run_method_ladder`, `try_rotation`, `rotate`)
  in `session_compaction_rotation.py`, which the coordinator binds as
  `_run_method_ladder` and `_rotate`; the method
  names are owned by `config/sections_defaults.py` (`COMPACTION_METHODS`,
  served by the `config.sections` facade) and a config
  naming an unknown method is normalized to the default at load.
- **Circuit breaker**: force-resets session after 5 consecutive failures.
- **Dead provider detection**: `get_or_create()` checks `provider.is_alive()`
  on the fast path. If the backing process died (crash, SIGKILL, orphan
  cleanup), the stale session entry is removed and a fresh cold-start
  occurs with `is_new=True` — ensuring full context re-injection. Without
  this, the context builder would see `is_new=False` and skip episodic
  memory, leaving the new ACP process with zero history.
- **Per-session semaphore**: serializes concurrent messages on the same
  thread key. `get_or_create()` acquires; caller must `release()` when done.
  This includes named workflow steps: retaining conversation state requires
  `release(cleanup=False)`, not retaining the semaphore between calls.
- **Post-semaphore revalidation** (`_reacquire_and_validate`): the per-session
  semaphore may be held for a full turn, so it is ALWAYS acquired with the
  global `self._lock` RELEASED (pinning the lock across that wait would freeze
  session creation for every key and reintroduce a lock-ordering deadlock).
  Because a session can be recycled/removed or its backing process can die
  while a caller waits on the semaphore, every reuse path re-checks identity +
  liveness AFTER acquiring it, through the single shared helper
  `_reacquire_and_validate(key, sess, reservation=...)`. Its contract: it returns `True` with
  the semaphore **still held** (caller MUST `release`), or `False` having
  **already released** it (session went stale — caller evicts via
  `_evict_stale_session` and cold-starts), or raises `SessionEndingError`
  having **already released** it when the key's ending fence is up or the
  caller's reservation was invalidated by one (see the per-key ending fence
  below; `get_or_create` turns that into a wait for the lift and a fresh
  allocation, `open_task_session` surfaces it). Cancellation while parked on
  `self._lock` after the acquire releases the semaphore before propagating, so
  the key never stays permanently locked. The helper records itself as the
  permit's holder (`turn_owner`) the moment the acquire completes, before the
  lock wait: a teardown that pops the session during that wait records this task
  as the orphaned holder and releases the permit to wake the parked claimants,
  so the refusal paths give the permit back through `_release_reacquired`,
  which absorbs that record (`absorb_orphaned_release`) instead of releasing a
  second time when the session is no longer registered, and which clears
  `turn_owner` whichever way the permit goes back. Every teardown verb that pops
  a session (`reset`, `discard_conversation`, `remove`, `destroy`,
  `_evict_stale_session`, and `get_or_create`'s own dead-provider eviction) settles the popped permit through one helper,
  `retire_turn_permit`, in the same lock hold as the pop: it records a named
  holder, clears `turn_owner` and wakes the parked claimants only then. A locked permit with no named
  holder was just handed to a claimant that has not run yet; that claimant
  gives it back itself, so the helper leaves it alone. The helper also ends the
  holder's agent-budget count (`claims.end_turn_claim`), but only a count that
  task took: `claims._TAKEN` records each count against the task that took it
  (`_budget_claim`, `try_acquire`), and the permit holder's record drops when its
  lease is released, so a compaction or recycle holder, which took none, ends no
  other task's count. A recorded holder stays
  recorded across later teardowns of the key (none of them clears
  `orphaned_holders`) until its owed release is absorbed or the same task
  adopts the successor's permit (`adopt_turn`). Every holder that releases
  its permit directly rather than by key (the compaction and background
  recycle paths) asks `absorb_orphaned_release` first. The three compaction
  restarts (`_compact_in_place`, `_recycle_unmanaged` and the rotation's
  `rotate`) claim their successor while they hold the old permit, and that
  claim's `adopt_turn` takes a Stop's record, so they also release only while
  `turn_owner` still names them. Liveness uses
  `_provider_effectively_alive` (a dead Claude-Code `per_session` process
  counts as alive — it reconnects lazily on the next `stream()`).
  Consolidating this acquire→relock→revalidate dance in ONE place is
  deliberate: a divergent copy is exactly how the stale-provider bug class gets
  reintroduced. ALL three multiplexing reuse paths route through it — the
  `get_or_create` fast path, its won-by-another-coroutine race path, and
  `open_task_session` (both its fast path AND its lost-race branch, where a task
  step that loses the registration race would otherwise wait a turn on the
  winner's semaphore and be multiplexed onto a recycled/dead runtime). A stale
  winner triggers a bounded cold-start retry (`_WON_RACE_MAX_RETRIES`).
  `open_task_session` dispatches on the same membership rule `get_bg_session`
  uses (`_bg_backend_supports_runtime`): a backend outside
  `ACP_BACKENDS_ACP_RUNTIME` has no shared runtime to open a per-step session on,
  so it gets a dedicated per-session provider through `get_or_create`. A KAS
  run runtime whose recorded engine fails `engine_shares_chats` (below
  `KAS_CHAT_SHARING_MIN_ENGINE`, or unread) takes the same dedicated path, so a
  task session gets its own process below the floor every other KAS
  multi-session path reads. The
  only bare `semaphore.acquire()` sites are: the helper itself; a
  brand-new session the caller just created and registered (no recycle window);
  and `try_acquire` (a non-blocking, no-`await`-suspension atomic take used by
  out-of-band `/compact`, which returns `False` on contention rather than
  waiting, so it has no stale-while-waiting window). Both creation paths await
  between registering a brand-new session and taking its permit (the scratch
  index, the start record), so the record carries `registering_task` until that
  take, and `try_acquire` returns `False` while that task runs: the session is
  the starting turn's, and a channel command or a live dashboard config push
  that took the free permit there would act on it before that turn does. Both
  also keep `registered_by`, a weak reference to that task, after the take: it
  names the allocation that registered the session, which is how a closed
  respawn tells its own successor from one a concurrent start won with.
- **Agent-model resolution cache** (`_resolve_agent_model`, class-level
  `_agent_model_cache`): the per-agent model pin resolved from agent JSON is
  cached but invalidated on BOTH the agents-dir mtime changing (a new agent
  JSON appearing bumps the dir mtime) AND a TTL (`_AGENT_MODEL_CACHE_TTL`, for
  in-place edits that leave the dir mtime unchanged). Without invalidation an
  early `"auto"` miss (agent JSON not yet present) would be pinned forever, so a
  later create/edit of the agent config would never be observed. The scan reads
  each spec through `agent_discovery._read_agent_spec`, the hardened reader that
  module documents as the one reader for both agent scopes: `~/.kiro/agents` is
  user-writable and shared with kiro-cli, so the read is size-capped and refuses
  a link resolving onto a sensitive target rather than resolving a model out of
  whatever the link names. A refused spec is skipped like a malformed one, so
  the resolution falls through to `"auto"` exactly as an absent spec does.
- **Idle cleanup**: expires sessions after `session.timeout_secs` (default
  60min) since the later of `last_used` and the provider's per-session
  `session_activity_at` monotonic stamp, with the latter capped at one timeout
  window after `last_used`. `session.last_used` is refreshed on every acquire
  and on a successful `release(key)`. Passive traffic can therefore defer idle
  expiration by at most one additional idle window. Beyond two windows since
  the last dispatched turn, passive traffic alone no longer prevents expiration
  on the next sweep. This bounds retention because frames can come from a
  looping backend and do not establish finite work. The runtime stamps with
  `time.monotonic()` in `acp/runtime_reader_loop.py`, but not for a re-sent
  state frame (`session_frame_queue.is_resent_state`: a KAS `_kiro/mcp/status`,
  `_kiro/tools/didChange`, `config_option_update` or `context_usage`
  `session_info_update`), which the engine sends to idle sessions whenever
  anything changes; the sweep reads
  `CleanupDeps.monotonic` (`session_cleanup.py`), which
  `session_parts/sweeps.py` wires to the same clock.
  Providers without a numeric
  stamp use `last_used` alone. Busy-turn, attached-subagent, pending-injection
  and harness-background launch guards apply independently on both axes; their
  work evidence is separate from the passive-frame clock. Ordinary session-tagged frames can
  arrive without an attached child or a tracked harness-background launch;
  those frames receive only the bounded idle grace. Never expires the
  persistent keys (`_hb`, and `_bg` on a backend without the shared runtime). Dashboard per-tab sessions
  (`dashboard:{slot_key}`) idle-expire like any other session. A Bot's worker
  session is one of them: its process is released, its conversation resumes on
  the next send, and `session_status` reports it as `process: released`.
  A session whose turn was admitted but has not yet taken it is not idle: the
  sweep asks the owner's `turn_waiting(key)` seam (`session_idle_clock.turn_waiting`)
  in its scan and again before it acts, and skips a key it names. The dashboard
  (`session_events._turn_waiting`) names a key while its tab's
  `_active_turn_session_key` equals it: `_turn_admit` sets that marker before its
  first await and `_turn_release_session` clears it in the turn's `finally`, so
  once the turn ends by any path the session is judged as before, at the same
  limit. `test_session_idle_busy_guard.py::TestIdleSweepKeepsATurnWaitingToStart`
  pins it.
  After a reset on the idle clock (not an orphan reap) the sweep calls the
  owner's `on_idle_expired(key)` seam. The dashboard
  (`session_events._on_idle_expired`) logs the expiry at ERROR and appends the
  "failed before it started" error row (without `meta.turn_failed`) only when the open
  tab's runner is admitting a turn onto `key` itself (`_active_turn_session_key`,
  published once a turn is past fair admission and the background-turn permit,
  cleared when it ends) and its newest row is an unanswered turn opener whose
  `ts` is more than a minute old (`_STALLED_TURN_SECS`): that turn has not taken
  its session in all that time. A queued placeholder and assistant system
  notices are looked through; any other row, the empty-response `notice`
  included, answers the opener. A queued turn, a turn on another session, or a
  younger or unparseable opener gets nothing. No waiting turn is cancelled, so
  a stalled turn that recovers later still replies, under the row, and an
  OpenAI-compatible reader of that turn reports the reply, not the row.
  `session.automated_idle_timeout_secs` (default 0, off) is the timeout for a
  session whose last turn automation started: `release(key)` stamps
  `_Session.last_turn_automated` from `session_idle_clock.turn_was_automated()`,
  which reads the releasing turn's declared trigger
  (`metrics.usage_attrs.current_trigger`) and is true only for a declared
  trigger other than `user`, so a context that declared none keeps
  `session.timeout_secs`. A release that ends no turn runs inside
  `session_idle_clock.releasing_without_a_turn()` and leaves the mark as the last turn set it: the
  eager start's release of a session another creator already registered (the
  `not is_new` branch of `_spawn_admitted_prefetch`). The flag covers that one
  release only: `release` reads and clears it first, so the observer and queue
  drains it schedules run their turns with it off. A Slack thread's auto-nudge wake
  (`_fire_slack_nudge`) declares `monitor` for its turn and restores the
  caller's trigger after it; a Discord or Webex DM nudge, the first admitted
  turn of its `turn_ceiling.generated_turn` span (`claim_generated_turn`),
  declares `monitor` inside its admitted run, while admission still charges it
  as before. `session_idle_clock.idle_limit` applies it only when
  it is shorter than `session.timeout_secs`, and the passive-frame grace above is
  then one window of that shorter timeout. A person's next turn clears the
  stamp. The sweep reads the value at every pass; with `session.timeout_secs`
  at 0 the sweep does not run, so it has no effect.
  **Hibernation** ends a resumable session's resident copy before that timeout.
  `session_idle_clock.hibernate_limit` caps the limit the sweep applies to a session
  served by KAS (positive identity):

  | Session | On a process of its own | On a shared process |
  |---|---|---|
  | A person's (last turn not automated), or an app's own (`owning_app`) | 3600 s (`PERSON_HIBERNATE_AFTER_SECS`) | 3600 s |
  | Any other whose last turn was automated (a worker, a wake) | 60 s (`AUTOMATED_HIBERNATE_AFTER_SECS`) | 1800 s (`SHARED_HIBERNATE_AFTER_SECS`) |
  | A sub-agent kept for `spawn_continue`, whose runs declare no trigger | 300 s (`HIBERNATE_AFTER_SECS`) | 1800 s |

  3600 s is the default `session.timeout_secs`, so with that default a person's chat
  ends when it does with the fabric off and never hibernates; a longer timeout still
  lets one with Crew's servers only leave its process after an hour, and defers only
  the expiry. A session no
  later start can resume keeps `session.timeout_secs` (`session_hibernate.resumable`,
  the `resumable` fact of `fabric_session_verdict`): an incognito or temporary one,
  and any stateless key (`session_parts/policy.py`: a side chat, a reply thread, a
  cron, task or workflow run, a sub-agent) unless it is continuable. Its next start
  skips `session/load`, so ending it early would lose what it was told. A
  background session leaves a shared process later than one of its own because there
  it holds a few MB, while leaving costs a `session/close` on the busy node
  thread and coming back a `session/load` through the start queues. The 60 s is not
  0: the clock counts backend frames only up to one window past the last turn, so
  at 0 a session whose engine still works after the turn would be closed mid-work.
  A session that holds live work never hibernates (`session_hibernate.limit_for`,
  `keeps_resident`): one whose harness launched background work (any age; the
  hold bounds only the ordinary expiry) or whose slot has an active monitor loop
  keeps the ordinary timeout and hold, and a probe that cannot answer keeps it
  too. So does one that carries an MCP server other than Kiro Crew's own
  (`session_hibernate.holds_tool_state`, read from the session's own MCP report, in
  memory): such a server may keep state in its process or per connection, which the end
  loses and `session/load` does not bring back. So a worker with Crew's servers only
  leaves early and one given a server of the person's does not. So does a session bound to a remote workspace
  (`session_hibernate.workspace_hold`): its runtime holds the guest worker, relay
  and Git proxy, and ending the runtime stops them and every command the worker
  still runs. Bound means its runtime works in a remote workspace now
  (`session_environment.remote_workspace_for`) or its durable choice names a
  profile (`session_runs_remotely`); it keeps the ordinary timeout, as every chat
  does with the fabric off. The choice is read only for a session whose bound
  marker remains (`SessionEnvironmentChoices.may_be_bound`, one stat; every row
  is written after its marker), so the sweep reads no choices store for a chat never
  bound. The two facts that can read a file, `resumable` and `workspace_hold`, are asked
  off the event loop after the scan let the registry lock go
  (`session_hibernate.held_on_disk`), only of the candidates hibernation alone would end. A session whose marker remains counts as
  bound when the store cannot be read; a never-bound session is local either way.
  The scan asks these holds only of a session idle past its hibernation limit
  (`limit_for` with the scan's `now`): one that is not is not idle past the
  ordinary timeout either, so the answer is the same. A turn, an open approval
  included, holds the semaphore, which the sweep skips before it asks. The act
  is the ordinary `reset`: on a shared process the session is
  evicted with `session/close` and its lease returned (the process dies with its
  last holder; an unconfirmed close closes the process to joins instead of
  freeing room), on a process of its own the process ends. The session map
  still names the session id, so the next message resumes it with `session/load`
  and nothing is shown. That message's prompt tells the model once that its tool
  processes were stopped and started again (`session_hibernate.return_note`), unless the
  ordinary timeout passed first or the key starts a new conversation. One sweep ends every expired tenant of a shared process:
  ending one makes the engine send frames to its co-tenants, so once the sweep
  has ended a tenant of a shared chat process, a co-tenant on that same runtime
  is re-read with the frame stamp its scan saw (`session_hibernate.recheck_activity`);
  a turn, read live, still keeps it. The EXPIRY is not run early: `session_hibernate.defer_expiry`
  records its last activity, and `expire_hibernated` fires
  `on_session_expire` at a later sweep once the ordinary limit in force at that sweep
  has passed (one a turn was already admitted onto waits for a later sweep), unless the
  session came back first. Incognito and temporary sessions, and every other
  harness, keep the ordinary limit. There is no setting: with the runtime fabric off
  (`edition_locks.runtime_fabric_on`) `session_hibernate` is not loaded, `_expire_idle`
  is main's sweep (no hibernation, no deferred expiry, no `turn_waiting` probe, which
  the dashboard wires only on), and every session keeps the ordinary limit. With it
  on, `_expire_idle`'s one seam runs `idle_sweep_fabric.expire_idle`, the sweep with
  hibernation, moved whole; a change to main's sweep is carried there by hand
  (`test_idle_sweep_fabric_seam.py` pins main's function).
  An explicit `/new` supersedes the conversation it leaves:
  `SessionManager.reserve_generation` stamps `_Session.superseded_at` on every
  live session of the bucket on an older generation, and
  `session_idle_clock.idle_limit` gives such a session no idle grace while no
  turn has used it since (`last_used` not past the stamp). The next sweep, one
  tick (at most 300 s) later, ends its runtime like an idle expiry, through every
  guard above and `on_session_expire`. A turn on it before then (a resume, or
  another channel on a shared `unified` bucket) puts it back on the ordinary
  timeout, and a key in `session.idle_exempt_keys` keeps it.
  New on the desktop agent's panel leaves a chat too: `SessionManager.supersede`
  stamps its live session with `superseded_grace_secs` (300). Its idle limit is then
  the shorter of the timeout it has and those 300 s from its last use, and the next
  sweep ends it under the same guards and exceptions. With `session.timeout_secs` at 0
  the sweep does not run, and nothing ends.
  A key listed in `session.idle_exempt_keys` never expires on the idle clock,
  for a chat that automation wakes hours apart and that would otherwise pay a
  cold start on every wake. `SessionCleanup._idle_exempt_keys()` reads the list
  at every sweep, so a config write applies at the next one. It exempts the idle
  axis only: the owner-gone axis below still reaps a listed session whose owning
  slot has closed, and the RSS recycle never consults the list. A runtime source
  adds to the list without writing the config: `SessionManager.set_idle_hold(fn)`
  installs a callable naming the keys to hold right now, `_idle_exempt_keys()`
  adds them (folded onto the live keys) at every sweep, and the sweep asks again
  just before each idle reset, so a key the hold starts naming while the sweep
  waits on its probes is kept. A held key is exempt on the idle axis, as a listed
  one is, and `remove_if_unclaimed` also keeps a pre-warm the hold names. A
  `soft` rotation (`session_compaction_rotation.rotate`) reads the hold too and
  answers `busy` while the hold names the key. A source
  that raises stops that sweep, which then expires nothing. The one installer is the dashboard's Kiro Workflows triggers
  (`kas_workflow_triggers.idle_held_sessions`, in learn-cron-dashboard.md).
  The dashboard's idle chat sweep reads the same list and keeps those chats open
  (`slot_retention.kas_run_held`).
  Tests: `test/test_session_idle_hold.py`. A listed key that
  no slot ever claimed, such as a cron job that runs without a tab, is reaped on
  neither axis, even after its job is deleted. The RSS recycle, when enabled, or
  a restart still ends it. So does the identity sweep
  (`retire_kiro_identity_sessions`, which reads no list). Before each session
  acquire (`_retire_sessions_on_identity_change` in
  `chat_turn/account_identity.py`, which the
  dashboard chat turn runs itself and the session manager runs before every other
  acquire) it retires a kiro-backed one once the live Kiro account is no longer
  the one it was spawned under, so an account change made outside the dashboard
  reaches such a session at the next acquire of any session. An acquire other than
  a dashboard chat turn is the exception when the live fingerprint is empty
  without proving a sign-out (a social login the reader cannot identify, an
  unreadable or relocated store): it touches no session, so such a change
  reaches a listed session at the next dashboard chat turn.
  A Kiro sign-out from the
  dashboard runs it at once with no live account, which retires every idle
  kiro-backed session, whatever account each signed in with; a busy one is
  flagged and retired later (see "Account-identity retirement").
  A session is also expired on a second, clock-independent axis: its owning
  dashboard slot is gone. `SessionCleanup._owner_is_gone()` answers that, and it
  asks a deliberately different question of two populations. A
  `dashboard:`-prefixed key is slot-owned by construction, so absence from
  `CleanupState.active_dashboard_slots` settles it; that set is published by
  `chat_utils._sync_dashboard_slots`, which sends the *effective* key of every
  open slot. While the startup restore runs, each new slot only adds its own key
  (`_publish_new_slot`, `SessionManager.add_active_dashboard_slot`), and the key of the
  session its saved line links it to once that line is read (`_publish_saved_link`). One full
  sync follows when every chat has had its turn, and one when each slow chat comes back
  later. A key of any other shape, such as a channel-born slot's channel key
  or a linked slot's `linked_session_key` (`taskrunner:{id}:chat:{tok}`,
  `cron:{job}`), is slot-owned only if a published live set once carried it.
  That is recorded in `CleanupState.slot_owned_keys` at publish time and pruned
  to the keys that still have a live session OR a slot open right now, so the
  record is bounded by two finite sets rather than by uptime. That prune runs at
  BOTH ends, each sweep and each publish, because the sweep is not guaranteed to
  run at all: `session.timeout_secs=0` leaves `idle_sweep_enabled` false, and the
  sweep is where the other prune lives, so a record bounded only there would grow
  with every key ever published and never shrink. The two use one expression, so
  they are idempotent rather than two policies. The
  second half of that bound is load-bearing: a slot publishes its linked key as
  soon as it opens, which can precede the first turn that creates the session,
  and a prune against the session map alone would forget the record while the
  slot is still open. A key kept only because it is in the live set cannot be
  reaped while it stays there, since `_owner_is_gone` requires absence from that
  same set. A key that `messaging.link.is_channel_session_key` recognises is
  never recorded at all: a dashboard slot opened on a channel conversation
  publishes the CONVERSATION's own key (`slack:{ts}` and its siblings), which
  the channel owns, so dismissing that viewer proves nothing about whether the
  thread is finished and reaping it would tear a live conversation's runtime
  down mid-thread. The sweep already skips `channel:`-prefixed keys for the same
  reason; the other channel namespaces do not carry that prefix, so the
  exclusion is spelled at the record as well.

  The record describes ONE incarnation, so on the TERMINATED-OWNER path it
  is released just before that session's `reset`, not left for the next sweep's
  prune: the prune runs during the scan, ahead of every reset, so a record left
  behind outlives its session and a later fire arriving under the same key would
  inherit a claim it never made and be reaped though it never had a tab. An IDLE
  reap deliberately keeps the record: there the slot is typically still open,
  which is why the owner-gone test said no, and the record describes the SLOT's
  claim, which outlives any one session under it. The
  release sits before the `reset` rather than after it succeeds, so a publish
  landing inside `reset`'s await re-adds the key, which is the right answer when
  a slot reopens for it. A `reset` that DECLINES because the session turned busy
  restores the record itself, because the release described a session that is
  still registered: without that restore the key would leave this axis entirely
  while its tab stays closed, since it is absent from the live set, carries no
  `dashboard:` prefix and nothing else re-adds it, and would fall back to the
  idle clock. That restore is also conditioned on the terminated-owner path, so
  a declined idle reset cannot CREATE a claim for a session no slot ever made
  one for. The record is what makes the axis safe:
  without it, absence from the live set is equally true of a `cron:` fire, a
  `taskrunner:{id}:task{n}` step or a `hook:` session that is running right now
  and never had a tab, so reaping on absence alone would end live work instead
  of finished work. One further guard applies to this axis only, the live-set
  re-assert below; the sub-agent probe is asked on BOTH axes, and the call
  carries a third question the RSS recycle shares. The sweep consults the
  same `CleanupDeps.has_attached_subagents` probe the RSS recycle uses,
  fail-closed, because with session sharing on a parent's children run on its
  runtime after its own turn ends and the busy semaphore cannot see them. The
  idle clock reaches that probe as well as the orphan test does: a long
  sub-agent run is exactly what lets a parent's `last_used` go stale, and an
  idle expiry that skipped the probe would fire `on_session_expire` and reset
  the runtime the children are still working on. That
  same wrapper answers a second question FIRST, and synchronously: whether a
  completion injection is in flight for the key
  (`CleanupDeps.has_pending_injection`, installed by the gateway over its
  `_cron_injecting` counter). The gateway raises that counter before awaiting
  the injected turn's store read, so until `get_or_create` runs the session
  holds no permit, the delivering sub-agent is already `done` and so absent from
  the running set, and a closed tab leaves no in-flight delivery either: every
  other signal reads "finished" while a turn is already committed to that
  session, and the reset discards the runtime that turn is about to write into.
  The counter is the only witness, which is why the gateway's own three reset
  sites consult it and so does the sweep, the fourth resetter. It is
  read inside the SHARED fail-closed wrapper, so the RSS recycle honours it as
  well, and an unreadable counter keeps the session like any other unanswerable
  probe. The sweep asks it in its own right, BEFORE the axis split, so both reap
  branches honour it: the axis that elected a session says nothing about whether
  a turn is committed to it, and the clock alone can elect a never-tabbed
  `cron:{job}` parent whose `last_used` went stale during the very sub-agent run
  whose completion injection is in flight. Every branch that resets suspends
  on the sub-agent probe -- the sweep on both its axes and the RSS recycle --
  so each reads the counter ONCE MORE after that probe, because an injection
  starting inside its await is invisible to any earlier read. On the RSS
  recycle that re-read is the last statement before `reset`. In the sweep it is
  the first of four post-await re-judges, all synchronous and all asked about
  the entry the scan carried out: the counter; then the incarnation, on both
  axes (the key must still hold the session the sweep judged, because
  `on_session_expire` consolidates the transcript ahead of `reset` and a
  `reset` that declines on the mismatch afterwards does not undo a
  consolidation already run over a newcomer's transcript -- and on the orphan
  axis a departed incarnation loses its old slot-claim record only while the
  key is still absent from the current live set; a reopened slot republishes a
  fresh claim for its replacement, which the stale verdict must preserve);
  then the semaphore (a turn that took it during the await is exactly as live
  as one the scan skipped); then, on the idle axis only, the clock (a turn that
  began AND finished inside the await released the semaphore again but bumped
  `last_used` on its way in, or backend activity within the bounded grace
  window advanced the effective clock, so the session is not idle now -- the orphan axis
  ignores the clock and re-asserts against the live set instead, below).
  Nothing between the probe's return and `reset` suspends. Neither read is the atomic
  one, though: `reset` itself suspends on the registry lock before it validates
  anything, so an injection beginning while that lock is contended is invisible
  to every read a caller took first. Both resetters therefore pass
  `reset(skip_if_injecting=True)`, which asks the counter UNDER that lock beside
  the identity and semaphore re-validations, so the answer is atomic with the
  pop. The sweep's own reads stay as a cheap early-out that names its own reason
  in the log. The option is opt-in, so a user-initiated reset still wins over an
  injection, and it fails closed locally: an unreadable counter declines that one
  reset rather than raising through a sweep with other candidates to visit.
  The guard DEFERS the reap rather
  than exempting the key: once the counter returns to zero the next sweep expires
  it, so the runtime this axis exists to release is not held for good by a window
  that has closed.
  Every verdict this sweep reaches is about ONE incarnation, so on BOTH axes the
  reset is pinned to it: the scan carries the session object out with its key and
  passes it as `reset(expect_session=...)`, which revalidates identity under the
  registry lock and declines on a mismatch. The probe suspends on either axis,
  and the orphan axis adds the scan's lock release ahead of it, so the key can
  change hands before the act -- a cron job firing again, a tab reopened and a
  turn taken -- and a key-only reset would hand that newcomer a verdict reached
  about its predecessor; on the idle axis it would shut down exactly the
  replacement runtime. The record restore on a declined reset
  is conditioned on the same identity, which covers both reasons for a decline:
  a session that is merely busy is the one whose claim was released, so the claim
  goes back, while a key that changed hands must not have a claim invented for
  its new holder. On the orphan axis
  the answer is then re-asserted against the current live set. That re-assert
  must be the LAST read of the live set before `reset`, which is why it sits
  after the probe rather than before it: two awaits separate the scan from the
  act, the lock release and the probe's off-loop task-store read, and a slot can
  reopen in either window. Everything between the re-assert and `reset` is
  synchronous by requirement, so a check placed any earlier reopens the window
  it exists to close and a session the user has just resumed loses its runtime.
  Fail-closed has one accepted residual: a probe that cannot answer keeps every
  candidate it is asked about, on the idle sweep, the orphan axis and the RSS
  recycle alike, so a probe broken system-wide holds every reap until it
  recovers. That is the right answer for the sessions -- reaping on a probe
  that cannot see the children is the hazard the guard exists to prevent. When
  the probe RAISES, its visibility is a WARNING bounded by
  `SessionCleanup.PROBE_FAILURE_WARN_INTERVAL_SECS` (at most one line per
  interval across all keys, `CleanupState.probe_failure_warned_at`), with every
  failure keeping its traceback at debug, so a persistent break stays visible
  in the log without a line per candidate per tick. An unreadable task store
  does not raise to this wrapper: `subagents_attached_async` absorbs it and
  answers "attached" (`taskq_bridge.UNKNOWN_PENDING`), so that cause surfaces
  only as the per-key "still has sub-agent work - left running" INFO line, not
  as the bounded WARNING.
  While no live set has been published at all
  (`active_dashboard_slots is None`) the axis expires nothing, so a build with
  no dashboard keeps the idle timer as its only reaper. The policy is
  **re-read every tick**, not frozen at loop start: `_adopt_idle_policy()` runs
  at the top of the loop and again before each sleep, taking
  `session.timeout_secs` and `session.watchdog_rss_max_mb` off the manager's
  current `_cfg` (which the config watcher keeps current) and re-applying the
  same bounds the loader does — the 60s floor, the `0` = sweep-disabled
  sentinel, and the non-negative-int coercion of the RSS ceiling — plus a
  `MAX_TICK_INTERVAL_SECS` = 300s **ceiling on the derived interval itself**.
  The ceiling exists because one tick drives the idle-expiry hook AND every
  housekeeping sweep below it, so deriving the cadence from `timeout_secs`
  alone coupled the sweeps to a setting about something else and coupled it
  backwards: `timeout_secs=86400` gave an `86400 // 6` four-hour tick while
  DISABLING idle expiry (`timeout_secs=0`) gave 300s, so asking for long-lived
  sessions bought slower orphan cleanup than switching the idle sweep off.
  Capping cannot expire a session early — `_expire_idle_hook` passes
  `state.idle_timeout`, so the timeout still decides WHEN a session is stale
  and the interval only decides how often the question is asked — and it is a
  ceiling, not a floor, so sub-300s intervals are untouched. The sleep
  between sweeps is chopped into waits of at most `POLICY_REFRESH_SECS` (60s);
  each wake re-adopts the policy and, when the interval moved, re-anchors the
  next sweep to the last sweep plus the new interval, so a shortened timeout
  pulls the sweep forward within one refresh cadence rather than waiting out
  the old interval. Elapsed time is accounted from the waits the loop issued,
  not the wall clock, so the cadence is a property of the loop alone. A
  transition is logged ONCE, not per tick:
  `CleanupState.idle_policy_source` holds the `(timeout, rss_max)` pair the
  policy was last derived from and the log fires only when that pair moves.
- **Session Watchdog** (`watchdog.py`): `SessionCleanup` owns the cleanup-loop
  state and delegates named periodic behaviours to a `SessionWatchdog` — a
  stateless sequential dispatcher over `CleanupHook(name, run)` entries
  (`tick()` isolates a hook failure with a debug-level backstop only, never
  promoting the severity of errors the lifted inline blocks swallowed). The
  hooks are assembled through the `SessionManager` facade so existing
  monkeypatch seams remain observable: `idle_expiry`, `orphan_mcp`,
  `reap_agent_scopes`, `rss_threshold`, `stuck_turn`, `bg_drain_reap`, and
  `released_sessions`, whose body is `released_sessions.sweep_on_tick` rather than a
  `SessionCleanup` method.
  `SessionCleanup._cleanup_loop` then directly coordinates the session-root,
  sandbox-artifact, session-pid-mapping, member-pid-binding, shell-audit-log,
  bytecode-cache, periodic tracked-PID, and untracked-MCP sweeps.
- **Runtime reconciler** (`runtime_reconcile.py`): its kill arm is bounded by
  `session.reconcile_max_kills`, re-read from the live config on every tick. The
  field's ceiling equals its default, so it can only lower the shipped budget and
  never raise it; at `0` the arm observes, publishing the same `unowned_alive` /
  `owned_dead` reading and auditing each candidate it would have signalled without
  sending a signal. The arm's own contract — both directions, the conjunction of
  conditions, and the published counters — is specified in
  [runtime-ownership.md](runtime-ownership.md), not here.
- <a id="reaping-abandoned-agent-scopes"></a>**Reaping abandoned agent scopes** (`session_scope_reap.py`,
  Linux/systemd only): each agent session runs inside a transient
  `systemd-run --user --scope` under a per-instance child of
  `kirocrew-agents.slice` (`sandbox._agents_slice_name`).
  Under Shared Crew fair admission a runtime spawned for admitted work joins its
  initiator's per-principal slice beneath the instance slice
  ([shared-crew.md](shared-crew.md) section 4); the instance slice is the fallback.
  The reaper, doctor's kept scopes and the reconciler's kernel reading list the
  scopes of both levels through one helper, `agent_scope_dirs`. `--scope` GCs a
  transient unit only after its process exits, so a hard gateway kill or restart
  strands the whole tree: the leader dies, the `launcher`/`kiro-cli`/
  `kiro-cli-chat` + MCP children reparent to the systemd user manager, and
  nothing reaps the scope — the idle/RSS watchdog iterates only
  `_sessions`, the PID sweeps know only tracked roots, and
  `session_pid._is_untracked_managed_agent_orphan` is report-only. The reaper
  reconciles the cgroup tree (the only authority on what this instance leaked)
  against the live registry. It runs on every cleanup tick via the
  `reap_agent_scopes` hook — never on the gateway boot path
  (`AUTOSDE.yaml` `no-new-work-on-gateway-boot-path`: an orphan sweep whose
  cost scales with leaked state must not delay `KIROCREW_READY`), so the first
  tick after a restart is what picks up a previous gateway's strays; the hook
  gathers the live provider/pool/in-flight
  PID set (so a scope containing any live tree is never touched) and the reaper
  requires a complete tracked-PID snapshot from the `session_pid` files. An
  unreadable or malformed snapshot aborts that tick before any scope is scanned.
  A scope is reclaimed
  only when ALL hold: (i) no member PID is tracked or a live provider; (ii-a)
  AT LEAST ONE member has positive agent-runtime argv identity — the generated
  launcher, an exact argv0 basename of `kiro-cli`, `kiro-cli-chat`,
  `claude-agent-acp`, or `claude`, or a marked MCP launcher — OR EVERY member is
  a marked toolbox sandbox credential helper (an argv0 ending
  `/sandbox/creds_agent` carrying a `--session-id` argv token, version-independent
  because the toolbox version sits above `sandbox/` in the path), which is a scope
  with nothing but the helper left in it: the helper serves one runtime and
  routinely outlives it, and each holds tens of threads while `pids.current`
  counts tasks. It is deliberately not one of the existential identities, since
  one helper must not authorize stopping a sibling; either arm is the
  scope-wide stop authorization; (ii-b) EVERY member is this install's own — it
  carries the `KIROCREW_SPAWNED` marker, or its `ppid` chain reaches a
  marker-bearing member without leaving the scope's member set (ownership is by
  tree: env-clearing grandchildren such as `chrome-headless` renderers under a
  playwright `node` daemon carry no marker, and that leaked daemon tree is the
  multi-GB survivor users report); an unreadable `environ` fails closed to "not
  reclaimable"; (iii) the group leader is dead OR the
  scope's `ActiveEnterTimestampMonotonic` predates this gateway's boot stamp;
  and (iv) the scope is older than the module's 600-second grace floor. Before
  any stop the reaper surveys the runtime leases and tenancy claims and refuses
  the whole scope if any member is leased or claimed, then commits a teardown
  barrier for every member (a member that gained a tenant since the survey
  fails its commit and abandons the scope for the next pass). Reclaim is
  `systemctl --user stop <unit>`, then a fallback SIGTERM → grace → SIGKILL that
  re-reads `cgroup.procs`, opens a pidfd, requires a post-pin `cgroup.procs`
  read to retain that PID in the same scope, and signals through that pidfd. A
  member attributed before the stop is signalled on identity (same pid, same
  stat start ticks read after the pin), so an env-cleared child whose marked
  parent died to SIGTERM and was reparented still gets the SIGKILL; any other
  member must pass fresh tree ownership, and one that cannot is skipped with a
  logged reason. A recycled PID can therefore never redirect a signal; a host
  whose kernel opens no pidfd leaves the member untouched (a Python without the
  pidfd wrappers makes the raw syscalls). The 3 s grace and a 2 s
  settle after SIGKILL (a killed task stays listed until its exit completes)
  each end as soon as the members signalled in that rung have left
  `cgroup.procs`. `pid <= 1` and the gateway's own PID are never signalled,
  and each scope decision emits a SEL `agent_scope_reap` event with outcome
  `completed`, `refused` or `failed`. Only THIS
  install's per-instance child slice, with the per-principal slices inside it, is
  enumerated: a degraded instance token
  (no per-instance child) is treated as
  "nothing to reap here" rather than reaching into a co-resident gateway's
  scopes. A no-op off Linux or without cgroup v2 delegation
  (`sandbox._probe_cgroup_scope`). Marker inheritance by itself never authorizes
  a scope-wide stop, so an intentional detached server left after its agent
  runtime exits is preserved — including when a credential helper survives
  beside it, because that helper authorizes a stop only where it is the whole
  remaining scope. The accepted fail-closed residual is that a scope
  whose runtime-anchor members have all died is never reclaimed, even if every
  survivor still has the marker or is an attributable env-cleared descendant;
  old skipped scopes are summarized at INFO by stable reason category, making
  that residual operator-visible, and `kirocrew doctor` names each such
  `kirocrew-rt-*` scope by unit with its stop command (`kept_scopes`;
  [cli.md](cli.md) doctor item 24). The
  gateway still never stops such a scope itself, and neither does one holding a
  member that is not this install's: what is left can be a server an agent was
  asked to keep running, so ending it is the operator's call
  ([decision](../../decisions/2026-11-10-a-runtime-scope-with-no-agent-runtime-left-is-the-operators-to-stop.md)).
  With the runtime fabric preview on, as on main, a scope whose root the kernel killed
  gets no stop of its own either: `OOMPolicy=continue` leaves its tree, and this reaper
  and `kirocrew doctor` then treat it as any other scope.
  Each member's `/proc/<pid>/stat` is read as
  BYTES through `platform_compat.read_proc_stat`; it, `environ` and `cmdline` are
  read lazily and at most once per pid per evaluation, and the reclaim reuses
  those reads (a scope rejected at (i) with an active-enter stamp reads no stat):
  `comm` is whatever a process named itself through `prctl(PR_SET_NAME)`, and a
  text read raises on a name that is not UTF-8. The gateway's own boot stamp is
  read the same way, so a gateway whose `comm` is not UTF-8 still has a stamp
  and the predates-boot arm stays available to it. `systemctl` output is decoded
  with `errors="replace"`, since a localized diagnostic in a legacy locale is
  not UTF-8. One scope whose evaluation or reclaim RAISES costs that scope
  alone: an evaluation error is skipped as category `error`, and a reclaim that
  raises is audited by what it left behind (`completed` when the scope is empty,
  else `failed`, category `reclaim_error`); both count as old, so the INFO
  summary counts them by category on every tick, and the unit is named in a
  WARNING once per scope, phase and exception type, repeated at most hourly while
  it keeps failing and re-armed by the next clean check. An `AssertionError` is
  never absorbed. Residuals: a read that BLOCKS (an `environ` or `cmdline` read
  waiting on a process's mmap lock behind a hung mount) still stalls the sweep;
  and under `/proc` `hidepid`, a live group leader outside the scope whose stat
  cannot be read is taken as dead. Stale
  `session_pid_<pid>.txt`/`.sig` files are separately pruned by
  `_prune_stale_session_pid_files` (below); the reaper adds no second deletion
  path.
- **Stuck-turn reporting** (`_stuck_turn_check`, threshold
  `_STUCK_TURN_REPORT_SECS` = 300s, not configurable): reports a turn whose
  consumer has stopped pulling events. Exists because the per-turn watchdog in
  `acp-client.md` cannot report on itself — it is the `TimeoutError` arm of an
  async generator, so a consumer awaiting inside its own `async for` body
  freezes the generator and that arm never runs again for the turn, which is why
  such a turn emits no stall WARNING at all. This loop has its own timer and no
  dependency on any consumer. Considers only sessions whose semaphore is held
  (the only in-flight signal at this layer), reads `parked_for_secs()` /
  `parked_since` / `awaiting_permission` duck-typed off the handle
  `_watchdog_handle_of(provider)` finds (`provider._handle`, else
  `provider._client._handle`, where a default Kiro chat keeps it; the lookup
  takes a handle with `rebind_watchdog()`), so any transport growing those
  accessors is covered, and latches on the park's monotonic start so a park outliving the
  tick is reported once rather than every pass. A turn that is not parked is
  judged on `first_event_wait_secs()` / `first_event_due_since` instead: the
  time since its prompt went out with no event of its own back yet, which a
  park cannot measure (nothing was handed to the consumer) and the in-band
  model-wait arm may defer for up to its hard cap. So a silent engine gets the
  same notice at the same threshold. **Detection only**, deliberately: a turn awaiting a human is excluded
  because `agent.tool_approval_timeout_secs` already bounds that wait; ending a
  live turn stays with the in-band path that owns the terminal-event seam and the
  non-lethal continue-nudge; and what the park is blocked on is not knowable from
  here. Logs at WARNING and fires the optional `on_stuck_turn(key, parked_secs)`
  callback — a seam so a surface that can reach the user decides what to do,
  keeping the session layer free of any dashboard import. Swallows its own errors
  like its sibling hooks. The reasoning behind putting this check here rather
  than in the read loop — the placement criterion, what a hook may honestly read
  at this layer, and how out-of-band action stays clear of the in-band recovery
  path — is recorded in
  `../../architecture/design-notes/tool-stall-watchdog-placement.md`.
- **RSS-threshold recycle** (`_rss_threshold_check`, config
  `session.watchdog_rss_max_mb`, default 4096 via
  `DEFAULT_WATCHDOG_RSS_MAX_MB`; 0 disables): recycles non-busy
  sessions whose `/proc` process-tree RSS (MiB) grows past the ceiling (a
  runtime found already over it is held, see "footprint" below). Skips
  persistent (`_PERSISTENT_KEYS`) and `channel:`-prefixed keys, and any session
  whose turn is in flight. A session, idle or in a turn, is recycled or
  reported only while its recorded pid is provably still its own runtime
  (`session_cleanup_leftovers.holds_own_runtime`: the live start identity equals
  the client's `_start_time`, and both are known). A client keeps the pid of a
  runtime that exited, and the host can give that number to another process. The
  check runs before and after the reading and before a cached one is used
  (`own_tree_mb`), again after the awaits that follow, and in `reset`'s lock hold
  (`refuse_if`); the leftovers read is dropped unless its root is that same process.
  A live process whose identity cannot be read on an otherwise readable host is not
  measured that tick and nothing known about it changes: its footprint, its turn's
  notice and its growth mark stay.
  A gone pid, and any pid on a host that can read no process, still go to the reader,
  since neither reading can be a stranger's. A gone runtime counts as 0, whatever the
  jobs left in its session hold, so the worker growth wake arms again for its
  replacement. The reader warns once on a Mac without libproc, on a Linux host where
  the gateway cannot read its own `/proc` memory record, or on a platform other than
  Linux, macOS and Windows. Neither case recycles or ends anything.
  A reading over the ceiling taken less than `RSS_SETTLE_SECS` (60 s) after a
  turn released a session on that runtime (the newest `last_used` among its idle
  sessions, `session_rss_rebound.last_release_by_pid`, so a shared runtime's
  co-tenants wait together) is left for the next tick unless it is past
  `RSS_SETTLE_HARD_FACTOR` (2) times the ceiling
  (`session_rss_rebound.reading_settling`): the harness still holds that turn's
  memory until it next collects, so the reading is the turn's size, not the
  session's, and nothing is recorded for it. `last_used` is also stamped when a
  session is looked up or created, which can defer one crossing by a tick. A
  runtime whose turns keep ending inside that window before every tick is
  bounded by twice the ceiling, not by the ceiling.
  A parent with attached sub-agent work — running or queued children, or a
  completion delivery still landing — is never recycled by the ceiling: with
  session sharing on those children run on the parent's runtime after its own
  turn ended, so the check consults `CleanupDeps.has_attached_subagents`
  (installed by `chat_utils.wire_session_subagent_probe()` from both
  `server.py` start paths via `SessionManager.set_subagent_probe`, built over
  the shared attached-children predicate; the slot is the open tab showing the
  session through `_displaying_slot`, so a Task Runner result chat and a workflow
  result tab are found) right before `reset`, and a probe
  that raises counts as attached. The same wrapper asks one further question
  before that coroutine probe: whether a completion injection is in flight
  (`CleanupDeps.has_pending_injection`), so the ceiling cannot recycle a runtime
  an already-committed turn is about to write into either. The recycle then asks
  that counter AGAIN once the probe returns, as the last statement before
  `reset`: the wrapper's read happens before the probe suspends, so an injection
  starting inside that await would otherwise be invisible on this path, and
  neither `skip_if_busy` nor `expect_session` can see it -- an injecting session
  holds no semaphore, and the injected turn resolves to the same object. That predicate is a COROUTINE
  (`chat_utils.subagents_attached_async`): its queued half reads the task store
  and this sweep runs on the gateway loop, so `set_subagent_probe` accepts an
  awaitable answer and the cleanup boundary awaits it; a sync probe (a double, a
  build with no queue) still answers straight away.
  The `/proc` parent→child map is built ONCE per tick off-loop
  (`_build_child_map(session_members=True)` on the maintenance executor) and shared across
  candidate trees (`_rss_mb_from_tree`). That map also lists each process under
  its session leader, so a job a timed-out shell command left running
  (reparented to init, still in the runtime's session, whether or not it left
  the runtime's process group under `set -m`) counts against its runtime's
  ceiling. macOS counts the same members in `darwin_footprint_tree_mb`: xnu has
  no `KERN_PROC_SESSION` listing (`sysctl_prochandle` answers ENOTSUP), so the
  members are `KERN_PROC_ALL` filtered by `getsid`. Windows has no sessions: there
  the runtime's session is the Job object its admitted cleanup tree keeps
  (`platform_compat.windows_tree_job_member_pids`, read only while that tree pins
  the root), which every descendant joins and stays in after its parent exits. The
  tick's reading (`get_session_rss_mb(pid, session_members=True)`, the
  `CleanupDeps.get_session_rss_mb` wiring) is the lineage-validated tree plus the
  working sets of the job's members outside it, from one walk and one job read;
  `get_session_rss_mb` without the flag, which the background recycle reads, stays
  the tree alone. The orphan kill paths build their own map
  without session members. **Leftovers** (`session_pid.find_session_leftovers`:
  members of the runtime's session outside its live parent tree, read twice
  around their start identities while the root is alive; on Linux each reading
  is one `/proc` pass, `platform_compat.linux_session_snapshot`, and a first
  reading with nothing outside the tree is the answer) are then handled by
  `session_cleanup_leftovers`: a recycled session's leftovers, read before
  `reset`, are ended after it through `platform_compat.terminate_pids_pinned`
  once the runtime root is no longer the process it was (`end_after_recycle`;
  a same-group leftover is already ended by the runtime's own group signal).
  A session over the ceiling with a turn in flight is still never recycled:
  its leftovers are logged (pid, size, name) whenever the set changes and the
  session gets one `leftover_memory` notice per turn (re-armed when the turn releases the session)
  (`SessionManager.on_leftover_memory`, wired by the dashboard). With
  `session.watchdog_end_leftovers_mid_turn` (default off) they are also ended
  then. `AcpRuntime.kill` and `AcpClient.shutdown` also read their root's
  leftovers before they signal and end them the same way once the root is gone
  (`runtime_tree_kill.kill_ending_session_leftovers`; each is then checked again by
  identity, and one that still runs is in `_unreaped_pids` as a `RecordedPid`, so a later
  check knows a reused number, with the tree not confirmed dead), so a job a closed chat's
  shell already left does not outlive it, and a recycle through either leaves
  `end_after_recycle` nothing to end. So does every other `AcpClient` stop of a
  live agent (a gate tripwire, a stalled tool or stdin, a steer loop that ignored
  its cancel, a failed start or fresh conversation; `_kill_process_ending_leftovers`),
  which no shutdown follows for the process it stopped. A job whose shell is still running at that
  read is in the live tree, so this step does not read or end it. Ending is
  Linux only, as the pinned terminator is, and needs `pidfd_open`: on macOS, or
  on a Linux host that refuses it (a kernel before 5.3, a seccomp filter),
  `can_end_leftovers` is False, so the turn's notice says they cannot be ended
  and promises neither the recycle nor the opt-in, and teardown leaves them running.
  Windows reads the leftovers as the Job object's members outside the
  lineage-validated tree (pid, working set, image name) and logs them and posts the
  notice the same way. `can_end_leftovers` is False there too, so nothing ends one
  mid-turn, opt-in or not; but ending the runtime ends its job, so the notice keeps
  only its promise of the recycle after the turn. A runtime whose ceiling was not
  applied has no job, and its leftovers stay unreadable.
  Resident pages are summed across the
  tree and converted to MiB once at the end. The tree RSS is measured once per
  distinct runtime pid per tick (`rss_by_pid`), since co-tenants share one tree,
  and at most one SUCCESSFUL reset happens per runtime pid per tick: the pid joins
  `recycled_pids` only after `reset` returns True, so a declined co-tenant does not
  spend the budget. With the runtime fabric on, a shared engine over its ceiling is
  emptied instead: closed at its first reading over it, every idle chat reset in one
  pass, read again each 60 s, and judged at its second reading over in a row whatever
  the settle rule says (`session_rss_drain_fabric`; rules and bounds in
  [runtime-ownership](runtime-ownership.md), *An engine over its RSS ceiling*). Every reading of an idle session goes to
  `session_rss_rebound.judge_rss_reading`, which keeps one **footprint** per
  runtime pid (`CleanupState.rss_footprints`, dropped by `prune_rss_records`
  once no session names the pid). It carries the start identity recorded for the
  runtime at spawn, and a reading of a process with another one drops it first
  (`own_footprint`), so a new process on a reused number starts with no history; while
  either identity is unknown it is kept. The tick that first reads a runtime only
  notes it and never recycles; the next tick that reads it takes the footprint,
  because the first can catch the MCP servers still starting. Local MCP servers
  set a fresh process's size (measured on Windows: about 610 MB plus 108 MB per
  local server, so 7.0 GB at 57 and 10.6 GB at 93), and a recycle of such a
  process only buys the same process again after a cold start. A footprint over
  the ceiling therefore HOLDS the runtime: one `RSS footprint ... settled above`
  WARNING, no recycle and no chat notice, until its tree passes
  `RSS_REBOUND_HOLD_GROWTH_FACTOR` (2x) that footprint, after which the ceiling
  applies to it again, also if a guard declines that recycle. A footprint under
  the ceiling is recorded as 0, and every later crossing by that runtime is
  growth. A reading of 0 is an unreadable tree and settles nothing; sessions
  sharing one runtime move its footprint once per tick. The footprint is for a
  chat the watchdog has not recycled: while a key has a recycle record
  (`CleanupState.rss_recycled`, below) its runtime takes no footprint and every
  crossing goes to `judge_rss_crossing`, so the fresh process of a recycled
  session that is back over the ceiling is a rebound, not a silent hold. A held
  runtime that passes twice its footprint is therefore recycled once, and that
  chat is on the rebound path until its record ends. A runtime first read under
  a record is stored as settled at 0, so when the record ends the ceiling
  applies to it as it did before footprints existed. The footprint is a start-up
  figure: a first reading under the ceiling counts as start-up only for
  `RSS_FOOTPRINT_SETTLE_TICKS` (2.5) times `MAX_TICK_INTERVAL_SECS`, which the
  tick passes to `judge_rss_reading`: 750 s. One busy tick is allowed, two are
  not. The window is two ticks and a half, not two, because a tick starts one
  interval after the last one ended, so readings come 302 s apart at the 300 s
  interval (measured on Linux): two ticks are 604 s, three are 906 s, and a
  600 s window would recycle the chat that was busy at one tick. The window is
  counted in the longest tick, the default; at a shorter tick
  (`session.timeout_secs` under 1800) more readings fit into the same 750 s.
  Read over the ceiling later than that, the runtime was read under it, settles
  at 0 and is recycled on that reading. The hold's WARNING says which case it
  is: `settled above <ceiling>MB without having been read under it` for a first
  reading over the ceiling, `settled above <ceiling>MB <n>s after a first
  reading of <m>MB, which counts as its start-up` for one under it. Two limits
  follow from reading idle sessions on a 300 s tick: a process that leaks past
  the ceiling between two readings inside that window is held at the second and
  stopped at twice it, and one whose FIRST idle reading is already over the ceiling,
  because its first turn was long, is held at its second reading however late
  that comes. A reading while the session is busy cannot replace them: a
  many-server chat climbs to its size during its first turn and for a while
  after it (measured on Windows: a first reply takes 15 to 25 s at 57 to 93
  local servers, and two chats with 93 were read at 5.8 and 6.4 GB, 36 and 48 s
  after their first reply, on the way to 10.6 GB), so a busy reading lands on
  that climb, would record a chat that is large by design as read under the
  ceiling, and its first idle reading would recycle it. No reading tells that
  chat from one its first turn made large; both are stopped at twice the size
  taken. The warm-pool spare and the busy-session report compare
  against the plain ceiling. Growth goes to `judge_rss_crossing`: each
  successful recycle is remembered per key for
  `RSS_REBOUND_WINDOW_SECS` (24h) with the count of rebounds that led to it. A
  later crossing by that key inside the window is a rebound: the session's
  history or its work takes each fresh process back over the ceiling. So the
  three-recycle hold and its notice are reached by a runtime that was read
  under the ceiling twice, or by a chat with a live recycle record. The first crossing after each recycle logs one `RSS recycle rebound`
  WARNING with the ceiling, the current and pre-recycle RSS and the elapsed
  time, and a rebound recycle's notice reason names `session.watchdog_rss_max_mb`
  and its value. A crossing updates the record and never drops it, so one a
  later guard declines keeps both the count and the single warning. The
  `RSS_REBOUND_HOLD_AFTER`-th (third) rebound in a row is HELD instead of
  recycled, so the loop ends after three recycles: one `RSS recycle held`
  WARNING, and the owner's `on_rss_hold(key, RssHold)` seam is called once.
  `wire_session_recycle_callback` subscribes it and posts a notice tagged
  `meta={"kind": "compaction", "notice": "rss_hold"}` into a `dashboard:` tab
  that has a conversation, naming the footprint, `session.watchdog_rss_max_mb`
  with its value and the Watchdog RSS Limit setting. The hold ends with the
  record, 24h after the last recycle, and a held tree that grows past
  `RSS_REBOUND_HOLD_GROWTH_FACTOR` (2x) the RSS it was held at is recycled
  anyway; the next rebound is held again with a new notice. That bound is a
  multiple of the held footprint, not of the ceiling, because a footprint over
  twice the ceiling would otherwise never be held. Measurement happens off-lock, so
  the victim's session object is captured at collection time and handed to
  `reset(expect_session=..., skip_if_busy=True)`, which re-verifies identity +
  not-busy atomically under the lock; a recycle that actually happened logs a
  warning, bumps `Stats().inc_session_cleaned()`, and fires the recycle
  callback (`set_recycle_callback` — mirrors the compact callback; wired by
  `dashboard/state.wire_session_recycle_callback()` from both `server.py`
  start paths to post a user-visible "session recycled" notice into
  `dashboard:` slots, tagged `meta={"kind": "compaction"}` so the [OPTIONS:]
  backward scan skips it). The same callback queues
  `injected_turns.session_restarted_notice(reason)` on the slot's
  `_pending_subagent_failures`, so the agent's next prompt is told that the
  harness's background work ended with the process: a session resumed through
  `session/load` replays only the harness's own transcript, where that work
  still reads as started. One such note waits at a time; a `/clear`
  discard drops it with the other queued notices. Idle/orphan sweeps fire the recycle callback only
  for a session whose harness launched background work past the hold (see
  "Harness background work" below). Linux sums the `/proc` tree; Windows uses
  `platform_compat.proc_rss_tree_mb_for_pid`; macOS sums each process's
  footprint over libproc's live child lists (`platform_compat.darwin_footprint_tree_mb`).
  Any other host, and a Linux one whose `/proc` cannot be read, reads 0 and logs one
  warning that the ceiling cannot measure.
  On macOS the background runtime's 1536 MiB fallback ceiling applies too.
- **Idle session pressure recycle** (`session_pressure_recycle.py`,
  `session.pressure_recycle`, default off; design in
  `docs/request-for-change/rfc-idle-session-pressure-recycle.md`): a third
  memory layer for many idle sessions that each sit under the per-session
  ceiling but fill memory together. `ResourcePressureNotifier._maybe_pressure_recycle`
  hands every sample to `observe(manager, status, armed, stall, guard)` after
  the guard hand-off. `advance` keeps the episode: it starts once
  `guard_trigger` has held for `session.pressure_recycle_hold_secs` (60 s) and
  the guard's pass on that sample found no tree to stop
  (`MemoryGuardState.last_found` is `False`; `None`, set while a pass runs and
  kept when one fails, counts as found). A sample that only rebuilt the cgroup
  stall baseline is passed as `armed=None` and changes nothing. While it runs, each sample may take one single-flight pass even after
  the trigger lifts; a pass on a sample where the guard ran and found a tree
  does nothing. It ends once the decision posture is neither tight nor critical
  and the stall figure (the visible cgroup's share when out of view, else host
  PSI `full avg10`) is at most `session.pressure_recycle_stop_psi` (5); with no
  stall figure the posture alone decides. A pass gathers every session under
  the manager's lock; a session is a candidate when it is not persistent, not a
  channel key (the channel prefix or `is_channel_session_key`), not in
  `_idle_exempt_keys()` (`session.idle_exempt_keys` and the idle hold: running
  background jobs, workflows waiting for a person), not a running dashboard
  turn's key (`PressureRecycleState.turn_keys`, wired by `memory_guard_events`),
  on its own runtime (`session_cleanup_leftovers.holds_own_runtime`), not busy,
  not injecting, idle at least `session.pressure_recycle_min_idle_secs`
  (1800 s) by `session_idle_clock.last_activity`, and its harness launched no
  background work inside `harness_background_hold_secs`.
  A session whose number provably names another process is no tenant and is left
  out, so it cannot hold back the chat that now has the number; an unknown
  identity keeps its veto.
  `attempt_order` counts a runtime only when every tenant is a candidate,
  puts single-tenant runtimes first (idle longest, whole-second ties to the
  larger tree, measured only for ties), then shared runtimes by their most
  recently used tenant, each offering only its idle-longest session so a shared
  runtime drains one session per pass. Each attempt measures the tree, then
  asks `_has_attached_subagents` and `holds_open_ledger_item` (the work
  ledger's fail-closed `worker_holds_open_item`, so a worker bound to an open
  item is left alone) for every tenant of the runtime. It then calls
  `reset(expect_session=..., skip_if_busy=True, skip_if_injecting=True,
  refuse_if=...)`, whose predicate runs in the reset's lock hold: it reads the
  settings and the episode live and refuses once the layer is off or the
  episode ended, gathers again with the live idle floor and refuses unless the
  runtime has the same tenants, each the same session and still a candidate,
  and asks `holds_open_ledger_item` again for every tenant; an unreadable
  answer refuses. A declined attempt falls through to the next. At most one
  recycle per pass. It flushes no deferred notes: the hold is on the dashboard
  slot, which the reset does not touch. A recycle logs one `Pressure recycle:` WARNING (session,
  idle age, tree size, tenants, posture, free memory, stall), bumps
  `inc_session_cleaned`, fires the recycle callback with a `memory pressure`
  reason, and counts in `PressureRecycleState.recycled`, which
  `GET /api/spawn/adaptive` carries as `pressure_recycle` and
  `resource_status` prints as one line. Every setting is read live from
  `cfg.session`.
- **Harness background work** (`CleanupDeps.provider_background_launch`,
  `session.harness_background_hold_secs`, default
  `session_background_hold.HARNESS_BACKGROUND_WORK_HOLD_SECS` = 3600 s,
  `HARNESS_BACKGROUND_WORK_HARD_CEILING_FACTOR` = 2): a free semaphore only proves Kiro
  Crew's own prompt returned. Claude Code runs a backgrounded Bash command or a
  Workflow in the session's process tree after the prompt answers `end_turn`,
  and neither the semaphore nor the sub-agent probe can see it. claude-agent-acp
  reports the launch on the launching call's PostToolUse `tool_call_update`, as
  `_meta.claudeCode.toolResponse` carrying `backgroundTaskId` (Bash) or
  `status: "async_launched"` with a `taskId` (Workflow);
  `_dispatch.parse_background_launch` reads exactly those structured fields, and
  skips an `Agent`/`Task` launch because the adapter holds the prompt open until
  such a sub-agent settles. Those two shapes were captured from claude-agent-acp
  0.84.0 and Kiro Crew does not pin the adapter, so a rename would silently stop
  the hold. `_dispatch.unrecognised_background_launch` is the tripwire: a
  `toolResponse` from a non-held tool whose key, or string `status`, contains
  `background` or `async` (case-insensitive) while the parse recognised nothing
  is logged at INFO once per `BackgroundLaunchRecord` (`take_drift`), naming the
  offending keys. A rename that drops both words (`bgTaskId`) is not caught.
  Only `AcpClient` — the transport that serves claude,
  the one harness whose adapter stamps the marker — keeps a per-session
  `BackgroundLaunchRecord` today (the `AcpSessionHandle` runtime serves only
  backends that never stamp `_meta.claudeCode`), never reset per turn, exposed as
  `background_launch()` -> `(seconds since, description)` through the provider
  chain. Nothing the adapter sends a client without its AIR extension marks the
  END of that work: a live capture shows a quiet run sends nothing between
  `end_turn` and the model waking to report it. So the hold is bounded by time.
  The RSS recycle, as its last synchronous read before `reset`, and the idle
  sweep, as a post-await re-judge on both axes, keep a session whose newest
  launch is inside the hold. Past it the ceiling applies again and the recycle
  notice stays the plain memory-limit reason: letting the recycle through past
  the hold presumes the launched work finished, and the record is never cleared
  while the process lives, so naming a launch from hours ago would be permanent
  noise. The record IS cleared by `AcpClient._reset_state` — the work dies with
  the process whose harness started it, so a respawn on the same client must
  not inherit the dead tree's hold. The hold cannot
  override memory without bound: every launch refreshes its clock, so a session
  that keeps launching work would renew it forever. Inside the hold the RSS
  recycle therefore still proceeds when the tree exceeds
  `rss_max_mb * HARNESS_BACKGROUND_WORK_HARD_CEILING_FACTOR` (2x — observed
  real workflow trees ran 2398-2641 MB against a 1536 MB ceiling, so
  the hold must survive those while still cutting off a runaway), and the
  notice still names the work. The idle sweep is not memory-driven, so its hold
  has no such ceiling. The probe is not fail-closed: a missing or unreadable
  answer is "nothing launched".
  The hold's length is `session.harness_background_hold_secs`, read at every
  RSS tick and idle sweep through `session_background_hold.background_hold_secs`
  (so a config edit applies at the next one). The loader clamps it to
  `HARNESS_BACKGROUND_HOLD_SECS_MIN`-`_MAX` (300-86400) and logs a warning when it
  does; the reader applies the same bounds again and reads a non-number as the
  default. When the idle sweep does reset a session whose newest launch is past
  the hold, on either axis, it logs a warning naming the launch, its age and the
  hold (`hold_expired_reason`), and after a successful `reset` fires the recycle
  callback with that reason, so the chat says the work may have been stopped. An
  expiry with no recorded launch, or a declined reset, stays silent as before.
  The RSS recycle past the hold keeps the plain memory-limit notice: there the
  memory ceiling, not the hold, is the stated cause.

## APIs

| Method | Purpose |
|--------|---------|
| `start_pool(blocking=True)` | Pre-spawn warm sessions, and the background session on backends without a shared runtime; on a shared-runtime backend (`kiro`) the background session is created by `get_or_create` on its first turn. It is always created as the background agent (`kirocrew-lite`), whatever agent the first caller names, and concurrent first users share one cold start. `blocking=False` for non-blocking mode. |
| `get_or_create(key, agent=None, channel_id=None, approval_policy="", model=None, cwd=None, extra_env=None, speculative=False, speculative_resume=False, wait_if_busy=True, start_priority=BACKGROUND, identity_checked=False, focus_resume=False, **extra_factory_kwargs)` | Returns `(LLMProvider, is_new, resumed)`. `start_priority` orders a cold start in the start queues; only a caller a person is waiting on passes FOREGROUND ([acp-client](acp-client.md) § Session-start gate). `focus_resume` marks the dashboard owner's return to a saved chat (set only by `ws._handle_slot_focused`): it changes no queue and is copied to `provider.focus_resume` beside `start_priority`, where the re-open reads it as a start a person is about to wait on ([acp-client](acp-client.md) § Which servers the first prompt waits for). Uses warm pool for new sessions (default agent only). Sessions with a resume mapping skip warm pool (cold start needed for `session/load`). A `reasoning_effort_override` is applied post-claim via `provider.change_effort` (updating `_effort_per_model` and the `cli.json` overlay write) rather than bypassing the warm pool, recovering pool-hit startup latency. Every decision is counted via `_record_pool_decision` (`kirocrew.session.pool.decision`) with the single disqualifying reason, so the pool's hit rate and the frequency of the `bypass_resume` case are observable. Before that decision, a `cwd` inside a directory bound in `aws.project_profiles` sets `AWS_PROFILE` and `AWS_DEFAULT_PROFILE` in `extra_env` unless the caller already set `AWS_PROFILE` / `AWS_DEFAULT_PROFILE`, so such a session takes `bypass_env`; an empty map or an unbound `cwd` hands the caller's `extra_env` through unchanged ([config](config.md) § Project AWS profiles). A caller that names no `model` gets the session layer's own default-model ladder, `session._session_model`, which answers through `config.loader.resolve_effective_model` (the resolver the model chip reads) from the manager's watcher-refreshed `_cfg`, never a fresh load: the crew's pin, then its template's pin (the named template when there is no crew; `kirocrew` tracks the global), then `apps.<name>.model` for an `app_name=` the caller passes (taken out of the factory kwargs), then `agent.model`, then the installed agent file; `""` and `"auto"` inherit at every tier. Each tier is scoped to the backend the factory will select for this key (`members.select_provider_backend`: a `backend_override`, the member-DM route, else the configured one). It runs off the event loop; every tier deferring, or a resolver error (logged), passes `model=None` and leaves the factory's own fallback to choose, so the ladder never fails a cold start. The value is the allocation's `requested_model` stamp. `approval_policy` is persisted on the new `_Session` — callers (e.g. subagent) pass parent policy so the session inherits it. `speculative=True` (eager spawn) pre-creates ahead of a real first turn: the one-shot `_Session.first_turn` observation — a single three-member `FirstTurnState` enum (`NOTHING_ARMED` / `FRESH` / `RESUMED`), so a resume marker on an already-claimed session is unrepresentable rather than forbidden by convention — is registered ARMED (`FRESH`) and never consumed by speculative callers, and a resumable key raises `SpeculativeResumeRefused` — unless `speculative_resume=True` (resume prefetch) opts in, in which case the speculative creator performs the `session/load` and registers the observation as `RESUMED` when the load restored the transcript. A load the provider would replace with a fresh session plus replay (Tool Search on, kiro backend, direct dashboard key — `resume_takes_tool_search_replay`, providers.md → Native-resume compatibility) never reaches this call speculatively: `chat_turn.eager_spawn._eager_spawn` reads that predicate first and leaves the slot to its first turn, because such a load can only come back `resumed=False` and be refused after a full spawn. The observation is consumed in one read-then-clear by the first real claimant under the per-session semaphore (fast path and won-race path alike), with the returned booleans derived from it at the return boundary — so that turn observes `(is_new=True, resumed=True)` exactly as if it had resumed itself, preserving its history-injection decision. While a speculative allocation for the key is still starting (`SessionRegistryState.speculative_starts`), a real claim that finds no live session waits for it and claims what it registered instead of cold-starting a second process, and cold-starts as it would have when that start registered nothing. With the Runtime Fabric on, an early start can end before that (§ Resource Budget, "When a chat's early start leaves the session to its turn"). A new speculative allocation that finds the key's announcement held by a start whose task was cancelled or has ended (a newer slot signal, such as an agent switch, cancels the eager start it replaces) takes the announcement over: it sets the old event, so claims waiting on that start come back through the front door, and announces itself, so a message sent while the old start is still unwinding joins the new start instead of cold-starting another process for the key (`_start_is_ending`, `test_session_get_or_create.py::TestRealClaimJoinsAnInFlightEagerStart`). A FOREGROUND claim does not wait on a BACKGROUND start, which waits in every start queue at its own priority. A BACKGROUND resume prefetch (`speculative_resume=True`) past its spawn door (its reservation token, the announcement's last field, is in `spawning_reservations`) is joined all the same: it holds its cold-start permit and is starting the process that takes the saved session's per-session lock, so a second start could only wait that lock out and fall back to a fresh session plus history replay. That FOREGROUND wait is bounded by `agent.session_start_timeout_secs` (`session_allocation_parts.joined_start`), because the prefetch's own spawn and `session/new` queue waits are outside its start budget: when it passes, the claim logs a WARNING naming the key and the wait, records the prefetch's token in `superseded_speculative_starts` (so no later claim joins it), cancels the task the announcement names (its start guard ends the provider it started; its `finally` clears the announcement, the reservation and the spawn-door mark), waits up to `PREFETCH_UNWIND_WAIT_SECS` for that unwind, and cold-starts at its own priority. A Stop of the waiting turn cancels only the wait, and the prefetch keeps starting. One still short of the door (queued for its permit behind background starts, say) has no process and no lock yet, so the claim does not wait for it: it records the prefetch's token in `superseded_speculative_starts` and cold-starts at its own priority, and the prefetch stands down at its spawn door with `SpeculativeResumeRefused` instead of starting a second process for the saved session (`test_session_get_or_create.py::TestRealClaimJoinsAnInFlightEagerStart`, `test_session_resume_prefetch_join.py`). A resume prefetch left with nothing to restore is refused the same way before it spends a start, because its fresh start would be refused once it ended and a claim joined to it would wait that out: when the `SessionMap.get` lookup pruned the entry its hint named, before it claims a warm-pool process; when the memory mode or a provider switch cleared the saved session, or its harness takes no fork, at its spawn door. A cold start that names an agent records it for the time it is in flight (`SessionRegistryState.starting_agents`: the key, the start's reservation token and the agent the session will register as), written only by that start once its agent is fixed and removed when the session is registered and at every exit of the start, a failure and a cancellation included. `SessionManager.starting_agent(key)` answers it only while the start still holds that reservation, and `""` otherwise. Its one reader is the tool-listing request a starting session's own MCP servers make before the session is registered ([mcp](../../architecture/mcp.md), "A session that is still starting"); `get_agent` and every other reader of a session's agent are unchanged (`test_session_starting_agent.py`). |
| `check_context_usage(key, provider)` | Returns %. Triggers compaction at configured threshold (default 70%), warns one `CONTEXT_WARN_MARGIN_PCT` below it. |
| `compact_if_needed(key)` | Awaitable twin of the `check_context_usage` trigger for callers that must not start their next turn while a compaction is pending (the task runner's between-steps check). Same gates in the same order — both entry points consume the shared `_compaction_gate_decision` ladder, the single owner of the gate order (its docstring documents each rung) — then AWAITS `_compact_session`. Returns the outcome: `"absent"`, `"reset"` (the settled verdict on the prior attempt was ineffective-and-still-critical and the promoted escalation reset the session here, awaited), `"cc_managed"` (checked before the threshold, mirroring `check_context_usage`), `"below_threshold"`, `"background_compaction"` (the `background_compaction` Feature Preview covers this KAS chat, so its summary is written in the background and Crew compacts nothing here), `"compact_unsupported"` (the provider names a backend outside `ACP_BACKENDS_COMPACT`, so no `/compact` is dispatched and no semaphore is taken — checked AFTER the threshold so a declined backend keeps its per-turn usage log), `"unconfirmed"`, `"in_progress"`, `"cooldown"`, `"ok"`, `"busy"`, `"recycled"`, `"failed"`. A `"busy"` decline means a turn holds the semaphore — the caller leaves the session alone and retries later, never falls back to a direct `provider.compact()`. |
| `record_success(key)` / `record_failure(key)` | Circuit breaker tracking. |
| `release(key)` | Release per-session semaphore (must call in `finally`). |
| `cancel_current(key, *, wait_ack_timeout=0.0, owner_task=None)` | Cancel in-flight operation without destroying session. Returns `CancelOutcome`. Default `wait_ack_timeout=0.0` preserves fire-and-forget behavior for internal callers (taskrunner, subagent, llm_helpers). With `owner_task`, the cancel is sent only while that task still holds the session's turn lease (`session.turn_owner is owner_task`); otherwise it returns `no_turn` and sends nothing. Arms no replay, unlike `cancel_owned_turn`. The sub-agent completion injector passes itself, so the cleanup cancel after its attempt never reaches a successor turn that claimed the key after a reset. |
| `stop_turn(key, *, force=False, preserve_queue=False, on_soft=None, on_hard=None, ack_budget=None, holder=None)` | Cooperative stop with kill fallback. `holder` fences it to the turn that task holds the session for. Returns `StopOutcome` (`"soft"`, `"hard"`, `"idle"`, or `"compacting"`). A cooperative stop on a session whose own automatic `/compact` turn holds it answers `"compacting"` BEFORE recording the Stop or clearing anything: cancelling that turn would fail the compaction and recycle the session. Otherwise records the Stop, clears the queue unless `preserve_queue`, then sends `session/cancel` and waits up to `agent.soft_stop_budget_secs` (or `ack_budget`, for a caller that knows the turn acknowledges late); falls back to `reset()` + eager respawn on timeout or error. `force=True` is never declined: it skips cancel and goes straight to hard kill. `on_soft`/`on_hard` callbacks fire before return. Callers with side effects of their own (a queue clear, a pending-file unlink, a task pop) probe `session_lifecycle.compaction_in_flight` first and run them only after an outcome other than `"compacting"`. |
| `reset(key, *, expect_session=None, skip_if_busy=False, skip_if_injecting=False, refuse_only_on_active_turn=False, clear_conversation=False, ends_conversation=False, stop_shared_children=False, forget_unused_start=False, refuse_if=None, scope=None)` | Kill session; returns `bool` (True iff a session was actually torn down). Does NOT delete session map entry (kiro-cli file persists for future resume). Optional guards evaluated atomically under the lock with the pop, used by the RSS-recycle watchdog: `expect_session` only resets if that exact session object still occupies the key (guards against recycling a reset+recreated session on a stale off-lock RSS reading); `skip_if_busy` skips when the current session's semaphore is held so a live stream is never cut mid-turn. `refuse_if` is `discard_conversation`'s synchronous predicate, read in the same lock hold before the pop; a true answer declines the reset and changes nothing. The agent switch passes it to keep a session whose live provider runs a KAS background job (`background_tasks.provider_running_jobs`), and the queued reset between turns (`_consume_pending_reset`) and the switch of every chat's model pass `dashboard/background_tasks.jobs_keep_session`, which also keeps one whose job's result nobody read yet. `clear_conversation=True` additionally clears the native resume sid in the SAME event-loop tick as the pop (entry + channel bindings survive, as in `_recycle_held`) — used by the still-critical post-compaction escalation so the overflowed conversation is not reloaded, without a delayed clear ever erasing a racing successor's sid. `forget_unused_start=True` clears the sid at the same point, but only when the popped session still holds `FirstTurnState.FRESH` (no turn ever prompted it), and arms no replay suppression; the slot switch and reload funnel (`_reset_slot_session`) and the queued reset (`_consume_pending_reset`) pass it. Queued follow-ups survive a recycling reset: in the same lock hold as the pop, every entry not marked in the session's `cancelled` set is moved off the popped queue and parked (`session_lifecycle._park_queue`, bounded by `PARKED_QUEUE_MAX` / `PARKED_QUEUE_TOTAL_MAX`, files kept), and once the teardown ends, while one of the entries it parked is still parked for the key (`respawn_while_parked`, checked once before the start: a registration in the reset's awaits that adopted them drains them through its own claim, and a `destroy` there dropped them), the reset starts a successor under the popped session's own identity (`allocation_identity`, shared with `session_compaction._restart_held`: agent, approval policy, cwd, bound channel, selected model, crew member, per-spawn backend, and the caller's `extra_env` and `reasoning_effort_override`, each of the last three only when the allocation passed one, plus a sub-agent's `include_memory=False`, but never `subagent_run`, which `_restart_held` alone passes on; a level the dashboard effort route commits on the live session replaces the recorded `reasoning_effort_override` (`record_effort_override`; a level cleared to the default drops it), so the successor starts on the level the session runs, which on KAS and the adapter harnesses nothing else carries; the recorded `extra_env` is the caller's own map, so the successor's allocation applies the `aws.project_profiles` binding again), so it registers, adopts them at the queue head (`adopt_parked_queue`) and its release wakes their channels' drains. The respawn re-arms the successor's first-turn observation (`FRESH`, or `RESUMED` after a native resume) from the flags its start returned before releasing it, so the first queued turn, not the respawn, sees `is_new`; a failed native resume therefore still replays Kiro Crew history into that turn. A default-argument respawn would be wrong here: a later claim takes a live session as-is, so it would answer every later message as the default agent. Without this a failure-path reset (`AcpPromptBusy` in `slack/handler_runtime/turn.py`, the circuit breaker) silently dropped messages sent while the failing turn ran, because the failed turn's end-of-turn `dequeue` finds no live session. Cancelled entries stay on the popped queue and are unlinked as before. `ends_conversation=True` keeps dropping the queue: the caller is ending the conversation. `stop_shared_children=True` (the hard Stop, `stop_turn`) names the parent's live session-sharing sub-agent runs in the pop's lock hold and cancels them before the provider shutdown kills the process they run on, waiting only until each run's reap has started (`_reap_started`), which takes a few loop turns even when the parent process no longer responds, capped at `_SHARED_CHILD_STOP_WAIT_SECS` (2 s); the reap's session teardown and its "stopped" report continue in the background; each is recorded as a neutral `user_stop` with the origin "stopped by a hard Stop of the parent" instead of a runtime death. Runs on a dedicated process keep running and deliver into the resumed conversation. |
| `discard_conversation(key, *, replay=True, skip_if_busy=False, refuse_only_on_active_turn=False, refuse_if=None, teardown_reason="")` | Kill session AND clear only the resume sid (`SessionMap.clear_sid`) — the map ENTRY survives, preserving Slack thread/channel linkage and the reverse thread→session index. The cleared sid is stashed as `discarded_sid` in the entry, so the discard is diagnosable and manually reversible (the native conversation persists on disk; only the pointer is dropped). Every path that empties `sid` in place records what it dropped, through one shared `_stash_and_clear_sid` — this discard, the provider switch, the startup prune and the per-read stale repair — because a history reader answers from that field and cannot tell which path wrote it, so a field written by only some of them holds a genuine id that is not the latest one. The next turn cold-starts a fresh native conversation instead of `session/load`-ing the old one. Used by the poisoned-conversation escalation in `chat_runner` (canary-verified backend rejection of a specific persisted conversation), by typed `IMAGE_FORMAT_UNSUPPORTED` recovery when a dashboard turn supplied no new attachment (the native history retains unsupported image bytes while the bounded Kiro Crew replay is text-only), by the preserved-thinking binding-mismatch recovery (`AcpConversationBindingMismatch`: the stored native conversation is rejected deterministically), and by the Slack / Discord / Telegram `/compact` failure recovery: the conversation is unusable but the session's channel identity must persist. This is the shape every HOUSEKEEPING teardown takes — `SessionMap.prune` refuses to delete an entry carrying a channel binding, and `_recycle_held` clears the sid for the same reason. Only an explicit user action (`destroy`) may remove a channel identity. With `replay=False` the conversation is over, so its next session is told no background-job result left unread, as after `destroy`. Sits between `reset` (sid kept, resume expected) and `remove` (entry deleted, no resume). |
| `swap_conversation(key)` | Start a fresh native conversation for `key` on the process its live session already runs, keeping the session registered: nothing is popped, shut down or cancelled, so every sub-agent run of the key keeps running (the session-sharing ones on that same process included) and its report resolves the key to the fresh conversation. Used only by the dashboard rewind (Edit & Resend) while sub-agent work is attached (`chat_utils.subagents_attached_async`); with none attached the rewind discards as before. Answers `"swapped"`; `"busy"` when a turn holds the session (the `skip_if_busy` probe), changing nothing; or `"unavailable"` when the provider says it cannot (`LLMProvider.swaps_conversation_in_place`: true only on the shared runtime of an `ACP_BACKENDS_SESSION_EVICTION` backend whose closed sessions do not leave their MCP servers running, which rules out codex (`AcpSessionProvider.close_leaves_mcp_servers`), and whose session is not on a remote or cloud workspace) or its `new_conversation` raised, which it does for a dead process (`AcpProcessDied`) and for codex before creating anything. `AcpSessionProvider.new_conversation` opens the fresh session BEFORE it closes the old one, so a raise leaves the old conversation usable and nothing half-swapped; the rewind then falls back to `discard_conversation(..., teardown_reason=...)`, whose stopped runs name the reason in their stop origin. The session's semaphore is held across the swap. On success the generation advances, compaction and turn-ceiling state is forgotten, replay suppression is cleared, the first turn is armed `FRESH` (the edited turn replays the truncated history like a cold start), and the mapped sid moves to the fresh session with the old one stashed as `discarded_sid`. `AcpProvider.new_conversation` on the shared runtime carries the Bot DM mount (`_member_session_key`) and channel (`_owning_channel_id`) onto `session/new`, invalidates the delivered essentials and re-applies the resolved effort; `AcpSessionProvider.new_conversation` re-applies the pinned or kiro-cli-inherited model. |
| `remove(key, *, forget_unused_start=False)` | Shut down a session but PRESERVE the session map entry — the kiro-cli session files remain on disk, so a future `get_or_create` restores the conversation losslessly via `session/load`. For revivable teardown (tab close, agent switch, idle kill). `forget_unused_start=True` clears the resume sid as `reset` does, only when the popped session still holds `FirstTurnState.FRESH`; the eager start's stale arms, `_retire_app_agent_session`, the session environment switches (`apply_default_environment`, `api_chat_slot_environment_put`), the chat close and bulk archive (`_close_slot`, `api_chat_slots_cleanup`), the channel thread commands (`!agent`, `!ta`/`!bot`, `!project`) and the channel end-session action (`_handle_session_end`) pass it. A successor respawn a hard Stop or a recycling reset is still starting for the key (`SessionLifecycleState.respawns`) is marked closed in the pop's lock hold, as `destroy` does: one that has not run starts nothing, and one whose start was in flight ends the session it registers with the same verb (`remove(forget_unused_start=True)`, or `destroy` once a `destroy` marked it), so no agent or MCP process is kept for a closed chat; that ending verb parks the late session's queue (what the registration adopted, and anything sent since; not the entries a mid-turn cancel marked) for the key's next session in its own pop's lock hold (`_park_reset_queue`). A rescuing `reset` creates its respawn only after its teardown awaits, so its teardown scope stands in for the respawn from the reset's pop (`_TeardownScope.fence_respawn`): a close during those awaits marks it, and the reset starts no successor, leaving the follow-ups parked. A respawn that lost the registration race to another start (a prewarm of the reopened chat) ends nothing: it ends only a session whose `registered_by` is its own task. The ending verb runs as its own task (`_end_closed_successor`), so a `close_all` that cancels the respawn after the successor left the registry still lets its shutdown finish, waiting at most `_CLOSED_SUCCESSOR_END_WAIT_SECS` before the cancel propagates. That task ends only the session the respawn registered: in its pop's lock hold, `destroy` checks through `should_destroy` that the key still holds it, or holds no session with no start in flight (so a close that ended the successor first still leaves the deleted chat unmapped), and `remove` checks the session its ending task recorded in `successor_endings`, so after another close and a reopen of the chat it leaves the reopened chat's session and mapping alone, and a claim waiting on the successor does not keep it. Permanent deletion is `destroy(key)`. |
| `forget_conversation_if_sid(key, expected_sid)` | Compare-and-delete of the conversation's session-map entry inside one `_MAP_LOCK` section: deletes only while the entry still names `expected_sid`. Returns `(removed, current_sid)`. |
| `destroy(key)` | Permanently remove the live provider, compaction override, and session-map entry. The map entry is deleted in the yield-free registry-pop span before the awaited end metric, so a dashboard slot cannot adopt the predecessor binding during that metric write. In the same lock hold as the pop it takes what a recycling reset or a forced Stop parked for the key (`take_parked_queue`) and then unlinks their staged files (`clear_queue(only=...)`), as it does the popped queue's: the conversation has ended, so the reset's pending respawn starts nothing and the key's next session does not answer those messages. A respawn whose start is already in flight ends the session it registers with a second `destroy`, which deletes the map entry that registration wrote (see the `remove` row). The same lock hold drops the background-job results the conversation left unread (`BackgroundTaskStore.conversation_over`), which the key's next session would be told. One window stays open: a forced Stop's kept entries held in its hand-off rather than parked are restored onto whatever session the hand-off's own `get_or_create` reaches; that start is not gated. `remove` and `discard_conversation` leave parked entries alone: `remove` keeps the conversation to resume, and a fresh conversation after `discard_conversation` keeps the messages queued for it. |
| `destroy_if(key, expected_generation, should_destroy, *, preserve_autocompact_override=False)` | Conditional permanent removal for the monotonic canonical-key generation captured by `session_generation(key)`. Under the manager lock it requires no current allocation/claim reservation, requires the generation to remain equal, requires the current session semaphore to be idle, then evaluates the synchronous slot-owner predicate immediately before the registry pop and yield-free session-map delete. Any reservation, generation mismatch (including absent→successor→absent ABA), busy session, false predicate, or predicate exception leaves provider, override, and map untouched. History deletion passes `preserve_autocompact_override=True` because another process can claim the same logical transcript; ordinary conditional and unconditional destroy keep clearing the old override. Returns whether destruction occurred. |
| `remove_if_unclaimed(key)` | Conditional `remove` for the resume-prefetch TTL: removes the session only if the one-shot `first_turn` observation is still armed (not `NOTHING_ARMED` — no real turn claimed it) AND the per-session semaphore is unheld AND the installed idle hold (`set_idle_hold`) does not name the key, checked atomically under the manager lock, AND the parent owes no sub-agent work. The idle hold names a chat whose Kiro Workflows run works or waits for a person, which the dashboard's launch route can start on a pre-warm no turn has claimed ([kas-workflows](kas-workflows.md), the launch route). The free semaphore proves only that the parent's own turn ended, so the decision takes the identity sweep's spare-children shape: a tentative teardown fence opens under the lock; off the lock it asks `has_pending_work_for_async` (queued, running, a finished child whose report is not registered yet, a follow-up watcher) and the fence-aware store read; `has_unfinished_report_for` (a registered terminal report still delivering after its run's task ended, which the pending-work signal does not see) is asked both off and under the lock; back under the lock it re-asks the in-memory half (`has_live_or_queued_children`, `has_in_memory_pending_work_for`, a pending completion injection) and commits only if `commit_identity_sweep_retire` promotes the fence. Any owed work or a failed read keeps the session and releases the fence. Preserves the session map (mirrors `remove`'s revivable shape), so the next focus or first message resumes normally, except that a removed session still holding `FirstTurnState.FRESH` (an eager prewarm the population cap evicts, `_evict_prefetches_beyond`) drops its resume sid before any await after the pop, as `reset(forget_unused_start=True)` does; a resumed prefetch keeps it. Returns `True` iff a session was removed. A claimant handed the session object but not yet holding the semaphore loses benignly: its re-validate fails and it cold-starts. |
| `close_all(drain_timeout=None)` | Pre-shutdown **drain** of in-flight turns (via `drain_active_turns`), then save all active session mappings, shut down every session (at most `_CLOSE_ALL_CONCURRENCY` at a time; a teardown that only waits for its engine to exit frees its slot for that wait, `close_slot.wait_outside_slot`), and drain the warm pool. `drain_timeout` bounds that drain (`None` = full default budget); a caller with its own hard deadline (Slack's restart caps it at 5 s) passes a smaller budget (e.g. `2.0`) so the kill path still fits inside the deadline. Its cancel-then-await of the cleanup task and of every owned background task has no deadline of its own, so every in-process restart awaits `close_all()` through `restart_session_close.close_sessions_for_restart`, an owned-task wait that cancels the close and leaves it at the deadline; a `wait_for` would wait for a task that outlives its cancel. A cancel that fires mid-drain (outer deadline) **propagates** (CancelledError is deliberately not caught) so the caller's hard deadline stays honest; recovery of a still-held native-session lock is the next-startup orphan reaper's job. |
| `drain_active_turns(timeout=None)` | Best-effort co-operative drain that brings in-flight prompts to a safe turn boundary **before** teardown, so kiro-cli closes its native turn and releases its session lock (`~/.kiro/sessions/cli/<uuid>.json`) on the subsequent SIGTERM — otherwise the next gateway's `session/load` hits "active in another process" and the slot returns empty completions (the Make-Live empty-response incident). For each registered session with an **unfinished** turn (native turn-done not yet acked — independent of cancel state, so an already-cancelled-but-not-acked turn is still drained), it issues a graceful `session/cancel` and waits (bounded) for the ack; a turn already cancelled (`cancel()` → `"no_turn"`) is waited on directly via `wait_turn_done`. The whole operation is bounded by `timeout` (`None` → `_DRAIN_ACTIVE_TURNS_TIMEOUT_SECS`, default 5.0s; internal cap is `timeout+1.0`); on timeout it logs and returns so the caller falls through to the SIGTERM-first kill path — never hangs teardown, never raises. `timeout <= 0` disables the drain. Providers explicitly reporting `turn_survives_disconnect` are excluded: shutdown stops their local relay without cancelling remote work (no current provider reports it). Explicit user Stop is unchanged. Returns the count of unfinished turns selected for draining (observability/tests). Only registered user sessions are drained; the warm pool holds never-prompted processes. |
| `pause_turn_admission_for_update()` | Atomically pauses new turn admission under the session registry lock by setting the existing `_closing` gate and recording `update_pause_owned`. Returns `False` when real shutdown already owns `_closing`, or when a gateway stop is already signalled (`shutdown_event`, checked under the lock), so update logic cannot mask or replace shutdown and no installer starts into one. The pause covers both new `get_or_create` calls and already-issued leases reaching `begin_turn`. Channel callbacks claim a synchronous `reserve_inbound_callback()` before card or command handling; task-backed callbacks hold it until their handler task ends, while inline pollers scope it to one dispatch so the poll task does not keep updates busy forever. Admitted callbacks and pre-start client `_handler_tasks` are census-visible, while a claim refused after the pause writes the existing resend-notice route before any pre-turn side effect. Subagent, direct cron script/command, TaskRunner, and dynamic-workflow launchers read the same `admission_closed` state immediately before registering work, with no suspension before registration: a launch either registers before the pause and appears in the busy count, or is rejected after it. The subagent pump's two re-registrations read it too — the window refill (`_refill_apply`) and a resume reservation (`resume_reserve`) — because both would grow the busy count AFTER the census read even though the store already accepted that work: a hydrated row would only be refused by the spawn gate, and a resumed run would run on in a process about to be replaced. The gateway treats this boundary as apply-safe only when provider/Slack turns, every live dashboard `slot.task` (including pre-provider and remote-relay turns), shielded refusal writers, and all background workloads are idle. Subagent idleness is lifecycle-based rather than slot-based: queued/running work, unexpected-cancel recovery, shielded terminal reports, accepted follow-up watchers, one-shot orphan reconciliation, and detached state writers must all settle; the perpetual maintenance reaper is excluded. After apply, it drains callback tasks and refusal writers again; a timeout defers only the restart, reopens admission, and retries in five minutes without reapplying. A successful drain is followed immediately by `fence_update_restart()`, making any later refusal write synchronous through session teardown and the final drain, with no `await` between that drain and re-exec. Mandatory updates use a target-keyed ten-minute grace only for escalation logging; they still defer behind every active turn and background workload indefinitely. Automatic update preparation never calls `drain_active_turns()` and never cancels user work. On the managed-venv wheel route the build runs beside the live venv with admission OPEN, and the pause brackets only the restart into the promoted tree; the git and policy routes are as above. |
| `resume_turn_admission_after_update()` | Releases `_closing` only when `update_pause_owned` is still true and no gateway stop is signalled (`shutdown_event`, checked under the lock); returns `True` only when admission actually reopened, and the gateway schedules its inbound-spool replay only then. `close_all()` revokes that ownership under the same lock before draining, so an update failure racing real shutdown cannot reopen admission. Used when automatic apply returns instead of replacing the process; during a shutdown (which stops the update first) the pause is kept so inbound turns keep being spooled. |
| `begin_turn(key)` | **Synchronous** pre-dispatch gate against the lease-dispatch race. A caller holds the per-session semaphore *lease* from `get_or_create` through the whole turn, but the native turn only opens on the first `provider.stream(...)` iteration; the `get_or_create` `_closing` gate cannot revoke a lease already issued before `close_all` set `_closing`. Callers (dashboard `chat_runner`, Slack handler, and structured Slack/Discord monitor adapters through `TurnDriver.closing_gate`) MUST call `begin_turn` synchronously — **no `await` between it and the `async for` stream drive** — so the `_closing` read and the stream's turn registration (`AcpClient.stream_events` clears `_turn_done` before its first `await`) form one yield-free span, strictly ordered w.r.t. `close_all`'s `_closing` set: the turn is either registered before the drain snapshot (and drained) or the caller aborts. Raises `SessionClosingError` (a `RuntimeError`) when closing; the caller's `finally` releases the lease. Deliberately NOT `async`/lock-guarded (an `await` would reopen the race). |

## Live config: the watcher drives `refresh_defaults`

The manager copies `session.*` and `agent.*` values out of `config.json` at
construction, so a write reaches those copies only if something pushes the new
value at them. The constructor registers that push on the process config watcher
(`live.subscribe("session", "agent", "watchdog", "agents", "workspaces",
"default_workspace", "aws", "apps", callback=self._on_config_change, name="SessionManager")`;
`apps` because `apps.<name>.model` is a tier of the new-session model ladder,
kept on
`self._config_sub`; the watcher holds the bound method weakly, so a manager a
test or a provider reload discards drops out of the registry on its own). Every
writer — the dashboard, `kirocrew config set`, `$EDITOR` — lands in the same
applier, so none of the behaviour below depends on which one wrote. No gateway
restart is needed for any of it.

The explicit relaunch, `POST /api/sessions/restart` (Apply & Restart), is a
separate path. It syncs MCP servers, restarts the MCP broker (a running one,
or one that failed to start;
[mcp-gateway-daemon-lifecycle](mcp-gateway-daemon-lifecycle.md#recycling-one-server)),
and then calls `reset_sessions(state, wait=True)`. With `wait=True` the route
awaits the shielded background relaunch before it answers, so the page's
"restarted" holds when it is shown. A dropped request does not cancel the
relaunch. Every other caller of `reset_sessions` keeps the default `wait=False`
and returns once the relaunch is scheduled.

`_on_config_change` first fails closed like the owned appliers: while any of its
six sections is degraded (a section the loader discarded holds DEFAULTS for it;
the whole-config marker alone does not gate it — see the config spec) it raises
`ConfigDeferred` for the changed paths and keeps what is in force, because
adopting defaults would rebuild the provider factory on the default model and
backend and drain the warm pool; the watcher retries each tick until the
document validates. Otherwise it does three things, in order:

- **Adopt the new config as `_cfg`, always.** Most fields under these prefixes
  are read off `_cfg` (or fresh from the loader) at their point of use, so the
  adoption IS the whole apply — `agent.soft_stop_budget_secs` per stop, and the
  cleanup loop's idle policy below. The adoption happens under `_lock`.
- **Route a factory-bound default through `refresh_defaults(cfg=change.new)`.**
  `_FACTORY_CONFIG_PATHS` lists the paths a rebuilt provider factory or a
  re-derived warm pool is the only way to honour: `agent.model`,
  `agent.reasoning_effort`, `agent.acp_backend`, `agent.role_efforts`,
  `agent.tool_search{,_min_pct,_min_tokens}`, `agent.sandbox`,
  `agent.harness_sandbox`, `agent.sandbox_allow_no_isolation`,
  `agent.sandbox_allow_unsandboxed_exec`,
  `agent.member_acp_backend`, `agent.default_agent`, `session.pool_size` /
  `pool_agent` / `pool_ttl_secs`, `workspaces` and `default_workspace` (the last
  three because the warm pool captures its agent and cwd). A per-crew
  `agents.<name>.acp_backend` or `agents.<name>.reasoning_effort` leaf takes
  the same route, since the factory reads both pins from the config it was
  built with. `refresh_defaults` is the **live-session-preserving** path —
  it rebuilds the factory, re-derives the pool and drains the warm pool, but
  never touches a registered session, so in-flight turns keep running and only
  NEW sessions see the new defaults. The one value that does reach a running
  session is a stricter `agent.sandbox`, and the claim does that, not this path
  (see [A stricter `agent.sandbox` recycles a session at its next turn](#a-stricter-agentsandbox-recycles-a-session-at-its-next-turn)).
  `reload_provider_factory` (which retires sessions built by the old factory) is
  not on this path. Its `defer_busy` form, which the dashboard's
  reset-all-sessions route (`_reset_all_sessions`) uses, leaves a session a turn
  holds (a cron run, a chat reply) on its old provider and resets it when that
  turn ends. An idle session whose KAS background job still runs, or whose
  job's wake turn may still come or is unread (`provider_jobs_held`), is held the
  same way and reset once neither holds (polled every `_JOB_POLL_SECS`), since its
  reset would stop the job or drop the turn that reports it; `reset_after_turns` (an MCP launch swap) uses the
  same rule (`fleet._turn_holds`). Repeated reloads share one pending reset per session instance;
  completion removes only that task's record, and `close_all` cancels it with
  the other background tasks. The route's following
  `drain_all_providers(keep_busy=True)` skips the same sessions. A channel
  member's lifelong lease (`lifecycle_lease`) is not a turn, so that session is
  reset at once, as before. The provider-switch applier calls it without the flag.
  `session.eager_spawn` is deliberately absent: it is read live per spawn in
  `chat_runner`, so draining the pool for it would be pure churn.
- **Re-clamp the watchdog windows on every live handle**, the registry's and
  each running shared sub-agent's, when the change touches
  `watchdog.*`, `agent.chat_turn_timeout_secs`,
  `agent.interactive_command_policy`, or any
  `agents.<name>.watchdog_*` key — see
  [acp-client.md](acp-client.md) for the fan-out and why it re-runs the loader
  per handle instead of copying seconds across.

`refresh_defaults(cfg=None)` takes an **already-loaded** config: the watcher
hands in the one it just loaded so the apply needs no second read, and `None`
(the request-handler callers) loads off-loop inside the fill lock, as before. It
re-derives the whole warm-pool shape, not just the factory — `_pool_size`
(clamped to `_MAX_POOL`, floored at 0), `_pool_agent` (`session_pool.pool_kiro_agent`:
`session.pool_agent`, falling back to `agent.default_agent` when blank; a blank
name or a config alias under `agents` is resolved through
`resolve_agent_identity` to the kiro agent a session asks the pool for, e.g.
`kirocrew` for the default, while any other name is kept as written), `_pool_ttl_secs`
(floored at 0) and `_pool_cwd` — using the same clamps
`WarmSessionPool._state_from_owner` applies at construction, so a hot value can
never be a raw copy that bypasses them. `pool_ttl_secs` in particular was
re-adopted by no path before. `_pool_cwd` is `default_project_dir()`, which is
resolved from `default_workspace` and `workspaces`, so both are factory paths
and both prefixes are subscribed: a workspace edit re-derives the pool instead of
leaving a cwd-less subagent in the previous directory. The resolution reads the
config file and stats the workspace directory, so it runs in a worker thread
before `_lock` is taken, like the load itself.

Two more reads on this area follow config without a restart:

- `AcpRuntime._session_start_budget` prefers `live.snapshot()` over its
  per-runtime memo, keeping the same builtin floor, and falls back to the memo
  in a process with no watcher armed.
- `ContextBuilder`'s `{bot_name}` substitution reads
  `live.snapshot().agent.bot_name`, falling back to the value captured at
  construction when there is no snapshot or the live one is blank.

`acp/client_timeouts.py`'s `resolve_prompt_timeout` already loads config per prompt
(`_effective_prompt_timeout_async`), so `agent.chat_turn_timeout_secs` needed no
applier — a raised turn budget is in force on the next prompt.

### A fixed chat floor refuses a looser process

App-created chat floors are immutable records restored before every session
start (`chat_sandbox_floor.restore_saved_floor`). A key with a floor bypasses the
warm pool, and the provider factory applies `session_tier` after the harness floor.
The `get_or_create` return boundary calls `refuse_below_floor` after registration
and all awaited setup. `session_parts/runtimes.open_task_session` applies the same
check once to every task-allocation return path. Refusal releases the caller's
turn permit while leaving the process, session id and queue registered; it never
restarts or evicts the process. A chat with a record is never linked to another
session, so its own record is the only one a start reads.

The single refusal function compares the floor with the process's requested
`sandbox_mode`. Only a lower request with an unknown or insufficient recorded
`sandbox_level` is refused. A sufficient launch-time governance clamp passes,
and a sufficient request keeps the operator's unsandboxed opt-in even when the
applied record is empty or `off`. The diagnostic says to open a new
chat and names the required level.

The dashboard's terminal error handler writes a `chat_below_sandbox_floor` row,
shown as the translated `session_stuck` notice, without recording a runtime
failure or scheduling recovery. A turn an app started ends with that same row.
Companion creation applies `session_tier` only when constructing a new runtime;
existing-runtime reuse and the configured-tier restart behavior below are unchanged.
The complete storage, deletion and SDK contract is [App Kit §41](app-kit-platform.md).

### A stricter `agent.sandbox` recycles a session at its next turn

A process keeps the `agent.sandbox` tier it was spawned under, so rebuilding the
factory alone would leave every running session at the old tier. A tightening
(`off`, then `auto`, then `strict`, ordered by the governance `sandbox` scale with
`auto` read as `standard`) therefore recycles each holder of a looser process at
its next turn boundary. A looser value changes nothing for a running session. The
check compares configured values, so a tightening that changes nothing where
Crew's own sandbox does not confine the spawn (Windows, a macOS spawn delegated to
kiro-cli's sandbox) still costs one restart. Each provider reports the tier its
process was spawned under (`LLMProvider.sandbox_mode`, harness-parity H14):
`AcpClient` its own, `AcpSessionProvider` its runtime's, owned or shared, and the
ABC default `None` (never recycled for its tier), so the check reads the provider
and never the harness.

- **A claim.** `_reacquire_and_validate` counts a session whose spawn tier is
  looser than `_cfg.agent.sandbox` as not valid. It decides after it holds the
  session's permit, so a turn already running finishes on the old process.
  `_evict_stale_session` then pops it, parks its queued follow-ups for the
  successor as `reset` does, and records `end_reason=retired`. As a hard Stop's
  reset does, it stops the sub-agent runs that share the process
  (`_select_shared_children`, `_stop_shared_children` with the origin "stopped by
  a stricter agent.sandbox"), so each one's stopped report lands in the
  conversation that resumes. It then releases the provider's lease and kills its
  whole process tree with
  `session_pid._sync_kill_provider` (awaited on the subprocess executor), and then
  runs the ordinary shutdown. An incognito or temporary session skips that kill:
  its ordinary shutdown deletes the harness record while the engine still answers
  (KAS removes it only through that verb) and then ends the tree. A chat on a
  shared runtime (chat sharing, with Runtime Fabric on or, with it off, the `chat_runtime_sharing` preview on) skips the release and the
  kill: its own shutdown evicts it and kills the process, through
  `AcpRuntime.kill` and its cleanup, only when it held the last lease, as a failed
  start's `_end_started_provider` does. After the
  shutdown it releases the parent's companion runtime. The session map
  keeps its entry, so the claim's cold
  start under the new factory resumes the conversation as any process recycle
  does (a stateless key starts a fresh one, as it always does). That cold start
  fills each argument the claim leaves unset from the ended session's
  `allocation_identity`, so an agentless claim (a subagent completion) does not
  restart the conversation as the default agent, and a claim that names its own
  model or agent keeps it. A turn that took
  the permit between the refusal and the pop (`try_acquire` needs no claim) keeps
  the session, and the claim's retry recycles it once that turn ends. That holder
  is named (`turn_owner`); a permit locked with no named holder is one the refused
  claim's own release just handed to the next parked claimant, which finds the
  session gone and re-enters the claim, so the eviction does not wait for it. A
  session the Kiro account check also flagged (`retire_on_identity_change`) keeps that
  retirement's eviction (`end_reason=evicted`).
- **A claim held for life.** A channel member and a workflow pool worker claim
  once and reuse the session, so they never meet that check. The member's
  listening loop calls `SessionManager.recycle_if_sandbox_tightened` before each
  message and its provider-identity check re-acquires the key; the worker calls it
  in `reset()` before a reuse and cold-starts when it returns True.
- **The background helpers.** The provider-backed `_bg` session takes its permit
  directly, so `recycle_background` claims it with `refuse_looser_tier=False` and
  replaces it in place, a looser spawn tier being its first recycle reason.
  `_provider_backed_bg_session` runs that recycle before it hands out a handle on
  a looser entry, so a running turn finishes on the old process and the next one
  streams on the replacement. An entry the recycle cannot replace (a dead process
  no claim validates, or a failed start) is evicted and started afresh. A handle
  can outlive a tightening, so each turn through it checks once it holds the
  permit and, while the entry is still looser, refuses as `background session
  unavailable` before streaming; the caller's post-turn `recycle_background`
  replaces the entry. The shared background
  runtime is claimed by nothing, so `get_bg_session` checks its spawn tier under
  `_bg_runtime_lock` at each reuse and parks a looser one, busy or idle
  (`park_only=True`, `mark_identity_parked`); its in-flight sessions finish first
  and the slot respawns at the configured tier. A tightening that lands while the
  runtime is spawning is met at the next reuse.
- **A shared chat.** A chat on a runtime it shares (chat sharing, with Runtime Fabric on or, with it off, the
  `chat_runtime_sharing` preview on) is recycled by its claim like any other; the release leaves the runtime
  to the chats still leasing it. Its successor's placement keys on the raw spawn
  tier as well as the effective one (`ChatRuntimeKey.spawn_sandbox_mode`), so it
  founds a process of its own instead of rejoining the looser one, even where a
  governance floor or the LTS floor makes both tiers effectively equal. Each chat
  on the old runtime moves with one restart, and the next to recycle joins the
  successor. A chat with a sandbox floor (app-kit-platform.md § 41) is placed
  by the raised tier the provider factory gives it, so it shares only with chats of
  that tier (`test_chat_sandbox_floor_shared_engine.py`).
- **A shared runtime.** `get_subagent_runtime` does not reuse a live companion
  runtime spawned looser than a fresh one would be, and
  `_get_or_bootstrap_run_runtime` does not reuse a run runtime looser than
  `agent.sandbox`; each is killed and replaced. A companion with no parent tier to
  mirror spawns at a configured tier stricter than the default. Before the
  companion's kill, the runs on it are stopped through the same stop step and
  origin as a claim's recycle. A task step mid-turn on the old run runtime holds a
  tenancy, so that kill is refused until the turn ends, and the last tenant to
  leave completes it (`runtime_ownership`).
  A task step's registered session reports its run runtime's tier, so its next
  claim refuses it and the eviction ends that one session: it holds no lease and
  no pid of its own, so the tree kill signals nothing and its shutdown destroys
  only its handle. `open_task_session` then reaches `_get_or_bootstrap_run_runtime`,
  which replaces the runtime.

A session that takes no further turn keeps its process until it does, or until the
idle sweep expires it. `test_sandbox_tier_recycle.py` pins each case.

## Stop Orchestration

`stop_turn()` is the shared orchestration layer for every stop surface (dashboard Stop button, Slack `!stop`, transport stop verbs). Sequence:

0. Decline a cooperative stop while the session's own automatic `/compact` turn
   holds it (`key in _compacting`, `force=False`): return `"compacting"` before
   anything below runs. Cancelling that turn would fail the compaction and recycle
   the session, so nothing is recorded and nothing is cleared; the caller tells the
   user and the compaction finishes on its own. `force=True` is never declined.
   A compaction still waiting for the turn permit does not hold the session yet:
   while a live task other than the compaction holds the permit
   (`compaction_waits_for_turn`), the Stop goes to that turn as usual, and
   `compaction_in_flight` gives the same answer. The holder is read from
   `turn_owner`, which the release ending a recorded holding clears in the same
   step, so a permit the releasing turn hands to the parked compaction is the
   compaction's from that release on and a Stop in the hand-off is declined.
1. Record the Stop: `stop_requests[key] += 1` (per canonical key, on
   `SessionLifecycleState`). This runs BEFORE anything is awaited so the
   dashboard runner's end-of-turn gates -- which may run the moment the
   provider's cancel lands -- already see it; `stop_turn()` sets
   `prev_turn_cancelled` only after the ack, which is too late for them.
2. `clear_queue(key)` — queue drop is unconditional on first press (skipped
   with `preserve_queue=True`). Passing no ownership predicate is what makes the
   drop whole-session, which is what a Stop button press means. A per-sender
   stop verb passes one and drops only that principal's entries; see
   "Hard cancel: `/stop`" in `messaging.md`.
3. If `force=True`: skip cancel, go straight to hard kill (step 5).
4. Send `session/cancel` via `provider.cancel(wait_ack_timeout=budget)`:
   - `"acked"` → set `session.prev_turn_cancelled = True`, call `on_soft` callback, return `"soft"`.
   - `"no_turn"` → return `"idle"`. A shared-runtime session answers `"no_turn"`
     only when the engine owes it no prompt answer; a turn its handle stopped
     tracking while the engine still runs it is cancelled by session id and answers
     `"acked"` or `"timeout"` (acp-client.md, the cancel-unacked paragraph).
   - `"timeout"` or `"error"` → fall through to hard kill. A shared-runtime turn
     that ended on the session handle's own synthesized unacked-cancel terminal
     (`STOP_REASON_CANCEL_UNACKED`, `cancel_went_unacked`) is a `"timeout"`, not
     an ack: the agent never answered the cancel and may still be running it.
5. Hard kill: `reset(key, stop_shared_children=True)` (stops the sub-agent runs that share the parent's process first) → fire-and-forget `_respawn_as(key, allocation_identity(...))` task, the stopped session's own identity → call `on_hard` callback → return `"hard"`.

With `holder` (the Crew API's stop of one named turn) every step above touches the
session only while `session.turn_owner is holder`. It is read before step 0, in the
step that sends the cancel; again after an unanswered cancel; and as the reset's
`refuse_if`, in the lock hold that pops the session. A turn can end and give the
session back while its cancel is unanswered, and the next holder, such as a
scheduled run, would otherwise lose its session to that reset. A stop that finds
another holder, or none, returns `"idle"`, restarts nothing and leaves the session's
queue where it is.

### Session-scoped Stop record

`SessionManager.stop_generation(key)` reads the count from step 1 (0 for a key
never stopped). It exists because a channel-born dashboard slot runs its turns
on the channel's session (`effective_session_key` returns
`linked_session_key`), so a stop issued on the channel side reaches
`stop_turn()` and the provider cancel but never the slot's own `_stop_state`.
The dashboard runner snapshots the count at turn entry and its live Stop
signal (`_stop_pressed()`) treats any later change as a user Stop, next to the
slot's in-flight state and the slot's own `_stop_generation`; every
end-of-turn continuation gate (refusal recovery, Stop-hook continuation,
promise-only recovery, post-compaction continuation) reads that one signal.

Lifetime: the record is keyed by session key rather than stored on the
`_Session` object, so it survives the `reset()` a hard stop performs (a flag on
the session would vanish with the very turn it stopped). It is popped on the
teardown paths that end the key's conversation for good -- `remove()`,
`remove_if_unclaimed()`, `destroy()`, and the identity-sweep retirement --
beside the sibling per-key dicts. A Stop on a key with no live session is
recorded only while a replay gap is open on it or when the key already has a
count; the dashboard gives it one before a retry's teardown
(`keep_stops_recordable(key)`), because that retry runs in another task and so
cannot hold a gap. The count is kept, read and dropped under the canonical key, so a
Slack thread has one count whether its live session is under the bare thread ts, under
`slack:<ts>` or gone. `cancel_current()` does NOT record a stop: it
is the host's own best-effort abort (queue drain, injection retry, run
teardown), not a person pressing Stop, and must not suppress a continuation
the way a Stop does.

### A Stop during turn preparation

A dashboard turn can wait a long time before it opens its provider stream: in
fair admission, a cold session start, its context build. A Stop or Interrupt
pressed then gets `"idle"` from `stop_turn()` because no provider turn exists
yet. The handler then ends that runner itself
(`turn_stop._cancel_preparing_runner`). The exit guard names its `_TurnExit`
on the slot (`slot._preparing_turn`) for the runner's whole turn, with the
task running the guard (`_TurnExit.runner`), and compare-and-clears it; it
leaves it unset for an agent-started turn, whose native cycle only its own
stream can cancel. The handler reads `slot._preparing_turn` before it awaits
`stop_turn()`, and cancels the record's own runner task only if that record is
still the slot's, the task is not done, and the record has not opened its
stream (`reached_provider`), recorded no outcome, is not handed off, and runs
no local command (Stop leaves a local command as it was). It cancels
`_TurnExit.runner`, not `slot.task`: a bounded turn
(`turn_dispatch._bounded_turn`) runs the guard in an inner task under
`asyncio.shield`, and cancelling that task also ends fair admission's own inner
task below it, so the outer `slot.task` ends with it. The handler clears
`slot._preparing_turn` before the cancel, so a second press cannot cancel a
runner already unwinding and cut short its admission settle or its
partial-reply write. The cancelled runner's exit guard runs its tail, which
hands the queue off as at the end of any stopped turn, so a send queued during
preparation, or the card an Interrupt chose, starts once. Without the cancel a
second press found the posture back at idle and could not escalate, and the
slot kept reading running until preparation finished. The dispatch gate's
`_stop_pressed()` check stays as the backstop for a Stop that lands at the
stream edge. An `"idle"` answer for a runner that has already opened its stream
(the provider finished, the slot has not settled) cancels nothing and answers
`{"ok": true, "info": "no active turn"}`. A dashboard send still waiting in
fair admission before its runner starts has no record yet: when no runner was
cancelled, the handler cancels that wait instead (`turn_stop._cancel_admission_wait`,
`admission_entry.cancel_waiting_send`, `cancelled_by_user`). The turn ends
unstarted at once, its own hand-off drains the queue, and Stop answers
`{"ok": true}`. A Stop pressed after admission grants the send and before its
runner starts finds neither and is not caught. Tests:
`test/test_stop_during_turn_preparation.py`, `test/test_stop_during_admission_wait.py`.

A Stop recorded on the session from another surface (a linked channel) while a
turn waits in fair admission, on the send path or in `gate_turn`, reaches no
runner either. The wait's revalidation reads the session's Stop count and, when
it grew since the wait began, ends the turn unstarted once the wait ends
(`admitted_chat_turn`'s `stop_count`). Only growth counts: a teardown resetting
the count is not a Stop. An agent-started turn's `gate_turn` wait is left out,
for the same reason as above: only its own open stream can cancel its cycle.

### Cancelled-turn context restore

`_Session.prev_turn_cancelled` is a one-shot flag. `stop_turn()`
sets it only on an `acked` soft cancel (step 4 above). The channel Stop paths that
cancel the provider directly (`messaging.commands.stop_running_turn` for Discord,
Telegram and Teams, and the Feishu, iMessage, Webex, WeCom and Weixin handlers) set it
through `messaging.turn_bracket.arm_cancelled_turn`, and only when `cancel` returned
`acked` or `timeout`: a `no_turn` or `error` stopped nothing. `cancel_owned_turn()` sets
it before the provider cancel starts, so every outcome it attempts (`acked`,
`timeout`, `error`, `no_turn`) leaves the flag set; see "Owner-fenced deadline
cancel" below. The next prompt handler (dashboard `_run_chat`, Slack
`handle_message`, and the shared channel pipeline `messaging.dispatch.ChannelTurns`
through `TurnBracket.take_cancelled_turn`, and Telegram's own turn engine
`telegram/dispatch/turn_engine.py`, inline as Slack does) reads and clears it, then calls
`context.build_cancelled_turn_preamble(conversation_log, session_key)` to
re-inject the cancelled user prompt and partial assistant output. The shared
pipeline takes it once per message (a compaction replay reuses the same restore),
takes it on a monitor wake too, as the dashboard does (the wake's own rows would
otherwise read as the stopped request on the next message), passes
`user_text_range` so quick prompts, image paths and skill triggers read only the typed
text (as Slack does), and
gives it back when the turn is refused before the prompt is sent
(`EmbedAdmissionTimeout`, the turn ceiling, shutdown, a sender no longer admitted,
a stale wake). Telegram gives it back on the same refusals it has. This is
necessary because kiro-cli discards cancelled turns from its own ACP
conversation log, so the LLM has no memory of the interrupted request.

The dashboard builds the restore against the history replay the same prompt carries:
`build_cancelled_turn_preamble(conversation_log, session_key, replay=compressed)`. A
cold start rebuilds that replay from the transcript, and the first-turn history debt
stays armed after a cancel, so the first Stop of a fresh chat leaves a next prompt whose
replay already holds the stopped turn. When the replay holds the stopped request as a
whole `User:` row (compared after the image-reference strip and punctuation fold the
replay applies), the restore is `""` and the request reaches the model once, through the
replay. The replay keeps the newest rows that fit its budget, so a stopped turn whose
reply pushed the request row out of it keeps the restore: nothing else names the request.
Slack and the channel pipelines pass no replay and are unchanged. Tests:
`test/test_dashboard_first_turn_cancel_restore.py` and `TestCancelledTurnPreambleReplay`
in `test/test_history_restore_preambles.py`.

### Owner-fenced deadline cancel: `cancel_owned_turn`

`SessionManager.cancel_owned_turn(key, owner_task, wait_ack_timeout=...)` is the
native cancel the dashboard's wall-clock turn ceiling (`_bounded_turn`) sends
before it unwinds the Python stream. It is not a Stop surface and does not go
through `stop_turn()`. It returns the provider's `CancelOutcome`, or `None` when
it sends nothing. Sequence:

1. Exact-owner fence: fold the key and return `None` unless the session exists
   and `session.turn_owner is owner_task`. A deadline left over from an earlier
   turn, or a turn still waiting behind another owner, cannot cancel the turn
   that holds the lease now.
2. Known-terminal skip: if `provider_turn_is_known_terminal(session.provider)`
   proves the native turn already reached its done boundary (the Python owner is
   only finishing transcript teardown), return `None`. No cancel is sent and
   replay is not armed. A bare `no_turn` is not that proof, and a provider that
   cannot prove it stays on the cancel path.
3. Arm replay: set `session.prev_turn_cancelled = True` before the first await.
   No await sits between the owner check and entering `provider.cancel`, so a
   successor cannot take the lease first, and an ack cannot release the lease
   before the interrupted context is marked. The flag is set for every outcome
   step 4 can return (`acked`, `timeout`, `error`, `no_turn`). This is
   fail-closed on purpose: on an unacknowledged outcome the dashboard warns that
   the session must not resume until idle, and a successor that runs anyway
   still gets the cancelled prompt and partial output re-injected.
4. Send `session/cancel` via `provider.cancel(wait_ack_timeout=...)` on the exact
   provider object read in step 1, and return its outcome.

Unlike `stop_turn()`, no outcome leads to `reset()`, a hard kill, or an eager
respawn; an unacknowledged cancel leaves the runtime as it is. The caller bounds
the whole call at `max(0.1, agent.soft_stop_budget_secs) + 0.5` seconds and maps
an overrun to `timeout` and an exception to `error`. A Stop or shutdown that
arrives while that bounded window is open waits for it to settle, and the turn
then ends with the timeout error rather than a plain cancellation.

### Provider-budget banner suppression

Some model backends emit their private context-budget reminder as answer text.
Dashboard chat recognizes only the exact leading grammar `You have <count>
weighted tokens left` (a plain or comma-grouped count), ending at a line break,
at the end of the text, or glued directly to an uppercase letter
(`chat_utils.strip_provider_budget_banner`). The glued form is the observed
provider shape: the banner fused to the reply's first word with no separator. A
lowercase continuation, punctuation before glued text, quoted, embedded,
suffixed and mid-text mentions are not recognized.

Recognition proves the shape, not who wrote the bytes, so classification is
separate (`chat_utils.classify_provider_budget_banner`, called from the settle
phase `_classify_turn_banner` in `chat_turn/turn_settle.py`) and runs in a fixed
order. The checks that keep the text as the answer come first and hold on every
turn kind, typed provider recovery included, and each needs no completeness: a
typed transient retry preserves a repeated answer; any message from the
session's own human that names tokens, a budget, capacity, a quota or the
context window keeps the bytes as the answer (`chat_utils.mentions_provider_budget`
on the human's own words); and a banner whose count appears in the human's own
words this turn (the message and each steer they typed, in any language: a
request to translate a sentence that holds the figure names no topic word the
gate knows) or in a tool result delivered to the model this turn
(`_turn_tool_result_texts`), matched plainly as the banner wrote it: such a
reply may be echoing or repeating text the turn can see, so it stays the
answer. An echo that regroups the digits (a comma the banner did not
write) or writes them in another script does not carry that exact run and
is demoted to a notice row rather than kept as the answer. A count in
neither the human's own words this turn nor a tool result this turn is the
provider's own figure.

No completeness check is needed, because nothing matched is deleted -- only
demoted. When the keep signals do not fire, a typed provider recovery (below)
carries host-minted provenance and strips the prefix while the answer after it
stays, and an ordinary turn strips a banner-only final tail after that turn
already delivered visible model output. A banner before real answer text, glued
or line-separated, and ordinary assistant text that merely resembles the banner,
stay the answer: the strip is leading-only and exact. What it strips is never
removed from the chat.

The stripped banner is demoted to a muted notice row
(`_append_provider_budget_notice`: a `notice`-role row with
`meta.kind = provider_budget_artifact`). It shows the banner text as received,
stays in the transcript after a reload, is never counted as the turn's answer,
is not mirrored to a linked channel and is not read as the answer by Stop hooks
-- a `notice` row is not speech (`system_notices.is_speech_row`), so the channel
mirror, the roster preview and the history projection all pass over it. The
banner-only turn still recovers once (below). On a typed recovery the cut-off
banner goes into the same notice row and the rest stays the answer, cut off the
slot's raw segment copy as well (`_drop_segment_head`) so the flush's hash check
holds and the answer is saved, not withheld. The settle phase and this
banner arm live in `chat_turn/turn_settle.py`, split out of `segment_flush` for
the file-line cap; `compose` binds the module like its siblings, so behaviour is
unchanged. This is interim and dashboard-chat only: recognising the banner at the
ACP layer beside `AcpEvent.control_notice`, whose rule this follows -- a guessed
notice is never dropped and never counted as the answer -- is #18970's follow-up.

The capacity-topic gate (`chat_utils.mentions_provider_budget`) is a topic
test, not a wording list: it fails open on the words `token`, `budget`,
`capacity`, `quota`, `allowance` and `context window` in any sentence shape,
whitespace folded first. A list of question shapes cannot be complete (people
ask "how many tokens are left", "how many I can still use", "whether I have any
tokens left", "the number of tokens I have left" and every shape between), and
the two mistakes are not symmetric: failing open on a turn that mentions tokens
shows a leaked banner once, which is what such a turn shows without
suppression, while a missed wording deletes an answer the person asked for. So a message
about an API token or a project budget fails open too. The gate reads the turn's
own payload when it is not runner- or app-authored, plus the text of every steer
this turn positively consumed that this session's human typed. A runner- or app-authored payload, a recovery's own
continuation text among them, contributes nothing, and cancelled-turn preambles,
app context and policy text are never part of what it reads. A message another
session injected (`session_send`, with its provenance envelope) or a scheduled
job delivered is the turn's own payload and is read like typed text: such a
message that names a capacity topic keeps a banner visible, which is the
pre-suppression behaviour and loses nothing. The per-steer origin record
(`_ChatSlot._steer_user_origin`) is held past the steer RPC's acknowledgement
while the steer is still pending, because the acknowledgement precedes the
consumption echo. The turn reads the record when the echo arrives, and
`_settle_consumed_steers` then releases it; a steer the turn never consumed is
released by the turn-end requeue, which reads the same record for the requeued
entry's `directive_user_origin`. The channel mark (`_steer_channel_origin`) is
held and released in the same lockstep: the requeue reads the two as a pair, so
a channel human's acknowledged, unconsumed steer re-enters the queue as a channel
turn, never as a dashboard human's turn with the dashboard-only authority a
channel turn does not carry.

A banner-only turn sets the structural stop reason `provider_budget_artifact`
and recovers once with the post-token CONTINUE instruction on the same live
conversation. An applied terminal directive (`nothing_to_do`) outranks that: a
banner arriving after it is activity after the sanctioned quiet end, so the
banner stays out of the transcript but no stop reason, continuation or notice
follows, and the quiet end stands as a landed turn. A banner-only segment persists no assistant
answer row (only the muted notice row above), so the turn's file chips
never land on an earlier turn's answer; a regeneration whose prior answers are
still pending persists its selector row so those answers survive. Otherwise an
empty assistant frame clears the streamed banner before the segment boundary can
finalize or speak it. The approval mode does not gate the continuation: under
YOLO, session trust and scoped unattended trust it is queued and runs exactly as
the post-token transient retry does, because it re-drives the same request that
retry re-drives and no harm separates a banner-triggered continuation from a
5xx-triggered one. The queued entry carries
`RecoveryProvenance.PROVIDER_BUDGET_ARTIFACT`; the post-token transient retry
carries `RecoveryProvenance.TRANSIENT_RETRY` for the same text. Every requeue
within the current recovery episode carries its recognized tag forward; a
producer that starts a new episode omits it, and an intentional ownership change
stamps the replacement tag explicitly. A requeue remains in that episode while
no output has been delivered (`_turn_emitted` is false), or, for refusal
fallback, while no tool has fired (`_turn_tool_calls == 0`); delivered output or
a fired tool starts a new episode. Queue drain copies the tag onto the persisted
inject row, and `_run_chat` reads that row as the sole recovery owner: only
provider-budget provenance may strip banner text. The provider-budget entry
arms the continuation replay record and is purged by the same Stop-generation,
rebind and user-intervention check as the promise-only and compaction
continuations. A Stop-hook continuation queues behind it. The one-shot
allowance is shared with the transient retry, so a repeated banner ends in a
notice instead of a loop. The tag value equals the stop reason so producer and
consumer cannot drift.

### A cut turn below wake-ups

A chat's own reminder, a job's report (`cron`), a webhook message or an MCP resource
event that waited while the gateway was down runs as a turn of its own right after the
start. The newest turn is then finished, so `is_turn_interrupted` says no, while the turn
the restart cut still has no answer. `dashboard/cut_turn.py::cut_turn_end` finds that
turn: it walks back over wake-ups alone to the row a restart or a close left
(`gateway_restart_interruption`, `chat_close_interruption`). A message, a Resume that
settled it, a Stop, a loop's cycle or a sub-agent's report above it ends the walk, since each
is a newer turn of the chat's own work. A Resume that failed, the automatic retry of a
wake-up and a wake-up that a second restart cut, with its own Resume, are passed. A wake-up of the chat is known by its delivery ids
(`sch_`, `schq_`, `schp_`), because a person's message from a chat app has a delivery id too.

Its readers are what offers and runs a Resume: the slot row's `interrupted`, the Continue
endpoint, the bulk Resume, and the composer (`cutTurnBelowWakes` in
`website/src/store/chat/selectors.ts`). Only a person's press goes below
a wake-up (`continue_slot_turn(below_wakes=True)`). A resume that the gateway or an agent
starts goes on with the newest turn, so a request that a crash cut waits for the person.
The row of a press that goes below names its turn in `meta.cutTurn`: by its opener, or by
the row the restart or the close left under it when the window starts after the opener (a
turn longer than the 500 rows a restored chat keeps). The Resume of a cut Resume keeps
that mark when it goes on with the whole window. Below a wake-up it keeps only a mark that
names no opener in the window, and otherwise names the turn as a first press does: the
rows an opener's key selects end above the wake-up, without a steer into the cut Resume.
Without a mark a Resume
belongs to the turn right above it. The Resume keeps the limits of the cut request
(`rows_to_continue`), and its prompt names that request (next section), because the newest
one the session holds is the wake-up's. `is_turn_interrupted` itself is unchanged: its
other readers ask about the newest turn. The bulk Resume's age limit reads the cut turn,
not the wake-up after it. When the newest wake-up finished and the reply that offers
choices came after the cut turn, the row says `interrupted_below_wakes` too:
`interrupted` is then about the older turn, for Resume only, and those choices stay open
(`_offered` of the inbox route, `offeredReplyOptions` in the dashboard). A wake-up that
wrote no reply does not reopen the choices of the cut turn: the field is false, and the
send gate refuses them (`offered_above_cut`, which `live_choice` reads too). The
restored tail of an unopened chat keeps the delivery ids for this.

### Interrupted-turn context restore

kiro-cli appends a prompt to `<sid>.jsonl` only once the model has answered
it, so a turn cut off by the serving process dying (a gateway restart, a crash,
a recycled runtime) is never written, and `session/load` restores the
conversation without it. A natively resumed session gets no Kiro Crew replay,
so the dashboard's Resume press (`_MANUAL_RESUME_MSG`) and the automatic
connection-lost and session-busy recoveries (`_CONN_RECOVER_MSG`,
`_BUSY_RECOVER_MSG`) would ask the model to finish a
request it cannot see. When either runs on a session that THIS turn resumed
natively (`is_new` and the provider has history), or on that session after an
attempt that carried the restore did not land (the model refused it, so the engine
dropped the prompt with the restore in it; `slot._owed_cut_turn` keeps the block until
`cut_turn.settle_cut_turn` drops it: when a prompt lands, or when a newer request ran (a
command such as `/compact` is none);
a retry names its turn in `meta.cutTurn` and builds its block again), or on any session
for a Resume whose row names a turn below wake-ups (on a replayed session too),
`_run_chat` prepends
`context.build_interrupted_turn_preamble(slot.messages, current=...)` to the
final prompt AFTER the egress scrub (its markers are registered in
`_STRUCTURAL_MARKER_RES`, so a copy planted in transcript or tool text is
neutralized; the restored payload is scrubbed by the builder): the
newest turn opener before the resume row (a user, nudge or sub-agent row, or an
`inject` whose kind is in `dashboard.state.TURN_OPENING_INJECT_KINDS` -- a cron,
app, workflow, heartbeat, synthesis or automation-notice delivery; a recovery inject such as an earlier Resume press is
walked past) plus the assistant text it had streamed, bracketed `[INTERRUPTED TURN …]` / `[END INTERRUPTED TURN]`.
A Resume whose turn has no opener in the window gets no block, and the newest opener, a
wake-up's, is not taken for it. Nor is it taken when an earlier Resume, marked with the cut
turn, went on below that wake-up: the block is then the cut turn's rows and the Resume's
after them, steers included, without the wake-up's own, down a chain of such Resumes, and
there is none when the window does not hold the cut turn (`cut_turn._resumed_rows`).
A mid-turn steer (a `user` row, a monitor wake's `nudge` row, or a sub-agent result's
`subagent` row steered into a completion turn, whose `meta.steer` is
true, `replay._is_steer_row`)
never opens the turn: the walk passes it on the way to the opener, and each steer
is carried in the partial output, in the order it was sent, prefixed
`[Steered mid-turn]`. A steer whose `meta.steerState` is `requeued`, `retracted` or
`superseded` is walked past but not carried: the turn never took it (a requeued
steer runs as its own turn from the queue; a retracted one was taken back). `superseded` marks a requeued row once that turn has
written its own row with the same text; the client stops drawing the old row, and
its `meta.supersededBy` names the new row's `mid` so pins and links land there. A window that holds steers but no opener restores nothing. The partial
output's length cap bounds the assistant text alone, cut where it always was; a
carried steer never spends it (each steer is capped like the request), so a
redirect sent after a long stream is kept.
With Runtime Fabric on that cut keeps the END of the text (`cut_answer_fabric.py`), as a
model told to go on from where its answer stopped can write the last part a second time when
it is given the first part alone. An eighth of the room holds the start and the rest the end,
with the number of characters left out between them. The end of the prompt says that the user
has all of it on the screen and that none of it is to be written again, and, if it is
complete, to say only that: the model can see it in the end it is given, while an engine says
nothing between an answer's last words and the end of its turn. That is left out where the
reply is read without the cut part: in a chat with a linked thread, in a scheduled job's tab,
whose job can record the reply as its result, in a chat a desktop routine made, whose history
keeps the newest reply, and in a Bot's worker, whose Bot reads the newest reply alone. A task
given by live voice is read that way too and still gets it: the voice then says that the work
is complete, and what came of it stands in the task's chat. Where the owner has redaction on, the text is masked before it is cut, so
no edge of the cut splits a secret. A stopped turn's restore and the crash text of a Task
Runner step are cut by the same rule. Pinned by `test_cut_answer_fabric.py`.
A system notice the gateway wrote into the turn (an `assistant` row that
`system_notice_kinds.is_system_notice` names, such as the compact-after-turn notice)
is not the model's text: it is left out of the partial output and spends none of
the cap.
Only a `role=user` opener is framed as the user's most recent request; a nudge,
sub-agent, cron, app (`mcp_app`) or synthesis opener is labelled as an automated
delivery of that kind (`replay._interrupted_opener_kind`), never as something the
user typed. A cold
start that replays (Tool Search on a dashboard chat, a failed load) already
carries the turn and gets no preamble. A session whose ONLY turn was
interrupted is handled one layer down: `SessionMap.get` prunes a sid whose
`<sid>.jsonl` holds no turn, so that start replays instead of loading.

### Edit rewind context boundary

Dashboard Edit + Send replaces the ACP session and rebuilds context from the
retained canonical history. The discarded suffix is excluded from session
replay, stop recovery, and persisted-history context, and a background job's
result that no turn read yet is told no more; stable memory, rules,
skills, and project context remain available.

The native conversation is discarded before the retained history rewrite, and
the cleared resume pointer is flushed durably before the rewrite is committed,
so a gateway restart cannot resurrect the discarded native session. If the
rewrite fails -- or the slot was concurrently rebound to another transcript
while it was in flight -- Edit + Send returns a 503 and restores the dashboard
slot, but it cannot restore the discarded native session; a later turn
cold-starts from the original persisted history instead of resuming it.
App-authenticated requests may rewind only a slot's own dashboard session:
a channel-linked slot is refused, because its effective session is a
conversation the app does not own.

**On the claude backend the replacement session is a fork, not a replay.** Every
assistant segment row records the adapter's `messageId` as
`meta.native_message_id`. When the last row before the edited message, skipping
runtime notices, is an assistant row carrying one, rewind leaves a `native_fork`
request (`{sid, message_id}`) on the session-map entry. The next cold start sends
`session/fork` for the discarded sid cut at that message and restores the fork
like any resume, so the retained history keeps its tool calls and results instead
of being rebuilt as text. The discarded suffix stays excluded, because the fork
copies nothing after the fork point, and the source session is left untouched.
Any write or clear of the entry's `sid` drops a pending request, so a reset
issued before the cold start wins. A backend outside
`ACP_BACKENDS_FORK_AT_MESSAGE`, an adapter below
`CLAUDE_ACP_FORK_POINT_MIN_VERSION` (0.71.0) or not advertising
`sessionCapabilities.fork`, a temporary or incognito session, a row with no id,
or a failed fork falls back to the replay above. Membership and the floor exist
because the fork point travels in claude-agent-acp's own `_meta` key, and a fork
that ignored the key would copy the edited-away suffix too.

**`edit-resend` is the same boundary, not a lighter one.** It truncates and
persists history exactly as rewind does, so it runs the same three-step sequence
— discard the native conversation, flush the cleared resume sid, then rewrite the
retained history — and refuses with `edit_resend_prepare_failed` /
`edit_resend_session_busy` / `edit_resend_save_failed` /
`edit_resend_slot_rebound` rather than reporting success on a boundary that did
not land. Its own error vocabulary is deliberate: a client must be able to tell
which endpoint refused without string-matching a sentence.

**A busy SESSION is not the same question as a busy slot.** `slot.running` tracks
only that slot's own task, while `discard_conversation` is a full teardown that
also releases the shared sub-agent runtime. So `edit-resend` applies the same
guard the sibling `reset-conversation` teardown applies before the same call, with
the same code: `slot_subagents_running` (409) via the shared
`chat_utils.subagents_attached_async` predicate, because the parent turn ends
before its children do. The predicate fails closed on an unreadable probe: unknown
children are not zero children. `skip_if_busy=True` on the discard remains the
atomic backstop for a turn admitted after these guards answered False.

**After an unplanned exit, Resume waits for the cut runs.** The boot continues the
sub-agent runs a crash cut, including those under a chat whose own turn it cut, but it
resumes no chat: such a chat keeps its Resume button until a continued run reports
back ([subagent](subagent.md), "After an unplanned exit the cut runs continue too").
Until the boot sweep has registered or
refused each of that chat's runs, `continue_slot_turn` answers the same
`slot_subagents_running` 409 (empty `runs` and `queued`), so a press cannot repeat their
spawn. Neither the hold nor the wake acts unless the start that crashed had ended its own
restore and began no planned exit. A chat whose
turn had ended (not one the exit cut) gets one system turn instead, through the wake entry
of Resume all (`chat_resume_all.start_resume_all(wakes=...)`, dispatching
`crash_wake.wake_for_notices` in place of `continue_slot_turn`), so its boot notices are
read without the person typing.

The `slot_subagents_running` 409 (`chat_api/slot_guards._subagents_attached_response`,
and Continue's `SlotContinueRefusal`) keeps `error` and `code` and names what keeps
the session attached, one field per source the predicate reads
(`_subagents_attached_detail`): `runs`, the unfinished in-memory runs as
`{id, state}` with `state` `running` or `stalled` (`null` when that probe could not
answer); `queued`, the accepted spawns with no run yet (`queued_runs_async`) as
`{id, state}`, where `state` is the task-store state of the row (`queued`,
`retry_wait`, `recovering`, `admitted`) or `queued` for a window entry with no row;
`queued_partial`, true when that listing is capped, could not read the store or is
unavailable; and `deliveries_inflight`, the results still being delivered to the
slot. Ids and states only: no task text, agent name or result. The fields are read
after the verdict, and a read that fails costs its own field, never the refusal.
Two readers show them. The dashboard (`api/apiError.slotAttachedDetail`) puts one
line naming each run and queued spawn as `id (state)` under the refusal's message,
through `friendlyErrText` for every surface that shows it and beside the Reload
alert's own copy, plus a could-not-check line when `runs` is `null` or
`queued_partial` is true.
Session-control's `target_busy` refusals (`session_reload`, `session_set_model`) and
its `session_retry` / `session_continue` refusal append the same list to their
message (`turn_control._name_attached`), so a driving agent sees what to stop.

Eight properties are load-bearing on this boundary, and each fails toward the
permissive answer if dropped. `edit-resend` carries all eight; the bullets name
each one `rewind` does not carry, so nobody reads it as already shared:

- **The edited window is prepared on a copy, and the copy is SEVERED.**
  `copy.copy` is shallow, so reassigning `messages` alone leaves `_queue`,
  `_pending`, `_question_pending`, `_on_question_retired`, and `event` aliased to
  the live slot — and `_ChatSlot.append` writes through four of them. An
  un-severed copy therefore publishes the edited row to the live stream reader
  and announces the live question cards as retired *before* any refusal path can
  run, leaving a phantom row and a card-less "needs input" behind for an edit the
  server rejected. The commit is the one place the prepared `_pending`,
  `_question_pending`, `event` state and the retirement announcement become live.
- **The slot is reserved before the awaits.** `slot.running` derives from
  `slot.task` and the send path is not serialized on `slot._lock`, so a send
  arriving while a durable boundary is pending would otherwise see an idle slot
  and dispatch a competing turn that the commit then erases. The reservation
  publishes a dispatch task that runs the turn only on commit; on abort it hands
  a send it diverted to the queue to the canonical successor dispatch, so nothing
  is stranded. An entry queued *before* the reservation keeps its own trigger.
- **The commit re-checks its target on every path**, success included, through
  ONE predicate so no path can check a different subset. Three axes move
  independently across the awaits: the **transcript key** (a cron or workflow
  injection re-links the slot; the snapshot froze the old routing, so the save's
  own `expected_history_key` guard cannot see the live slot move and only this
  loop-side check can), the **slot object** (a close-and-recreate under the same
  name is a different conversation that leaves the transcript key unchanged, so
  only object identity catches it), and the **dispatch reservation** (if
  something else has taken `slot.task`, committing would run this handler's turn
  alongside whatever now owns the slot — two concurrent turns writing one
  window). Any of the three refuses with a retryable 503.
- **The commit predicate does not cover the durable write; the CLOSE path orders
  it instead.** Every call to the commit predicate above happens AFTER the save
  has settled, so for the file it is a post-mortem: it can refuse the live commit
  and the dispatch, and it cannot un-truncate a transcript that has already been
  replaced. The truncated window is frozen against ONE slot incarnation, and a
  same-name close-and-recreate can be published inside the executor wait, after
  every check the handler can run on the loop. Such a recreate resuming the same
  conversation leaves the transcript key unchanged, so `expected_history_key`
  waves it through.
  `chat_persistence._save_slot_to_history` does accept `expected_slot_name` and
  re-reads `state._slots` under the transcript lock before writing, and every
  truncating rewrite save passes it beside `expected_history_key` — regenerate,
  switch-variant, edit-resend, rewind and the fork's pending-rewrite flush
  (`test_every_truncating_rewrite_pins_slot_identity_at_the_commit_boundary`). That check is necessary but
  not sufficient, and no caller should be read as closing the race: the harm does
  not need the replacement published before the check, only that it READS the
  file after the write commits. The save holds the per-session lock across its
  whole read-modify-write, so a replacement published during the write waits and
  then hydrates from the truncated content.
  Closing it needs slot publication ordered against the persistence commit, and
  that ordering exists at the retraction that hands a reused name to a
  replacement: **`close_slot`**. It fences the slot with `begin_close`, waits for
  the slot's registered **guarded writes** — a truncating save, meaning one
  carrying an authorized `expected_history_key` — and only then pops the name.
  The registry `slot._guarded_history_writes` holds the writes' executor FUTURES,
  not a count, because a count released in an awaiter's `finally` reads zero the
  moment that awaiter is cancelled while its worker thread runs on to the rename.
  `save_slot_off_loop` registers every guarded write it dispatches;
  `chat_rewind.api_chat_slot_rewind` calls `register_guarded_history_write` on
  its own `asyncio.to_thread` save, which is the one truncating write that does
  not go through that helper.
  A truncating save is one that rewrites the window rather than appending to it:
  it passes an explicit `messages` snapshot, or `rewrite=True`. EVERY one of them
  carries an authorized transcript key, the fork's pending-rewrite flush
  (`chat_fork`) included — without the key a truncating save skips the fence, the
  registration AND the in-lock routing re-read, leaving it less ordered against a
  retraction than the ones that are fenced. The enumeration is read from the
  syntax tree by a test, so the population cannot grow quietly.
  A registered write must never be cancelled by its own handler. Cancelling it
  makes the task DONE, the done callback drops it from the registry, and the
  worker thread runs on to the rename with nothing left to order against it --
  the same hole, reached from the cancellation path instead of the dispatch one.
  So every await on a registered task is shielded, including the awaits in a
  cancellation drain, and each drain is bounded (`_SAVE_DRAIN_ATTEMPTS`) so a
  cancel storm cannot spin. A task that never settles stays pending and stays
  registered, which is what the close needs.
  The periodic writer honours the same fence: `flush_slot_now` returns without
  writing while `slot.is_closing`, and leaves `_dirty` armed. A fenced slot is
  still the occupant of its name until the pop, so the five-second pass still
  visits it, and that write is not a registered guarded write, so the
  retraction's wait cannot see it — a tick landing between fence and pop would
  overwrite whatever adopts the name next. A close that completes persists the
  window itself through its archival save; a close that is abandoned lets the
  next pass write the owed value.
  That fence is necessary but NOT sufficient, for the same reason the whole
  ordering exists: it is read on the flush executor thread while the retraction
  runs on the loop, and the write reaches the transcript lock only after the
  snapshot, routing and retention stretch. So the periodic save also passes
  `expected_slot_name`, which decides INSIDE the lock with no await before the
  write. It matters more here than elsewhere: a periodic save is a full metadata
  rebuild and does not request the `rows_only` deferral that keeps another
  holder's folder, title and tag.
  That in-lock refusal keeps the write OWED (`_keep_owed_after_refusal`, kept with
  the save's other refusal rules in `dashboard/slot_persistence/write_guards.py`),
  for the reason its own docstring gives: `flush_slot_now` clears `_dirty` on any return
  that did not raise, so a guard refusing without re-arming erases the only
  in-memory witness of an edit it never wrote. An in-place edit has no
  substitute witness — the popped slot is outside the registry the periodic pass
  walks, and its window length matches disk.
  A refusal is a DEFERRAL, not a loss: it marks the slot `_dirty` so the
  periodic flush retries the write once the fence is down. That matters because
  the metadata-only mutations — a recreate's title, a folder filing, a tag, a pin
  — save with `force=True`, set no `_dirty` of their own, and publish on the
  acknowledged edit without reading the return; and a close can raise the fence
  and then leave the slot live, since it refuses on a breached wait and the sweep
  raises and releases the fence around a deferral. Without the arming, an edit
  landing in that window is dropped and the old value returns after a restart.
  The pair is decidable in BOTH directions because each dispatch seam re-reads
  the fence with no suspension between the read and the registration: either the
  fence is up and the write refuses, or the write is registered and the close
  waits for it. A write that outlasts the 5-second ceiling **refuses the close**
  (`SlotCloseError` code `history_write_running`); the tab stays open and
  retryable rather than having its name retracted with a thread still writing.
  `close_slot` is the only retraction that WAITS, because it is the only one
  obliged to finish — the person asked for it.
  A wait can outlast the slot's hold on its name: another close pops it and a
  send recreates the key. So after the guarded-write wait, after the app close
  hook, and right before the pop (the nudge retirements wait on the AutoNudge
  lock), the close checks that the slot still holds the name and otherwise
  refuses with 409 `slot_replaced`: the retirements resolve the loop by key and
  the pop is by key, so either would act on the replacement. The refusal
  releases only that close's own fence and puts nothing back, since the
  original is gone.
  The fence itself is a DEPTH, not a flag, because two retractions can overlap
  on one slot: the close suspends inside its wait and the sweep can reach the
  same slot meanwhile. With a shared flag, whichever finished first cleared the
  fence for both, and the other's remaining awaits ran unfenced — which is the
  window the fence exists to close, since the dispatch-seam re-reads read
  exactly this value. Counting means each holder releases only its own
  acquisition; `cancel_close` floors at zero so an unmatched release cannot make
  a later `begin_close` read as not-closing. The sweep additionally skips a slot
  that is already closing, BEFORE raising its own fence, since after that it
  could not tell its acquisition from the other holder's.
  The bulk stale-slot sweep pops each slot itself and is fenced too, but it
  DEFERS instead of waiting. Staleness is judged from last recorded activity,
  and a truncating save's HANDLER can be in flight far longer than its worker
  thread — a rewind on a conversation nobody has touched for days is admitted,
  awaits its native teardown, and only then dispatches — so a stale slot can
  carry a guarded write. A pending guarded write is itself proof the tab is not
  idle, whatever its timestamps say, so the sweep reads the registry
  SYNCHRONOUSLY behind the fence and leaves such a slot for the next sweep,
  reporting it in `failed`. Waiting there would be worse than useless: the
  handlers that produce a guarded write publish a task on the same slot in the
  same breath, so a wait would hold the sweep open exactly while the tab is
  being edited and the pop after it would cancel that turn. Deferring removes
  that window by construction, and the fence is what makes the synchronous
  read sound: with it up no new guarded write can be dispatched, so an empty
  reading stays empty through the pop. There is deliberately NO await between
  that fence and that pop. The sweep also releases the fence itself where a
  failed archive restores the slot, since it has no `close_slot` wrapper to do
  that for it.
  Residuals, deliberately: `_materialise_slot_from_history` publishes a slot
  rebuilt from disk rather than retracting a live one, so it keeps only the
  narrower in-lock `expected_slot_name` re-read. The history-delete pop in
  `handlers/sessions_parts/slot_teardown.py` needs no wait for a different reason: `delete_session`
  unlinks under the SAME `_locked` region the save takes, so the **delete-won
  guard** refuses the write outright instead of resurrecting the transcript.
  Making registration automatic at the `_save_slot_to_history` layer, so a new
  truncating caller cannot opt out, and making `pop_slot` an enforced chokepoint
  rather than a facade, are open gaps.
- **The periodic dirty-slot flush is excluded for the whole rewrite.** Because
  the live slot keeps the full window until the commit, a flush tick can snapshot
  that stale window, block behind the rewrite on the per-session history lock,
  and then write the snapshot back on top — restoring every message the rewrite
  just discarded. `edit-resend` therefore saves through
  `chat_persistence.save_slot_off_loop` (with `expected_history_key` and
  `expected_slot_name`, and
  `best_effort=False` so a failure reaches its 503 rather than being swallowed
  and re-armed as a dirty retry) instead of a bare `asyncio.to_thread`. That
  helper raises `slot._metadata_persist_inflight` around the write and lowers it
  in a `finally` — the flag `flush_slot_now` already honours to keep the unpinned
  periodic writer off a slot with a guarded write pending. Shielding the
  *wrapper* rather than the inner future is what keeps the exclusion held: a
  cancellation reaching the shield leaves the coroutine running, so its `finally`
  cannot release the flag early.
  That counter and `_guarded_history_writes` are different mechanisms with
  different consumers and are not interchangeable: the counter answers
  `flush_slot_now`, whose question is whether the periodic writer may start, and
  an awaiter's cancellation lowering it early is the correct answer there. The
  close's question is whether the worker THREAD has returned, which only the
  future can answer.
- **The cancellation drain survives REPEATED cancellation.** The worker thread
  cannot be interrupted, so once the rewrite starts it lands whether the handler
  lives or not; the handler therefore has to learn the outcome and commit to
  match. `CancelledError` is a `BaseException`, so a second cancellation — a
  gateway shutdown reaching a handler already unwinding from a client disconnect
  — is not absorbed by an `except Exception` and a bare `await` on the save task
  abandons a landed rewrite. `edit-resend` re-shields the drain a bounded number
  of times (`_SAVE_DRAIN_ATTEMPTS`) and reads the outcome off the **settled**
  task rather than awaiting it, so a cancel landing between the two cannot lose
  it. Giving up leaves the live slot untouched, which is the safe half of the
  desync. `rewind` does the same (`chat_rewind._SAVE_DRAIN_ATTEMPTS`), reading
  the outcome off the settled task.
- **A row that arrives during the boundary is carried, not replaced away.**
  `workflow_inject` and `cron_inject` append through `append_and_surface` /
  `slot.append` on the event loop and take no `slot._lock`, so a completion
  landing mid-boundary reaches the live window while the boundary holds the lock.
  A wholesale `slot.messages = prospective_slot.messages` drops it, and the
  rewrite save cannot restore it because a rewrite deliberately skips the
  cross-process-append scan (`collect_foreign = not rewrite`) — leaving the row
  in neither the window nor the file. `edit-resend` therefore carries arrived
  rows (identified by row object, since the window front can be trimmed and a
  restore-path row has no `meta.mid`) onto the committed window and pending
  queue. Appending them after the prospective window is the correct order, not
  merely a convenient one: `monotonic_transcript_ts` only ever moves a row
  forward, so an arrived row can never be stamped *earlier* than the edited one —
  but it can be stamped **identically**, because on a coarse clock (Windows ticks
  in ~15.6 ms steps) both appends read the same instant, and list order is what
  separates that tie. Its question map is **retired in place** rather than adopted or
  intersected: the commit deletes exactly the ids the edit retired, so a card answered
  during the boundary stays retired (the answer pops it from the live dict) and a card
  raised during the boundary survives (an intersection against the frozen copy would
  erase it). A carried row reaches disk
  the ordinary way — the commit sets `_dirty`, so the next periodic flush writes
  the merged window — and deliberately **not** through a second guarded save
  after the commit: no await may sit between the commit and the dispatch release
  (see the next bullet), so that write is not available without paying a worse
  failure. **`rewind` applies the same delta commit**: it carries arrived rows in
  both the window and the pending queue, drops a row the client already drained rather
  than requeueing it, and retires question ids in place. The identity sets keep the
  pre-await rows RETAINED, because an `id()` is only an identity while something holds
  a reference and a cap trim would otherwise let a freed row's address be reused by an
  arrival. The other rewrite-save callers (`regenerate`, `fork`) are **deliberately
  still open** to the injected-row loss; closing them belongs with the shared boundary
  contract rather than one endpoint, and the fixed subset is exactly `rewind` and
  `edit-resend`.
- **The commit and the dispatch release are separated by no await.** Once the
  live slot has adopted the truncated window, the reserved dispatch is armed and
  only `dispatch_ready.set()` in the handler's `finally` is left to run. An await
  in that gap lets a cron or workflow completion rebind the slot, and the
  released dispatch then runs the edited prompt against ANOTHER conversation —
  and the commit-target fence cannot rescue it, because refusing after the live
  slot has adopted the truncated window would leave a truncation with no turn.
  So post-commit work is left to the next periodic flush rather than awaited
  here. **`rewind` still awaits its orphan-session cleanup in that gap**, so it
  remains exposed.
- **App ownership is authorized through the shared gate**
  (`slot_ownership.deny_app_slot_session_access`, plus `_reauthorize_after_await` across the
  body-read await), because discarding a native conversation is a destructive
  capability. It authorizes the `_app` binding, the effective SESSION key, and
  the TRANSCRIPT key, so a channel-linked slot and an unbound channel-origin slot
  are both covered by one check rather than a per-endpoint link test. Denials are
  404, not 403 — indistinguishable from a missing slot (anti-enumeration); the
  real reason is in the SEL audit log.

### Eager Respawn

After a hard kill, `stop_turn` starts the successor in a background task so the next user message finds a warm session: `_respawn_as(key, allocation_identity(owner, key, session))`, the same call the reset successor makes, so the successor keeps the stopped session's agent, crew member, approval policy, cwd, channel, model and harness, and the chat runs on the agent it is set to. Like the reset successor, it re-arms its first-turn observation from the flags the start returned (FRESH or RESUMED), so a failed native resume after a hard Stop replays the history as after a reset. On failure, logs at debug and does nothing — the next message triggers `get_or_create` again via the normal path. A `remove` or `destroy` of the key while it starts ends it (see the `remove` row), and one that lands during the Stop itself starts none at all: after a close during the cancel wait the Stop finds its session gone and ends nothing more (no abort, no late park, no reset, so a reopened chat's new session is left alone; the reset passes `expect_session`), and a close during the abort or the reset's teardown marks the Stop's own task, tracked in `respawns` until the reset returns. `_eager_respawn(key)` (an agentless `get_or_create(key)` and its release) is not on the Stop path.

## Session Resume (SessionMap)

Persistent mapping of session key → kiro-cli session id, stored at
`~/.kiro/crew/session_map.json`. Enables `session/load` to restore full
kiro-cli conversation history when a session is recycled.

**Only long-lived conversational sessions are mapped.** Stateless sessions
(cron, subagent, taskrunner, channel, secretary, side, heartbeat/background,
`wf-author:` workflow authoring, and `wf-pool:` warm workflow-pool workers) are
excluded from resume mapping. The prefixed keys match `_STATELESS_PREFIXES`;
`_bg` and `_hb` are excluded by the sibling persistent-key check in the same
stateless classification, not by a prefix. A `wf-author:` session is also explicitly
destroyed after each authoring attempt, which shuts down its provider, removes its
registry entry, and deletes any stale map entry; stateless classification prevents
resume lookup or persistence during acquisition. The `wf-pool:` prefix keeps
per-run pooled workers (workflows/agent_pool.py) from persisting a session_map entry
or resuming a prior transcript — their hard-reset fallback must hand the next task
a clean session, never a `session/load` replay of the previous task's conversation.
The `side:` prefix is included so
`/side` conversations never resume across KiroCrew restarts — each cold-start
triggers `is_first_turn=True` in `build_side_message` which re-seeds the
parent snapshot + accumulated side history.
The `thread:` prefix (a reply thread on a Bot chat message,
[history](history.md#reply-threads-on-bot-chat-messages-dashboardchat_threadspy))
is included for the same reason: `build_thread_message` re-seeds the whole
envelope on a cold session.
A `hook:` webhook session is not stateless: it is mapped while its turn runs, and
`_run_hook_agent` forgets the mapping (`forget_conversation`) after the turn's reset, so a
call that reuses its `sessionKey` starts a fresh conversation, unless a sub-agent of the turn
still owes it a report (see the `ends_conversation` callers below). A new hook session's first
prompt carries no logged exchange of the key either (`build_message` with
`compressed_history=""` and `conversation_reset=True`).

**Lifecycle:**
- `get_or_create()`: looks up mapping → if found and `.json` file exists,
  calls `set_resume_session_id` on the ACP client and skips warm pool. After
  `ensure_ready()`, saves the new `session_key → session_id` mapping.
- `reset()`: does NOT delete mapping — the kiro-cli session file persists
  on disk. Next `get_or_create` will try `session/load`.
- `remove()`: PRESERVES the mapping — revivable teardown (tab close, agent
  switch, idle kill); the next `get_or_create` resumes.
- `destroy()` / `destroy_if()`: delete the mapping — permanent removal, no
  resume expected.
- `close_all()`: saves all active mappings before killing processes.
- `start_pool()`: prunes stale entries (files deleted by kiro-cli GC).

**A file the load cannot use is never written over unread.** One leading UTF-8
byte-order mark reads normally. A file that is not a JSON object, or holds rows of
which none is usable, starts the map empty, and the first write moves it to
`session_map.json.corrupt-<utc>` before landing; a failed move fails that write and the state stays owed. Only a read that
raises `FileNotFoundError` proves the file absent and starts an empty map that may
write; `Path.exists` proves nothing, since it can answer False for a folder that
cannot be entered. A file whose read raises any other `OSError` is left alone, and
every write raises until an async flush re-reads it or a restart does
(`session_map_store._load`, `_write_payload`).
A map left empty by either failure, unread or kept aside, knows none of its rows, so a
reader that acts on a MISSING row asks `bindings_unknown()` first: storage cleanup
starts no batch (`_MapBackedRefresh`) and a late Slack Trust click is refused
(`_grant_late_trust`).
The deferred flush and `aflush` all wait for one re-read, run in a worker thread
and never under `_MAP_LOCK`; inline writes keep raising until it has run. It
adopts the file beside the keys written since only when the file holds none of
them and no entry in memory binds a Slack thread or a mirror, whose one-owner
checks could not see the file (`_reread_after_failed_load`). A key removed in
memory since then comes back from the file, as it would after a restart.
Otherwise, or when the re-read fails or does not parse, writes raise until a
restart reads the file. While writes raise, `/api/status` reports
`session_map_writes_refused: true` (from `SessionMap.writes_refused()`) with the
remedy in `session_map_remedy`, which `kirocrew status` prints as a `Session map:`
line; otherwise they read `false` and `""`.

**The app a conversation belongs to.** An entry may carry `owning_app`, the app its
session was opened under. It matters for an app-keyed allocation: one that names an
`owning_app` for a key that is not stateless and is spelled `<owning_app>-...`, the
grammar of an app's agent-turn keys. `<app>-<id>` keys are not stateless, so they
resume across restarts, and an app name may contain `-`, so the key alone does not say
whose it is. Such an allocation is refused with `session_map.AppConversationRefused`
(`session_map_selection.require_app_conversation`) when the key's entry names another
app or the map cannot say, twice: before `get_or_create` reads the key's saved session
id, so no other app's conversation is loaded, and again under the registration lock
before it records one, so a start that ran while another app's session took the key
records nothing over it (its provider is hard-killed by the same handler a fenced
registration uses). Otherwise `get_or_create` writes the field beside the session id it
records (`SessionMap.stamp_app_owner`). It is written once: an entry that already names
an app keeps it, and every later write of the entry (`set`, `clear_sid`, the stale
repair) leaves it, so it goes only with the entry. `SessionMap.app_owner(key)` reads it
in memory: `None` for no entry, `""` for an entry that names none (one written before
the field, or by an allocation that names no app), and `<unreadable>` for a value that
is not a string, which matches no app; it raises while `writes_refused()` holds, because
the entries in memory are then not the file's. `SessionMap.claim_app_owner(key, app)` is
the claim for an owner a caller decided rather than recorded beside a new id: it stamps an
entry that names no app and awaits `aflush` before it answers, and a write that fails
takes the stamp back and raises, so the claim counts only once the file holds it. Until
the write lands the entry answers `<claim pending>` (`PENDING_OWNER`, kept in the
instance's `_pending_owner_claims`) to every reader, which matches no app: no other call,
the claiming app's own included, is let through on a claim that may still fail. The app agent-turn SDK asks it before it
allocates and decides an entry that names none
([app-kit-platform](app-kit-platform.md), "Agent turns").

**Stored cwd after a project clear.** A resume with no `cwd` restores the
entry's stored `cwd`, so clearing a chat's project must forget it.
`SessionManager.retract_cwd(key)` drops it (`SessionMap.clear_cwd`, which keeps
the sid) and sets `cwd_retracted` on the live session. A cold start already in
flight under the key read the old `cwd` before the clear, so `retract_cwd` also
marks its reservation (`cwd_retracted_reservations`); the session it registers
starts flagged, and registration stores `""` for it. Any code that writes a
live session's `provider.cwd` back into the map (registration, the Claude sid
backfill in `get_or_create`, `close_all`, `commit_provider_switch_replay_sid`) must
write `""` for a session with
`cwd_retracted` set, or the removed directory comes back after a restart. A
reservation taken after the clear, and the replacement session, start unflagged. The slot's
`_pending_reset_clears_cwd` marks a pending reset armed by a clear, so
`_consume_pending_reset` retracts again only for that reset and a model-only
reset keeps the stored directory. `arm_project_reset(..., clears_cwd=True)` sets
that mark on every live alias, since aliases share one session.

A consume spends a reset that only project changes armed with no teardown when the Kiro Agent session under its key already runs in the chat's project (the provider's `cwd` equals `slot.project`): a new chat's first turn creates its session in the picked project after the pick armed the reset, and a teardown at that turn's end would stop what the turn started in the session, a Kiro Workflows run included. A session on any other harness holds no such run and is torn down as before. `transcript_binding.arm_project_reset` keeps the slot's `_pending_reset_project_only` mark only while no other reset is owed, and a model switch's reset (`arm_model_switch_reset`) and a session environment change clear it, so their teardown always lands.
Pinned by `test/test_project_reset_spares_a_session_in_the_project.py`.

**Earlier session ids.** A key's `sid` changes when its conversation moves to
another native session (a rewind's fork, a discard, a provider switch). Something
recorded against the earlier id would then name no key: a Kiro Agent workflow run's
parent is the chat's session when the run started, and the run keeps that parent
after a rewind ([kas-workflows](kas-workflows.md)).
So `set` keeps the id it replaces, the mapped one or the one a clear left in
`discarded_sid`, in the entry's `previous_sids` list, newest first and at most
`MAX_PREVIOUS_SIDS` (8); mapping the same id again keeps no copy.
Only an id whose entry's `provider` names a harness with its own workflow engine
(`kas`) goes into the list, since no other session parents a run; the mapped id
and `discarded_sid` are kept on every harness.
A `provider` that is not a string (a hand-edited or damaged map file) names no
harness, so its id is not kept and the new mapping is saved.
`SessionMap.sids_by_key()` answers every key's ids, the mapped one first, then
`discarded_sid`, then the earlier ones. Nothing resumes an earlier id, and nothing
but that reader uses the list.

**Module layout:** `kiro_crew.session_map` is the import path and defines `SessionMap`
itself: the constructor, the resume rule and both stale paths (`get`, `prune`, the per-read
repair), the session pointer and the per-conversation state, the privacy rows, and the
bind/unbind announcements beside the listeners they call. Every member that reads a name
tests patch through that module, or the one ACP-layer constant, is defined there. The class
binds its other members by name from three owner modules:

| Owner | Owns |
|---|---|
| `session_map_store.py` | `_MAP_LOCK` and `_guarded`, the load and the states it can leave (`writes_refused`, `bindings_unknown`), the deferred flush's scheduling and snapshot claims, and the atomic write (`batched_save`, `_save`, `flush`, `aflush`, `aclose`, `_write_payload`); the debounced task itself, `_flush_async`, stays in the facade, where tests patch its debounce |
| `session_map_links.py` | the Slack thread link and its reverse index, the channel-neutral mirror binding, the session's own link, the compare-and-clear unlinks, the mutes, the binding nonces and `ConversationOwnershipConflict` |
| `session_map_selection.py` | whom a conversation belongs to and what it runs as: the `owning_app` field (`OWNING_APP_FIELD`, read by `app_owner`, written once by `stamp_app_owner` or, saved before it answers, `claim_app_owner`), the allocation's refusal (`require_app_conversation`, `AppConversationRefused`) and the per-thread agent and project overrides |
| `session_map_sids.py` | each entry's earlier native session ids (`previous_sids`, written by `set` through `note_replaced_sid`) and `sids_by_key`, which reads them |

New work goes to the module that owns its responsibility. A bound member reads as a method of
the class: its `__qualname__`, `__module__` and signature are the ones it had when the class
was one module, and only its code object names the owner file. A module-level name that moved
(`_MAP_LOCK`, `_guarded`, `ConversationOwnershipConflict`) is imported back, so
`kiro_crew.session_map.<name>` is the owner's own object. `test/test_session_map_bindings.py`
pins the bindings, the owners' import direction and the reach of every patch the tests make
through the module.

**Mutation generation.** `SessionMap.mutation_generation()` is a counter that moves after
every in-memory change to the map. `_save()` moves it through `_touch()`, and the three
writes that save nothing call `_touch()` themselves: `_ensure_entry` creating a blank
entry, `set_slack_link` adding identical coordinates to a reverse index that lacks the
thread, and
`_reread_after_failed_load` adopting the file it re-read. So a
reader that records the counter before reading the map and finds it unchanged later knows
nothing it read has changed. `SessionManager.session_map_generation()` returns
`(id(map), counter)`; the sidebar's channel-link memo keys on it (see
learn-cron-dashboard.md, `dashboard/slot_row_memo.py`). The invariant has a source guard,
`test_every_map_store_writer_moves_the_mutation_generation`: every function in
`session_map*.py`, sync or async, that writes or rebinds `_data` or `_thread_to_session`,
or writes an entry read out of them, must call `_save()` or `_touch()`, apart from `_load`
and the helpers `_evict_rival_claimants` and `_rebuild_thread_index`, whose callers save or
touch after them.

### Asking for a fresh conversation on a slot that stays open

`POST /api/chat/slots/{slot}/reset-conversation` drops one slot's resume pointer
through the LIVE manager (`discard_conversation`), so its next turn cold-starts
instead of `session/load`-ing the accumulated conversation. The slot stays open,
the transcript stays on disk, and the map ENTRY survives with its channel
linkage.

This closes a gap rather than adding a capability: resume is key-driven and a
slot key is stable by design, which is correct for a tab reopened later and wrong
once a long-lived conversation has drifted, filled up, or outlived what it was
about. The only reachable way to break the link was `DELETE /api/sessions/{key}`,
which destroys the record in order to reset the pointer — so "start over" and
"erase this" were the same button.

**`replay` is what the caller means by "fresh", and it has to be asked for.**
Clearing the sid stops the provider resuming its own conversation — and "the
provider has no history" is precisely the condition that makes the next cold
start rebuild one from `conversation_log` as a `[CONVERSATION HISTORY]` block
(`chat_runner`, injected OUTSIDE the capped session context). So the two
mechanisms work against each other by construction: the caller discards the
conversation and the next turn is handed a reconstruction of it. Measured on one
app-owned session, that replay was 80,359 characters — 76% of the first turn's
injected context, and most of what discarding the conversation was meant to
reclaim. `discard_conversation(key, replay=False)` records a ONE-SHOT
suppression, consumed at the replay gate inside the cold-start branch so a warm
turn cannot spend it, and the route threads it from an optional `replay` field on
the request body. The default is `True`, which keeps every existing caller and
the dashboard's own copy ("Conversation history is preserved — your next message
starts a fresh process") true. Only the RE-INJECTION is suppressed: the
transcript is untouched, so the conversation stays readable in the dashboard and
on disk.

The flag cannot live on the session object the way `needs_context_reinjection`
does, because `discard_conversation` POPS that session — the decision is made by
the turn that tears the conversation down and acted on by the next turn, which
builds a new one. It is therefore a manager-level set, process-scoped on purpose:
a gateway restart also cold-starts the session, and with no reset before it the
replay is legitimate, since nobody asked for a fresh conversation and
re-anchoring is what that surface has always done. What a reset dropped stays
dropped past the first cold start through the transcript instead: a queued
discard that lands (`reset_conversation`, `_consume_pending_reset`) appends a
hidden `notice` row with `meta.kind: conversation_reset`, and every replay read
(`_replay_rows`, the context-cap seed's tool pointers, the background compaction
corpus) stops at it as at a typed `/clear` row (`clear_command.is_replay_boundary_row`).
A later cold start, such as a context-cap trim or a restart, therefore replays
only what came after the reset. When a boundary leaves no rows, replay returns
`""` rather than `None` so neither the raw-history fallback nor Slack’s parent
lookup fills it. The marker counts as neither sidebar activity nor unread. The
reset-conversation route refuses read-only archives. If a staged boundary cannot
be saved after discard, it returns `500 reset_boundary_unsaved` and leaves the
slot dirty for the next flush. Every teardown path that already clears the
compaction cooldown clears it too (`reset`, `remove`,
`retire_kiro_identity_sessions`, `remove_if_unclaimed`, `destroy`, and
`close_all`), because slot keys ARE reused and a leaked flag would starve the
NEXT holder of that key of its re-anchor.

Slot-key reuse is also why the dashboard close/teardown path re-checks identity
after it pops the slot. Both `close_slot` (shared by `api_chat_slot_delete` and
session-control's `close_target`) and `api_chat_slots_cleanup` pop `name` out of
`state._slots` and then run several AWAITS — cancel the task,
`save_slot_off_loop(..., closed=True)`, `sessions.remove(_history_key_for(name))`.
Across that window a concurrent same-key recreate (a `POST /api/chat`, or the
`session_close` MCP verb) can mint a REPLACEMENT slot under the same key, reusing
the same history key and the same session. Because both sites still hold the
popped object (`slot` / `removed`), a synchronous, race-free discriminator is
available, and there are TWO of them because the destructive steps do not all
answer to the same owner.

`_slot_still_ours(state, name, <popped>)` is the KEY-scoped one. It asks whether a
DIFFERENT object now owns the key — an absent key is the ordinary post-pop state of
every close, so `None` counts as still ours; reading it as "our object owns the key"
would make the guard fire on every close and skip the very teardown it guards. It
governs the two steps whose resource IS the key: `sessions.remove` (whose argument
is `_history_key_for(name)`, the session an unbound replacement runs on) and the
failure arms' restores (`state._slots[name] = slot` / `= removed`), which run only
when the key is still free or still the popped object and so never clobber a live
replacement. Cleanup's `archived` report is key-scoped too, and stays key-scoped:
it names slot keys, so a key with a live holder is never listed however its
transcript ended up.

`_replacement_shares_transcript(state, name, <popped>)` is the TRANSCRIPT-scoped
one, and it is what governs the `closed=True` save — because that save's argument
is not the key. It targets `slot_history_key(slot)`, so a slot carrying a
`linked_session_key` (channel-, cron- or workflow-born) writes the LINKED
transcript while a replacement minted by a plain `get_or_create_slot(name)` — what
`POST /api/chat` and the `session_close` verb take — is unbound and writes
`dashboard:{name}`. Same key, two files, so key identity cannot decide this step:
yielding the archive to a replacement that shares nothing would leave the
original's own transcript with no `closed` flag, and `channel_slots._close_stands`
reads an absent flag as "the user never dismissed this", so the reconcile pass
resurfaces the tab that was closed. The predicate therefore compares FILE identity
(`transcript_stems` on both sides) rather than key strings: `history._safe_key`
folds `slack:<ts>` and the `slack_<ts>` stem onto one `.jsonl` and a pre-migration
thread still resolves to its bare `thread_ts` stem, and the two errors are not
symmetric — over-reporting "shared" merely declines an archive the next close will
make, while under-reporting stamps `closed` on a file a live slot is writing.

When the replacement DOES share the transcript, the archive and the session
teardown are both skipped. The original was already popped and cancelled, so the
close is effectively complete for it: `close_slot` RETURNS rather than raising
`SlotCloseError`, which is what makes both its callers report success, and cleanup
takes its `continue` without counting the key archived. When it does NOT share the
transcript the archive runs normally on the original's own file and only the
key-scoped steps yield.

The `note_slot_closed` tombstone (below) still fires before these awaits for the
reconcile reader; it is NOT the vehicle for either guard, which are pure post-pop
re-checks confined to the two teardown paths.

What both guards cover is the WIDE window, not the durable write. `save_slot_off_loop`
reaches its commit through the process-wide default executor, so a recreate can
still land between the last synchronous check and the in-lock write, leaving
`closed=True` on a key a live replacement holds. That residual is what an unguarded
close carries as well, and the row is the same one a plain sequential
close-then-reopen of a reused key produces: `closed`/`closed_at` are in
`SLOT_OWNED_META_KEYS`, so the replacement's next full save drops them, and
`api_chat_slot_resume` compensates a stale flag with an in-lock compare-and-clear
(`clear_closed(..., only_if_closed_before=...)`). Closing it AT the commit needs an
ownership predicate evaluated inside `_locked(history_key)` on the write AND on the
resume's read-then-clear — a durable-metadata contract change rather than a
loop-side ordering one, so it is deliberately not what these two teardown paths do.

**A slow close names its slow stage.** On the path of a close that commits, the
shared close (`close_slot` and `_close_slot`) awaits each stage that has no bound
of its own through `_timed_close_stage`: the nudge-loop retire and its late re-run,
the app close hook, the merge-card hand-off and its late re-run, the archive save,
the session teardown, the work item close and the hand-back. A stage that reaches
`_SLOW_CLOSE_STAGE_SECS` (5 s) logs one WARNING,
`Closing slot <name>: <stage> took <n>s`. The bounded waits (the guarded-write
wait, the turn cancel, the file-change flush, the close record) are left as they
are: each is either shorter than the threshold or warns at its own bound. The
rollback arms are not timed. The gateway logs warnings and up, so this line is the
only record of where a close that outlasts a proxy's timeout spent its time. It
only measures: no ordering, bound or outcome of the close changes.

Yielding to a replacement carries four obligations, and they exist because the
state a close compensates is not all scoped the same way.

- **Key-scoped state moves with the key.** `state._restricted_keys` holds
  `dashboard:{name}` — a SESSION KEY, not a slot identity — and
  `_is_restricted_session` tests that set BEFORE it looks at the slot. So every exit
  of either teardown owes one postcondition, which is what
  `_resettle_restricted_key(state, name)` IS: the key is marked iff the slot
  currently AT `name` is restricted, an absent key counting as unrestricted. All six
  exits go through it rather than through a bare `discard` — the ordinary close
  (where the key is gone, so the marker drops and the next holder is not starved),
  and every exit that hands the key to a replacement (where it is re-derived from
  the REPLACEMENT). Re-derived, never blindly discarded: a replacement that is
  itself restricted keeps the marker, since dropping it is the fail-OPEN direction.
  Skipping it on a hand-over gives a persistent replacement an incognito original's
  403 on every memory, artifact and mcp-apps call for as long as that tab lives.
- **Slot-scoped compensation is coupled to the restore.** The failure arms owe the
  ORIGINAL two rollbacks, and both are conditional on the original getting its key
  back — not on the original merely existing. The nudge loop already is, through
  `_restore_slot_nudge_loop`'s own `state.get_slot(name) is slot` admission check.
  `notify_slot_close_undone` is coupled the same way rather than gated on
  `slot._app` alone: with a replacement on the key there is no tab to put back, so
  the dismissal DID happen for the original, and resuming the app's worker re-arms
  an autonomous crew whose `slot_key` its watchdog resolves with a bare
  `state.get_slot(...)` and no ownership test — handing the auto-approve grant, and
  then an unbounded nudge clock, to the user-owned replacement. Leaving the pause is
  the same answer the pre-save guard gives from the identical state, and it is a
  first-class visible one (a `paused_reason` row with a resume control). The bulk
  archive has no sibling here: it deliberately never calls `notify_slot_closed`, so
  it has no app dismissal to take back.
- **The original's unpersisted content is owed to its transcript, not to the
  original's slot object.** A hand-over exit stops referencing the popped
  slot, and `_flush_dirty_slots` iterates exactly `state._slots`, so an
  unreferenced slot has NO retry path: anything past its last commit —
  `messages[_disk_window_len:]`, plus a note the bulk path is still holding in
  `_deferred_notes` — would simply cease to exist from this gateway's own
  delivery paths. (A held note also has a durable copy in the
  slot's metadata line, so a dropped hold is re-delivered the next time its
  transcript loads, at a restart or a History resume, rather than lost outright
  — but deferring an acknowledged note to a hypothetical future load is not
  delivery, so the hand-over drain below
  is still what honors it in this lifetime. The hold's states and transitions,
  for both kinds of entry (the id a row carries is `meta.noteId`; the merge card
  is the entry with a `merged_from` block). The two retirement rules side by
  side: a plain note retires when a full save commits its row; a merge card
  is stamped `consumed` when its context reaches the model, then retires on the
  next ordinary full save that proves its row through the saved window or the
  durable `delivered` flag.

  | Event | Plain note | Merge card |
  |---|---|---|
  | Held at delivery | `deliver_note` (`chat_api/slot_note.py`) appends the note to `_deferred_notes` and `_persist_deferred_note_hold` writes the hold into the slot's metadata line (`persist_deferred_notes_sync`, `slot_buffers.py`) before the 200; an idle slot flushes it at once (`flush_deferred_notes`), stamping the visible row with the note's id. | Same path, with the `merged_from` block. The flush also queues the card's context on `_pending_context`, stamped `noteId` and `noteTranscript` (`flush_deferred_notes`). |
  | Full save commits the row | `build_full_line` (`slot_persistence/metadata_line.py`) drops every plain entry whose id a row in the written window carries: row and retirement land in one atomic file replace. | Entry kept, marked `delivered` (`_stamp_delivered_merge_cards`): the parent's agent reads the queued context, not the row, so the row alone retires nothing. |
  | Restart or History resume loads the transcript | `restore_deferred_note_hold` (`slot_buffers.py`, called by `metadata_codec.AppliedMeta.settle` for all three hydration purposes): a committed row leaves the entry out of the live hold (`drop_committed_restored_notes`) and records its id in `_dropped_note_ids` for row-less retirement at the next save (`committed_filtered_note_ids`); an uncommitted note stays held for the next flush. A line that carries held notes is never restored as a sidebar row (`_window_can_wait`), so today the hold settles as the window loads. Should a sidebar row ever carry one, `settle` reads the live hold and a flush on a row still pending loads the window first (`flush_deferred_notes`), so it drains a settled hold. | Same loader: a committed row, or the `delivered` mark, queues the card's context again (`committed_merge_card_contexts`) and the entry stays durable; an uncommitted card stays held. |
  | A turn takes the context | The note's context half, when it has one, drains with the rest of the queue (`take_turn_context`, `chat_turn/turn_context.py`); the hold is untouched, the row having retired it. | `take_turn_context` (`chat_turn/turn_context.py`) drains the queue and reports the card's context consumed (`_consumed_merge_contexts`); `_turn_build_prompt` (`chat_turn/prompt_assembly.py`) keeps that list on `slot._inflight_merge_contexts` for the turn. Before the drain, it awaits `resolve_turn_transcript_identity` once for the turn slot's transcript creation identity and hands the result to `take_turn_context`, which reads no transcript metadata itself: the `created_at` the slot observed as `_disk_meta_created_at`, else `""` with no read unless another same-app slot holds an unexpired card stamped with this slot's session (`_session_card_holders`; an expired card is one the mover refuses, so it is not a holder), in which case, for a slot minted beside a live twin by a create or send that has observed nothing yet, the `created_at` the conversation log reports for the slot's transcript key, read off the event loop in a worker thread (`asyncio.to_thread`, like `_read_and_tighten_turn_execution`), so the minted chat's first turn carries the card. When a holder exists `take_turn_context` hands that identity and the holder slots to `adopt_alias_note_context`, the one owner of the rule: a card moves only if the identity is non-empty and the holding slot observed the same `_disk_meta_created_at`. A chat created on a deleted chat's key has no file until its first write, and that write mints a new `created_at` (the turn's own row append via `metadata_now_iso()`, or a save with the saving slot's own `created_at`), so neither side can be the deleted file's; an empty identity on either side fails closed and leaves the card on its holding slot, unconsumed. A transcript whose metadata has no `created_at` never opens the fence, which is vacuous: `_parent_identity` (`chat_merge_back.py`) treats such a parent as unproven and the merge route queues no card on it. A turn whose session has no such holder reads no transcript metadata. A holder can close before the twin's next turn, and a twin that stays warm is never hydrated again, so `_close_slot` and the idle sweep `api_chat_slots_cleanup` (`chat_api/slot_lifecycle.py`) hand the closed slot's cards to an open twin once the slot is out of the table and its turn is gone, and the sweep and the hand-over tail (`_persist_handover_tail`, `chat_api/handover_drain.py`) again after they flush the slot's held notes (`hand_merge_cards_to_open_twin`, `chat_turn/turn_context.py`): same app, transcript and session, and a transcript creation identity equal to the one the closed slot observed (the twin's own, else the one on disk, read once off the event loop before a scan that does not suspend, and a cancelled close waits for that read rather than skipping its archive); a turn that outlives the close's bounded cancel wait and puts a card back on the popped slot triggers the same hand-off when it ends (`_hand_off_cards_when_the_turn_ends`), unless a failed save put the slot back; the move is `adopt_alias_note_context`, so its caps (seats counted as `has_pending_context_seat` counts them, held notes' context halves included) and its identity rule apply: a card that does not fit one twin goes on to the next, and one that fits none waits in the durable hold. |
  | That turn's prompt reached the model and stayed | Nothing. | `_merge_cards_reached_the_model` (`chat_turn/turn_stats.py`) decides consumption. Both consumption sites synchronously register the card in `DashboardState._consumed_merge_cards` before any await, and that entry is a STAMP-PENDING replay guard rather than the record that consumption happened: the durable stamp is the record, and nothing treats the card as consumed until the stamp's own result is checked (`persist-before-you-publish`). The landing path awaits an off-loop `stamp_consumed_merge_cards_sync` write before its save; the error-path `finally` registers the cards at its merge-card branch (`_turn_record_outcome`, `chat_turn/queue_cycle.py`) and schedules the same write as a tracked background task after the session-switch lock handback and the turn's outcome record, because teardown must not await ahead of either. Under the transcript history lock the writer sets `consumed: true` on the matching merge-card hold entry and changes nothing else. Restore and flush never queue a consumed card's context. The drain also discards an already-queued same-file copy by consulting the process registry, which covers twins and hydration that raced the disk stamp: the registry entry is KEPT once its stamp is proven, marked stamped, because a hydration that read the hold off the loop before the stamp applies that snapshot after it and its slot is not registered yet, so only the guard can suppress it; the registry is count-bounded (`_MAX_CONSUMED_MERGE_CARDS`) and eviction takes a stamped guard before any still-unstamped one. The next ordinary full save drops a consumed entry only when its window carries the row or the entry carries `delivered: true`; empty-window merges and rows-only handovers never shrink the hold. A consumed entry without row proof remains on disk but is inert: flush can deliver its row without its context. A stamp that failed or proved nothing durable keeps its replay guard. The landing path makes one attempt and never sleeps: a landing stamp that never lands leaves the turn's cards uncompleted, so the `finally` owes their stamp to its tracked task, which owns the bounded retry (`_MERGE_STAMP_ATTEMPTS` tries with a `_MERGE_STAMP_RETRY_DELAY_SECS` backoff). Stamp failure still cannot fail the turn. A crash, or attempts spent without a durable write, may re-deliver the context once. |
  | That turn's prompt never went out, kiro-cli did not keep it (on a harness whose `SessionCapabilities.keeps_prompt_on_unlanded_turn` is false, which is every harness but kiro-cli and KAS and an unknown backend too: the turn did not land, since only the Kiro kept-prompt contract is checked), or the session the next turn runs on lacks it | Nothing. | `_turn_record_outcome` (`chat_turn/queue_cycle.py`) calls `_restore_consumed_merge_contexts`, which puts the drained context back at the queue front. It writes neither the process registry nor the durable `consumed` stamp, so the next eligible turn receives the context. A verbatim recovery message carries `prefix_without_cards`, preventing the restored card from appearing twice. |
  | A flush's visible append fails | `flush_deferred_notes` (`slot_buffers.py`) writes the row before it queues the context half. A row that does not land returns the context half to the held entry, which stays held with the notes after it, so the next flush queues that context once (`test_a_restored_note_does_not_re_promote_its_context_half`). A row that lands before a callback raises counts as written: the note is not held again and its context half is queued at once (`test_a_row_that_lands_despite_a_callback_raise_is_treated_as_written`). | The card's context half takes its queue seat before the row. A row that does not land gives the seat back and returns the context half to the held entry, so a save before the retry cannot replace the card's durable entry with a copy that has lost its context (`test_a_merge_card_whose_row_fails_gives_its_seat_back_for_one_retry`). A row that lands before a callback raises keeps its one seat and is not retried (`test_a_merge_card_row_that_lands_despite_a_callback_raise_keeps_one_seat`). |
  | The hold is full | Refused when the plain count would exceed `_MAX_PLAIN_DURABLE_HOLD_ENTRIES` or the whole hold `_MAX_DURABLE_HOLD_ENTRIES` (`persist_deferred_notes_sync` raises `DeferredHoldFull`). | Refused only when the whole hold would exceed `_MAX_DURABLE_HOLD_ENTRIES`, so cards alone may fill the third share. |

  Merge cards never expire: an entry stays on disk until it retires as the table
  above describes. Only merge cards are held through consumption and until a full save proves their row because the card's
  context is the only copy of what the fork added that reaches the parent's
  agent (the agent reads the queued context, not the row) and the next merge's
  cursor (`_through_cards`, `chat_merge_back.py`) already skips the messages the
  card covers, so a card lost before a turn takes it loses the merge, whereas a
  plain note's row is its record and holding every note until consumed would
  change delivery for every existing note caller. The hold's ceiling is split the same way
  (`slot_buffers.py`): plain notes up to `_MAX_PLAIN_DURABLE_HOLD_ENTRIES`
  (`2 * MAX_DEFERRED_NOTES`, 20 with `MAX_DEFERRED_NOTES = 10`), and the whole
  hold up to `_MAX_DURABLE_HOLD_ENTRIES` (`_MAX_PLAIN_DURABLE_HOLD_ENTRIES +
  MAX_DEFERRED_NOTES`, 30), so only merge cards may fill the third share;
  `persist_deferred_notes_sync` refuses a new hold with `DeferredHoldFull` rather
  than evict a retained entry when either ceiling would be exceeded. One
  version-skew caveat: the
  retirement invariant holds only for gateways that stamp `meta.noteId` on
  delivered rows. An older gateway carries `deferred_notes` as unowned
  metadata, its flush stamps no id and its save retires nothing, so a
  downgrade-deliver-reupgrade cycle replays already-delivered notes as
  duplicates — bounded harm, and the chosen at-least-once direction, but the
  invariant silently does not hold across versions. A hold restored into an idle
  slot, because a restart cut the turn that held it, is flushed by the next turn
  a person starts (`slot_buffers.flush_restored_hold`) above that turn's user
  row: neither the queue drain nor the cycle end runs before such a turn.) The
  callers are `_api_chat_send`, the OpenAI-compatible route, a linked channel
  thread (`route_linked_thread`), an app chat-slot send that writes its own row
  (`ChatSlotSDK.send`), Edit & Resend and rewind. The last two flush on the live
  slot before they build their scratch copy, which shares the hold, and carry the
  note rows into the copy above the edited row; a refused edit leaves the notes
  delivered. Regenerate writes no row, so it flushes after it records the reply
  it replaces, and the notes stay above the new reply when the swap retires the
  old one. An immediate note on such an idle slot flushes the
  hold first (`deliver_note` calls `_flush_held_notes_if_idle` before its own row,
  and the `/note` route loads a restored sidebar row's window before it
  re-authorizes, so that flush is not skipped), so the older, already-acknowledged
  note keeps its place in the transcript and its context is queued ahead of the
  newer one. `test_held_note_turn_starts.py` scans every turn start
  in the package and fails on one that neither flushes the hold above its own row
  (above its launch, when it writes none) nor is named with the reason it does not. A close flushes the hold before
  its archive save, so each held note's visible row reaches the transcript a History
  resume reads; before the flush a note the DELETE had answered 200 for left no row
  there, only its hold entry. A note with no context half is
  retired by its row's `meta.noteId` in the same write. A note that still owes a
  context half is flushed differently while the slot is closing (`slot._closing`):
  its row carries `meta.noteRowFor` instead of `noteId`, so no save retires the
  durable entry, and the note stays in the hold marked `rowCommitted` with its context
  intact. The entry is the same `deferred_notes` entry the `/note` POST wrote; no new
  entry type is added. A restore that finds a `noteRowFor` row for an entry marks it
  `rowCommitted` (`drop_committed_restored_notes`), and a later non-closing flush
  delivers only its context to `_pending_context`, appends no second row, and records
  the id in `_dropped_note_ids` so the next full save retires it. An aborted close
  keeps the marked note, so the next turn's flush delivers its context. The flush
  in the save that COMMITS a close (`_close_slot`, the cleanup sweep and
  `_persist_handover_tail`) passes `retain=False`: it treats a `rowCommitted` note
  like a non-closing flush and records its id in `_dropped_note_ids`, so that save
  retires the entry. Any flush that delivers a `rowCommitted` note also renames its
  row's `noteRowFor` to `noteId` and marks the slot dirty, so the written row carries
  the retirement too. The hand-over's `rows_only` save keeps the replacement's
  `deferred_notes` and so retires nothing from `_dropped_note_ids`; without the
  rename a restart would mark the surviving entry `rowCommitted` and hand the closed
  slot's context to the replacement's next turn. The context half is then dropped with the closed slot, as
  the cleanup sweep does: no turn follows the close, and a
  kept entry would reach whichever turn next runs once the transcript loads again (a
  History resume, `adopt_closed`, or a restart once the session is reopened), and
  count toward the hold ceiling meanwhile. A merge card never takes the `noteRowFor`
  path: its entry already stays durable until its context is consumed (the table
  above), so its row carries `noteId` and `mergedFrom` while the slot closes too, and
  `_close_slot` hands the context the archival flush queued to an open twin once the
  archive commits. `_note_delivered_live` and
  `_note_row_committed` accept `noteRowFor` as well as `noteId`, so a `/note` POST
  whose hold write fails after a closing flush keeps the note and its context rather
  than discarding it and inviting a retry that duplicates the row. Version skew: an
  older gateway ignores `noteRowFor` and `rowCommitted`, never retires such an entry,
  and replays its row on restore, so a downgrade with a closing-window entry on disk
  shows that note's row twice. The archival flush a close runs after the pop appends its rows
  with `broadcast=False`: live delivery routes by slot name, and by then a
  replacement may hold the name. When the archive save then fails and the slot takes
  its name back, the restore arm delivers those rows live, since the tab never saw
  them. The pre-save
  exits need no store failure to reach it either; they return before the save is
  attempted, in a window that opens while a turn is in flight. So every hand-over
  exit routes through `_persist_handover_tail(state, name, slot)`, which flushes
  held notes into the window, also with `broadcast=False` because the replacement
  holds the name, and writes it with **`closed=False`**. Those rows
  belong on the ORIGINAL's own transcript whether or not the replacement shares it;
  what must not happen is the archive flag and the session teardown, not the write.
  The
  target is `slot_history_key(slot)` and never a derived `dashboard:<slot>` — the
  forced save resolves its own target the same way and REFUSES a write whose
  `expected_history_key` names a different transcript, so the derived form would
  make the drain a silent no-op for every cron-, channel- or workflow-linked slot
  and would name a row-less file in the failure log. The write is non-destructive
  against the replacement's rows in both directions: `_save_slot_to_history`'s
  foreign-append scan carries through every on-disk line the saved window does not
  represent, so rows a replacement already committed survive. The METADATA line is
  a different matter and is not the drain's to move, so the write is `rows_only`.
  `_save_slot_to_history` is otherwise authoritative for `SLOT_OWNED_META_KEYS` and
  REBUILDS that line from whichever slot it is handed, so a default save here would
  revert a title, folder, tag set or pin the replacement had already published onto
  the shared transcript (`POST /api/chat/slots` persists a folder and a pinned title
  at birth) — silently undoing an acknowledged edit, and for a tab nobody types in
  again undoing it for good, so the next restart resurrects the dismissed tab's name
  and filing. `rows_only` keeps the on-disk value for every one of those fields and
  narrows this write's ownership to `ROWS_ONLY_OWNED_META_KEYS`: the file's identity
  and accounting, which every writer maintains and which the save carries forward
  from disk anyway. The set it defers,
  `ROWS_ONLY_DEFERRED_META_KEYS`, is named in full rather than derived as
  `SLOT_OWNED_META_KEYS - ROWS_ONLY_OWNED_META_KEYS`, because that difference
  under-approximates: the slot save also writes fields that DESCRIBE an owned one
  without being owned themselves, and a title's provenance and refresh budget
  (`title_origin`, `title_refresh_mark`) travel WITH the title rather than with the
  writer. Deferring the title while keeping those commits a line matching neither
  slot — read back beside another slot's title they either unlock the background
  refresh on a name the user typed by hand or lock a generated name out of refresh
  permanently — so they are deferred with it. `created_by` and `origin` are the same
  shape with AUTHORIZATION rather than presentation behind them, so they are deferred
  too: `created_by` is what session-control's member ownership boundary reads and is
  meaningless without the `mode` deferred beside it, and `origin` must round-trip with
  the deferred `app` because the pair decides `slots:user` visibility and the
  unattended approval window. Both describe the SLOT, so on a transcript with a live
  holder the holder's are the true ones — and deferring them fails CLOSED on a line
  that carries neither, since an absent `created_by` denies and an absent `origin`
  restores to the sentinel the rehydrate paths already treat as unattributed. The
  conversation's own MONOTONE once-flags (`auto_tagged`, `human_seen`,
  `channel_origin`, `channel_folder_filed`) are set and never cleared, so two writers
  on one transcript cannot disagree about them in a way that outlives the pair; they
  stay as written. Deferring to disk is deliberately not
  the same as deriving the line from the replacement — a recreate that published
  nothing has no metadata to protect, and re-deriving from it would ERASE a real
  title and filing the two slots' shared conversation has; leaving the line alone is
  what gets both directions right with one write. **The deferral is conditional on
  there actually being another writer to defer to**, and the line's `tab_id` — minted
  per slot object, stamped by every save — is the evidence: the flag holds fields
  back only on a line ANOTHER slot published, and a line this slot published itself
  (or no line at all) takes the ordinary rebuild. Without that test the flag would
  cost the original its own uncommitted metadata: a rename, re-file, tag or pin is
  acknowledged the instant it lands in memory and persists on a later `_dirty`
  flush, and the drain runs past the pop, where no flush will ever visit that slot
  again. The two errors are not symmetric, so unprovable ownership defers: a
  deferred edit of this slot's was never committed, while a rebuild over a live
  holder's line reverts what it already published and nothing rewrites that for a
  replacement nobody types in again. `closed`/`closed_at` are deferred on the same
  asymmetry, and the drain is open-shaped without being un-closing: on another
  holder's line a `closed` flag is that holder's own DISMISSAL, so erasing it would
  resurface a tab the user put away — permanently, since the holder that wrote it is
  popped too — and re-arm the channel reconciler on it, while leaving a stale flag
  costs nothing durable, because the live holder owns those keys on its next full
  save. The only path that clears a stale flag from outside the holder is the resume
  route, and it clears one only when it can prove the close predates its own
  boundary (`clear_closed(..., only_if_closed_before=...)`, compared inside the
  store's lock), for exactly this reason: an unconditional clear reopens a
  replacement the user closed. A rows-only save carries no such boundary, so
  clearing a stale flag is instead the job of the `tab_id` fallback above: on a line THIS slot
  published there is no other holder's dismissal to lose, so the ordinary rebuild
  runs and the open-shaped write erases it. The failure arms take the same route in place of the
  restore they skip: a store that rejected the `closed=True` write can still
  accept the next one, and a lock lost to the recreate is exactly that case.
- **A drain that fails is reported, not swallowed.** `_persist_handover_tail`
  returns a named result: `rows_committed` says whether rows were owed and
  reached disk, `prompts_lost` counts the durable-eligible queued prompts whose
  only copy dies with the popped slot. The result is a tuple and therefore
  always truthy, so callers read `rows_committed` rather than testing the
  result itself — and every caller honours it, because this frame is the last
  reference to those rows, so nothing will retry and
  nothing else will ever report them. Both PRE-SAVE hand-over exits therefore turn
  a failed commit into their path's own failure: `close_slot` raises
  `SlotCloseError(code="history_save_failed")` (the same code as an ordinary failed
  archive — from the caller's side it is one thing, a close whose history write did
  not land) and cleanup adds the key to `failed`. There is nothing to roll back on
  either exit, so the report IS the whole remedy; a 200 there would claim durability
  the close does not have. The two FAILURE-arm drains need no branch of their own:
  those arms already end in `SlotCloseError` / `failed.append(name)`, so a lost tail
  reaches the caller regardless, and the drain only decides whether the rows
  survived. Every failure is also logged with the exact row count, which is the only
  report anything in the process can still make about the rows themselves. A
  non-zero `prompts_lost` additionally posts a dashboard notification naming the
  slot and the count — never the prompt text, which may belong to a restricted
  session — because the gateway log is not reachable by the person whose words
  were dropped. Survival is judged by who writes the durable line next, not by
  the slot's own persistence signature: a live transcript-sharing holder
  rebuilds the shared line on its every full save, so an owed entry survives a
  hand-over only when that holder's own queue carries it (a rehydrated holder
  restores the entries as queue cards; a fresh recreate does not), while with
  no live sharing holder the line is at rest and answers directly. An owed
  entry with no durable future is counted lost on every exit — including the
  no-write one.

Three properties the route holds, each of which fails silently if broken:

- The key comes from `effective_session_key(slot)`, never a derived
  `dashboard:<slot>`: a channel-born slot's turns run on the channel's session,
  and the derived form yields a key no session ever had — the clear finds nothing
  and the call still reports success.
- The teardown also ends the parent's sub-agent runs; see "Parent end ends the
  children" below for why that rides the release rather than being called here.
- `discard_conversation`, never `destroy`: the entry carries the Slack
  thread/channel linkage and the reverse index built from it.
- It is nonetheless a FULL teardown (provider shutdown plus
  `release_subagent_runtime`), so it takes the same guards the sibling `reload`
  route does, through the same shared helpers rather than a third policy:
  `_app_cancel_denied` on the resolved SESSION key, `provider.has_active_turn()`,
  `slot.running`, `_subagents_attached_response`, and `_switch_target_busy`.
  Each protects work invisible from outside — a turn on the session with no
  dashboard task behind it (an inbound channel message, which `slot.running`
  cannot see), a turn mid-write, children still running after their parent's
  turn ended, and another alias slot of the same session whose first turn is
  still starting (its provider is not registered yet, and this slot's
  `running` is False). `_switch_target_busy` is the predicate the slot-switch
  handlers refuse that window with. It also reads a replay gap on the key
  (`has_open_replay_gap`) as a turn in flight: a cron or channel turn that
  re-projects its KAS batch pops its session and starts a successor while it
  holds the key, so no provider is registered and no slot runs it. A switch let
  through there would commit a value the successor never receives and reset a
  session that is not there. It runs LAST, after the children probe,
  because that probe is an await a turn can begin in. The reload route reads
  the same predicate as its last check before the reset.
  The five probes above are best-effort fast paths; the authoritative guard is
  the sixth, `discard_conversation(..., skip_if_busy=True)`, which probes the
  per-session SEMAPHORE atomically with the session pop and refuses with the
  same `turn_in_flight` 409. It closes the edge the fast paths share: a turn
  holding the semaphore before its prompt is in flight is invisible to
  `has_active_turn`. This is the same contract the sibling reload route rests
  on, so the two teardowns keep one notion of "busy". The same call passes
  `refuse_if=SessionManager.restoring_start_in_flight(key)`, read in the same
  lock hold: it refuses while an allocation holds the key with no session
  registered yet and the start may bring back the saved conversation (a resume
  prefetch is announced for the key, or the map still holds its `sid`). The
  tab's resume prefetch after a focus `session/load`s the old conversation in
  that window; the discard would pop nothing and clear the pointer, and the
  start would then register the old conversation and map its id again while
  the route answered `reset: true`. A new chat's eager start has nothing to
  bring back, so a reset during it takes, and a press once the load lands
  takes too. Of the route's refusal
  paths, only the atomic one emits a SEL `denied` record — it is the sole
  refusal that occurs after the route has committed to the teardown; the
  fast-path 409s are pre-checks and stay unlogged, as they are on the sibling.

Authorization is two layers. The per-slot checkpoint
(`slot_ownership_middleware`, [App Kit platform §13](app-kit-platform.md)) admits
an app only as the slot's owner on its own session and transcript, before the
handler runs. `_app_cancel_denied` then tests the resolved target key the caller
will actually act on. Ownership alone is not enough, and that is load-bearing:
`get_or_create_slot` resolves `linked_session_key` from the session map for a name
shaped like a channel stem, so an app that names a live channel thread ends up
OWNING a slot bound to a conversation it has no claim on, and slot ownership by
itself would let it wipe that channel conversation's resume pointer. The helper
runs BEFORE the 409s so a refusal cannot confirm the slot exists. Reaching the route needs
`/api/chat/slots` in the app's manifest `permissions.api`, and the capability it
grants is strictly smaller than the delete it already implies.

The transcript is deliberately left in place, so the tab still shows earlier
messages the model no longer remembers. That is the honest rendering — the record
is the user's, the context was the conversation's — and it is why this is an
explicit request rather than something the gateway does on its own.

### Parent end ends the children

`release_subagent_runtime` IS this module's parent-end boundary, so the runs a
parent owns are ended at every site that calls it. Both halves are driven here:
`_snapshot_parent_children` in the same lock hold as the pop, because every await
after that is a window a successor can register under the retired key in, and
`_cancel_parent_children` after the provider teardown, bounded and best-effort,
with the release as the backstop for whatever it does not reach. `subagent.md`
describes the two verbs and why the teardown one suppresses parent delivery.

Two properties of that call, each of which fails silently if broken:

- **It is outside any `if session` guard.** A live provider is not what makes a call a
  parent end. A reset pops the session and keeps the conversation, so the tab close that
  follows arrives with `session is None` while the children are still running — and that
  is the call that ends them. `remove` guarded both the cancel and the release on a live
  provider, which skipped exactly the sequence the reset/remove split makes ordinary.
- **The timeout bounds the parent's WAIT, not the reap.** `_cancel_parent_children` runs
  the verb as a task registered in `_background_tasks` and waits on
  `asyncio.shield(task)`, so `_CHILD_CANCEL_TIMEOUT_SECS` expiring leaves the reap
  running to completion. A bare `wait_for` cancels what it waits on, and this coroutine
  kills child processes: a long child reset would have its `_force_reap` cancelled after
  the marks were written and before the kills landed, leaving a write-capable child
  executing against a conversation that has ended.

Sites: `reset` (conditionally, see below), `remove`, `destroy`,
`discard_conversation`, `remove_if_unclaimed`, `retire_kiro_identity_sessions`,
and `end_children_for`, which ends the children when `workflows/agent_pool`
reuses a live worker for a new conversation without popping the session or
touching processes.

The selection is NOT complete, and deliberately so. The mark and the snapshot are both
taken inside this lock hold, which is the only synchronous point available, so anything
already in flight sees neither: a spawn admitted late may still START, and a report already
past the delivery gate may still DELIVER into a conversation that has ended. Both are
bounded by the run's own timeout. Neither closes with another recheck at one end, because
any wider selection or later re-test needs an await, and an await cannot tell work
belonging to the retired conversation from work a successor under the same key has just
started — which needs a conversation-incarnation counter the session layer does not have.
Full argument in [subagent.md](subagent.md) § RESIDUAL; that counter is declined.

The distinction is "does the CONVERSATION end", not "does the process die". `remove` is a
revivable ending — the entry survives for a future `session/load` — and it still takes the
children, because the conversation is over as far as the parent is concerned.

`reset` is on the other side by DEFAULT. It keeps the session-map entry and its resume sid,
so the next turn restores the same native conversation through `session/load`, which is why
it is the verb every evict-and-retry path reaches for: a wedged prompt (`AcpPromptBusy`), a
failed auto-compaction, a provider or model switch (`_reset_slot_session`, which serves the
agent / model / reasoning-effort / workspace switches and the reload endpoint), an idle
expiry, the channel watchdog, a task step's re-prompt. `_reset_slot_session` and the
queued project / inherited-selection reset `_consume_pending_reset` pass
`forget_unused_start=True`, and `remove_if_unclaimed` makes the same decision itself: a popped session that still holds its fresh first-turn
observation (`FirstTurnState.FRESH`, an eager prewarm no turn ever prompted) holds no
conversation, so the reset drops its resume sid in the pop's lock hold. Kept, that pointer
made the re-armed eager start refuse the key as resumable and the first turn try a
`session/load` that replays no turn and is refused before a fresh start; a session a turn
claimed, or one resumed with a conversation, keeps its sid. A reload whose reset dropped the
pointer respawns with a fresh eager start, not a resume prefetch, which would find no pointer
and start nothing (`reload_slot_session` reads `fresh_start_unclaimed` before the reset). A child of a recycled session has a
conversation to deliver into and is bounded by its own run timeout, so stopping it would
discard live work for a conversation that is coming right back. The RSS recycle sits here
too and needs no argument: `_rss_threshold_check` declines outright for a session with
attached sub-agent work.

`remove(key, forget_unused_start=True)` makes the same decision at its own pop. The eager
start's two stale arms (its slot vanished, or a binding such as the model changed
mid-handshake, which a `kirocrew chat --headless --model` run's pick does) pass it: pi
accepts a `session/load` of the start's empty native session as resumed, so with the pointer
kept the turn parked on that start went out without `[AGENT SYSTEM PROMPT]`.
`_retire_app_agent_session` passes it too (an app-owned turn's refusal, its launch-copy check,
a grant turn's pre-claim check), so the next cold start does not resume an unused start it retired.
So do the other revivable teardowns that can pop such a start: a session environment switch
stopping a local prewarm, a chat close or bulk archive (a closed chat can be resumed), and a
channel thread command or end-session action, which can find a successor `_respawn_as`,
`_restart_held` or `rearm_first_turn` re-armed fresh.

But some endings reach ONLY `reset`, so `ends_conversation=True` exists to say so, and
those callers are:

| caller | why it ends the conversation |
|---|---|
| `cron_service/service/run_kill.py` — `_reset_and_kill_once`, reached from `cancel` / `_force_reap` | the job is cancelled or reaped, so its conversation is over |
| `taskrunner_parts/run_scope.py` — `TaskRunner._cleanup_run_sessions` | cancel cleanup ends every step conversation of the run |
| `workflows/agent_pool.py` — `reset` | the pool STARTS A NEW conversation on a pooled key |
| `llm_helpers_parts/background_turns.py` — `_start_fresh_conversation`, reached from `background_turn(fresh_conversation=True)` | the turn's conversation is over; the reset is the fallback when `new_conversation` is unavailable |
| `session_compaction.py` — critical reset after a failed compaction (`clear_conversation=True`) | the overflowed conversation is cleared, so it is over |

`swap_conversation` is not a parent end: it keeps the conversation's key and its runs, so it calls neither `_cancel_parent_children` nor `release_subagent_runtime`.

`dashboard/handlers/hooks.py` — `_run_hook_agent` is deliberately absent too. A hook turn must
yield as soon as it spawns (`parent_work_supported`), so a sub-agent it starts outlives the
turn and its report is injected into the hook conversation; the flag would stop that work. So
the reset stays a recycle, and the turn forgets the resume sid only when no sub-agent of it
still owes a report, read with the probes of `_parent_owes_child_work` and its `_now` half,
less the teardown fence this path never opens (`has_unfinished_report_for`,
`has_in_memory_pending_work_for`, `has_live_or_queued_children`, `has_pending_work_for_async`,
and `has_pending_store_children` for a child only the task store holds); a read that fails
keeps the sid. While one does, the conversation is kept for the report, and the
next call that reuses the `sessionKey` continues it; that call's own teardown forgets it unless
sub-agent work is still owed then.

`api_channel_clear_context` is deliberately absent: it ends each member's conversation
through `discard_conversation`, which cancels that key's children and releases its
companion runtime itself, so it needs no flag on `reset` to avoid resurrecting them.

The default is the recycle because that is what the overwhelming majority of `reset`'s
callers are, and the two mistakes do not cost the same — but a MISSED flag costs more than an
orphan, which is the number a future caller has to weigh. It arms no delivery gate either, so
the child's report still reaches `_on_done`, which resolves the parent through
`get_or_create` and creates a session when none is live: the conversation the caller ended
re-opens, seeded with that report. The miss is the headline defect in full, not a bounded
process. A wrong `True` destroys live work for a conversation that resumes next turn, which is
why the default stays the recycle — but a new ending path that forgets the flag RESURRECTS,
and nothing structural catches it, because a keyword is invisible to the AST ratchet. The
conversation-incarnation counter is declined, so the flag is the whole guard and
the path pin below is the only thing watching it.

Two exemptions from the release-site rule, each on a fact about itself:

- `close_all` — gateway shutdown runs `SubagentManager.cancel_all`, which also drains
  follow-up watchers and announces undelivered messages.
- `_retire_kiro_subagent_runtimes` — it reaps only IDLE companion runtimes: one that
  answers `has_active_or_initializing_sessions()` is skipped, or parked to drain and ended
  only once idle, so it has no running child to end and the parent conversation continues.

A ratchet in `test_session_parent_end_teardown.py` reads that off the source on the AST: a method that releases
a companion runtime without calling both halves fails it, the two exemptions are named
there, and an exempt method that stops releasing a runtime is reported so its exemption
never goes unchecked. The `ends_conversation=True` call sites are pinned separately, by
path, because a structural ratchet cannot see a keyword and losing one is silent.

### Load Recovery (stale native session lock — F2)

On restart / Make-Live cutover the previous gateway's kiro-cli is killed. If it
died uncleanly (SIGKILL, crash, OOM, or a drain timeout), its per-session lock
can stay held briefly, so the new gateway's `session/load` is rejected with an
**"active in another process"** error. The dashboard's hard-stop path has a
second shape of the same race: `stop_turn` resets the session and eagerly
respawns it, and kiro-cli's `session/load` in the new holder creates its lock
and re-reads it to confirm ownership — if the killed holder's exit handler
unlinks the same path in that window the load fails with **"failed to re-read
lock file ...: No such file or directory"**. Both are transient
(`_RESUME_TRANSIENT_LOCK_MARKERS`: `"active in another process"`, `"re-read lock
file"` — deliberately not a bare `"lock file"`, so a permanent failure such as
`Permission denied` on the lock path still fails fast to Phase 2)
and recovery happens at the resume
chokepoint (`AcpProvider._load_session_with_retry`, `providers/acp_runtime_start.py`) and
self-heals regardless of *why* the resume failed — it never depends on the dead
holder cooperating (unlike cooperative drain), so it covers every kill mode:

1. **Phase 1 — bounded retry (lossless).** Re-issue `session/load` up to
   `_RESUME_MAX_ATTEMPTS` (4) times with exponential backoff
   (`_RESUME_BACKOFF_BASE_S` → 1s, 2s, 4s). If the lock clears, the
   session resumes with full native history. A genuine (non-lock) load error is
   **not** retried, and a dead runtime aborts the loop immediately (the caller's
   respawn path takes over). With the runtime fabric on, a chat on a shared engine that
   ends during the load is loaded again on the next engine, on up to
   `chat_share_fabric.LOAD_ENGINES` (3) engines in all: engines can stop answering
   together, and a fresh session would run again a command the chat had already started.
   kiro-cli deletes `<sid>.lock` (under
   `kiro_sessions_dir()`) only on a clean exit, so a SIGKILLed holder's lock never
   clears by waiting: on the first `"active in another process"` refusal,
   `_unlink_dead_session_lock` reads the lock's `pid` and, only when that PID is
   dead (`platform_compat.pid_exists`), removes the lock and re-issues the load at
   once, a single time per resume. A live holder, or a lock it cannot read or
   parse, is left alone and the backoff proceeds. Pinned by
   `test/test_acp_stale_session_lock.py`.
2. **Phase 2 — fresh session + history replay (backstop).** If the lock never
   clears, `_start_kiro_runtime_impl` falls through to a fresh `session/new` and
   sets `AcpProvider._history_replay_needed`. `get_or_create` reads that flag and
   sets `_Session.provider_switch_replay = True`, so `build_session_replay`
   injects KiroCrew's `conversation_log` into the new native session on the first
   prompt (the same replay path used for cross-provider switches). The slot
   resumes seamlessly instead of returning empty completions.

Observability: a successful Phase-1 recovery logs at INFO; exhausting all
attempts logs a single grep-able WARNING before migrating to Phase 2.

### Lost backend session ("Session not found")

A live backend can answer every prompt with `Session not found` for the backend session id a conversation is bound to. Newer claude-agent-acp releases (verified on 0.107.0) send the ACP SDK's structured form instead, `code -32002` `Resource not found` with `data.sessionId`, which `_raise_acp_error` and the dedicated client's request path tag `session_unknown` from the frame, not the prose. The process is up, so the dead-provider eviction never runs. A second answer takes the same road: a frame whose `data` names `errorKind: cloud_credential_error` (`_raise_acp_error` reads it structurally and tags the `AcpError` `credential_reload`) reports a process whose cached credentials cannot be re-loaded — every retry on that same process draws the failure again, while a chat started fresh in the same window works, so the remedy is a fresh process, not a retry. A prompt Kiro refused with a token Crew has since renewed carries the same tag plus `signed_in_refused` (kas-auth.md): the engine did not ask for the new token itself, and `credential_retry_notice` words the retry for it. `llm_helpers.acp_error_is_session_not_found` names all of them, scoped to `AcpError`.

The remedy is the same on every surface: `SessionManager.reset(key)` drops the live binding and keeps the session-map entry, so the next claim spawns a fresh runtime that `session/load`s the SAME id; Load Recovery above falls back to a new session plus history replay only when that load fails. The turn is re-run once. A second loss ends on a clear error. Both answers above ride this one path under the same budget: one reload per turn, and the tool-activity invariant below applies to a credential-stale process exactly as it does to a dropped session.

The reset needs the surface's own session manager and the re-run needs its own output path, so each surface routes the answer into the one replace-and-run-again seam it already owns (the seams below serve `credential_reload` identically; only the wording differs — the dashboard and channel seams read `acp_error_needs_fresh_credentials` to post `CREDENTIAL_RELOAD_RETRY_NOTICE` and, when the fresh process fails too, a give-up line carrying the provider's own remedy):

| Surface | Seam |
|---|---|
| Dashboard chat | `chat_runner` AcpError arm, queued replay with Stop guards |
| Slack thread | `handler._replay_abandoned`, the nested replay |
| Channel agent | `_stream_task` verdict into `_recover_busy_agent` |
| Cron, one agent | `_cron_run_single` ACP-death reset-and-retry arm (`slack/gateway_runtime/cron_turn.py`) |
| Cron, sequence step | one-shot re-run of the step |
| Subagent completion into a parent | `_inject_with_retry`, reset and re-claim |
| Subagent run | `_schedule_cancel_recovery(reason="session_not_found")` |

On the dashboard chat, a turn whose message is a sub-agent completion the model never read (`_replay_owes_delivery`) is re-run as the completion it is, with no lost-session replay record: a newer queued message does not cancel it and runs after it (model-fallback.md, owed completions). A Stop pressed on that turn still vetoes the re-run, since the arm cannot tell a hard kill that already settled from a soft Stop. A second loss on the re-run ends on the give-up row: the re-run is the turn's one retry. Every other turn keeps the replay record.

Invariant: the turn is never re-sent once a tool ran in it, since that could repeat a side effect. `stream_and_collect` tags the `AcpError` it raises with `turn_tool_activity` (`acp_error_after_tool_activity` reads it); the cron post-token CONTINUE marks any loss after its first prompt the same way. The Slack path gates on streamed output or a tool card, the channel path on tool events, and the subagent run on `tool_count`. A gated turn still resets, so the next message reconnects.

Not armed: Telegram/Discord transport dispatch, workflows, the task-queue ACP adapter and the CLI chat surface a lost session as a plain error.

With the runtime fabric on, a chat can also give up its session on purpose: it leaves a shared engine for one of its own or for one with room ([runtime-ownership](runtime-ownership.md), "A chat on a shared engine whose agent turns to such servers"). The error takes this same path, and carries `session_lost_reason` `engine_native_leave`, on which the dashboard arm leaves `_session_not_found_retry_used` as it is: nothing was lost, the leave cannot repeat (the next engine is not shared, or was just picked by the count the chat left for), and a real loss right after it still has its one retry.

### Cross-Provider Continuity

Each ACP harness keeps its own native session ids, which are NOT interchangeable,
and the session map records which one a sid belongs to by a per-backend label
(`acp` for kiro-cli, `claude_code`, `kas`, `codex`, `opencode`, …; the
`PROVIDER_LABEL_*` constants in `acp/types.py`), selected by `agent.acp_backend`.
Claude is one selectable ACP harness, not a separate provider. When a user
switches harness mid-session, conversation continuity is maintained via
**history replay**, never via session_id translation.

**Detection:** `detect_provider_switch(session_map, key, new_provider)` in
`session.py` compares the stored provider against the new one. Returns True
when a switch is detected (stored SID exists AND providers differ).

**Behavior on switch:**
1. `resume_sid` is discarded (not passed to the new provider process)
2. `SessionMap.clear_sid(key)` removes the stale SID from persistent state
3. `_Session.provider_switch_replay = True` flags the session for replay
4. The new provider's session_id (once obtained) is saved with the correct
   provider label
5. On the first prompt after the switch, `chat_runner` detects the flag and
   injects history from `build_session_replay()` (Kiro Crew's conversation_log)
6. The flag remains armed through prompt acceptance and is settled only when the
   replay-bearing turn lands. ACP providers promote a deliberately deferred fresh
   SID before consuming the lease; non-ACP providers already published their SID
   during allocation and consume the lease directly. Cancelled, failed, empty, or
   synthetic terminals leave it armed for the next prompt. One of those that kept
   its prompt on the live session (`_kiro_cli_kept_the_prompt`, the first-turn
   history rule below) also notes the replay delivered to the provider's
   current `context_incarnation` (`note_provider_switch_replay_delivered`):
   later prompts on that native conversation do not rebuild it, and the next
   landed non-slash `end_turn` commits the SID. A respawned process reloading
   the same session id is a new incarnation: a turn admitted before the respawn
   commits and notes nothing, and the next turn sends the replay again. Arming a
   settled lease starts it undelivered. Committing on that later turn rests on
   the premise the first-turn history settle already uses: a prompt kept by the
   live session is in its transcript once a later answer lands.

**The same rotation, for a withdrawn engine memory grant.** KAS honours a
session's stored memory record over anything a `session/load` names, so turning
`agent.orchestrator_memory` off (or switching the chat to Temporary, or adding a
second person to the Crew) cannot disable a session created while the setting
granted recall. `SessionMap` records the mode of the actual mapped SID beside
`provider` (`KAS_MEMORY_FIELD`, read through `get_kas_memory`). Clearing the SID
clears its mode; `clear_sid` still answers True only when it dropped a SID or a
pending native fork, not a leftover mode alone. `seed_conversation` omits the
mode to preserve it on a mapped SID; if a compaction restart cannot start a
successor, restoring the cleared SID records the kept provider's actual mode.
When `acp.kas_memory.memory_plan` returns a plan with `MemoryPlan.rotate` set,
`get_or_create` drops `resume_sid`, calls `clear_sid` and arms
`provider_switch_replay` — the five steps above, for the same reason: the
conversation has to move to a session the current answer applies to. A
successful load retains and re-saves the mapped SID's actual mode; a fallback
`session/new` uses the current requested mode. With the setting off, every
local KAS request states `disabled`, so a resume re-saves `disabled`. Turning
the setting ON rotates nothing, so an existing chat keeps the engine session it
has. Contract:
[memory-skills-hooks](memory-skills-hooks.md#the-engines-own-memory-store-agentorchestrator_memory).

**Fresh first-turn history debt.** A fresh dashboard session has a second, separate
lease, `_Session.first_turn_history_owed`, so the replay lease's SID-preservation
role in `close_all` is untouched. The one-shot `first_turn` observation is spent
at claim, so a first turn that assembled history and then failed with a pre-output
backend 5xx would be re-queued onto the same live session reading `is_new=False`
and send the message bare, with no session-resumed marker. `chat_runner` arms the
lease at claim from the FRESH observation (`mark_first_turn_history_owed`, only
when `is_new` and not natively resumed) and ORs it, read without clearing
(`first_turn_history_owed_pending`), into `_context_is_new`, so the re-queued turn
rebuilds history. `consume_first_turn_history_owed` settles it only when a turn
assembled history and the provider kept it: a normal non-synthetic `end_turn`,
output that streamed without a cancel or empty-response verdict, a completed
mid-turn compaction, or the post-token recovery
(`acp_recovery._recover_posttoken_transient`). A reset that suppressed replay and
`/clear` also settle it. A cancelled, empty-response or pre-output exit leaves it
armed, and a slash command that assembled nothing never settles it.

The debt is in memory, so it is also mirrored onto the session map as the
mapped sid's `unlanded_sid` marker (`SessionMap.mark_sid_unlanded`, written only
over the sid the entry already holds, and only for an entry whose resume `get`
gates on the marker, `resume_decided_by_load`). Whenever such a marker is
pending (`SessionManager.unlanded_marker_pending`, which also covers a warm
retry after a failed write), the dashboard turn awaits `SessionManager.aflush()`
before it goes out, so the marker is on disk, written off the event loop, and a
failed write fails the turn instead of sending it. A kiro-cli session never
carries the marker, so its turns await no flush. The marker is cleared by
`consume_first_turn_history_owed` through `clear_sid_unlanded`. On KAS it is
also cleared as soon as the engine first answers the turn that carried the
history (its first text or tool call, `_report_consumed` in
`chat_turn/turn_ledgers.py` calling `note_first_turn_history_held`): KAS keeps
a prompt it has answered whatever ends the turn, because a cancel reverts
nothing and `discard_unanswered_prompt` refuses once the engine answered. So a
restart that cuts a chat's first turn loads the session that holds the prompt
and its tool calls, instead of starting a new one. Only the on-disk marker goes
then, and it is flushed before that first answer is shown, as the marker was
flushed before the prompt was sent. A failed write there is logged and leaves
the marker on disk, so a restart replays the history as before and the answered
turn goes on. The in-memory debt keeps the settle rules above. `close_all`
rewrites the same sid at shutdown and leaves the marker alone. After a restart,
`SessionMap.get` refuses a sid named by the marker on every backend other than
kiro-cli. It refuses without repairing the entry, because `get` also runs while
that session is still live (an export resolving the sid mid-turn), and dropping
the marker there would let `close_all`'s write-back make the sid resumable. The
next turn cold-starts and replays the conversation instead of loading a native
session that never received it; its new sid replaces the old one, and `set` drops
a marker that names a different sid. This covers every discard-based recovery (the
poisoned-conversation canary, image-history replay), because each one ends in a
fresh first turn that arms the debt. On kiro-cli its own `.jsonl` check answers
instead.

A refused speculative resume is remembered apart from that marker. A KAS
`session/load` that replays no earlier turn raises `AcpResumeNotRestored`, and the
provider records the refused id (`AcpProvider._resume_refused_sid`). When a resume
prefetch (`speculative_resume=True`) then comes back not resumed, `get_or_create`
keeps that id per key in memory (`SessionRegistryState.refused_resume_sids`)
before it raises `SpeculativeResumeRefused`, and a later prefetch of the same id
is refused before any process starts. The session map is left alone: the marker
would make `get` refuse the id for every caller, and the next turn would then
start without the chat's recorded scratch tree and stored folder, which only a
resume rejoins. So the next turn still resumes the id, has its load refused once,
and starts fresh with the conversation replayed in the same tree. Registering a
session for the key drops the entry, and a restart forgets it, which costs one
more refused prefetch
(`test_eager_spawn_resume_prefetch.py::TestRefusedKasResumeIsNotRetried`). A lock
that never cleared and every other failed load record nothing, so the next
prefetch loads the id again
(`test_acp_provider.py::TestLoadSessionWithRetry::test_persistent_lock_exhausts_and_falls_back`,
`TestStartKiroRuntimeResume::test_failed_load_falls_back_to_create_session`).

**The session-head record.** Every claim runs `SessionManager.note_session_head`
(`session_parts/claims.get_or_create`), so every surface that starts or resumes a
session takes one path. A fresh session whose agent prompt carries a session head
(the blocks KAS keeps in its first message, `session_head.py`) writes the mapped
sid's `head_sid` field (`SessionMap.mark_sid_head`, written only over the sid the
entry holds; `set` drops a field that names a different sid). A resumed one is told
whether it started with a head (`LLMProvider.session_head_started`). `build_message`
reads that on a slim resume: when the chat started with a head and the resumed
session holds none, it re-sends `[AGENT SYSTEM PROMPT]` in the resume message,
because the engine rebuilt its first message without the head. Only the default
agent has a head, so a chat switched to another agent never re-sends it. The write
is not flushed ahead of the turn: a crash in the debounce window loses it, and that
chat's later resume then sends no block.

**Replayed content carries no image reference.** `_replay_rows` and
`_recall_rows` — the two row builders behind every history vehicle
(`build_session_replay` and the thread-history fallback in
`build_session_context`) — hand
each row out through
`kiro_crew.image_refs.strip_image_refs`, which replaces every local image
reference with `[image not carried into this context]`. Markdown references go
through the attachment store's own `iter_local_refs`, which also reports a
reference written inside another's title, and `span_rewrite.rewrite_spans`
joins the overlapping spans, so the outer markup becomes one marker; bare paths
go through the
inliner's own `_PATH_RE`, narrowed to paths outside code spans that stand alone
rather than sit inside a URL query, because the inliner rewrites text only after
reading a file and an unconditional substitution would corrupt a URL or a code
snippet instead of scrubbing it. The grammar also admits a space or tab, since
an attachment name can carry one, and that is the shape the text cannot settle:
such a span has that token replaced when its last token is a path on its own,
and is replaced whole only when it is a channel's own attachment line — alone on
its line (list and quote markers allowed) AND ending in the `mkstemp` file name
every channel's shared ingest writer mints, which is what vouches for the space
before it (a temp directory under a profile like `John Smith`) — or a markdown
link's angle-form destination, which can hold nothing but a path. Being alone
on a line is not enough: `/var/log/app has the broken logo.png.` is a whole line
a person types. No delimiter pair vouches for one either, quotes included.
Otherwise the span keeps its text, so prose such as
`check /var/log/app and tell me why logo.png is broken` survives intact. Every
rule is lexical: the scrubber makes no filesystem call, because it runs inline
on the event loop while the inliner's own probes are offloaded through
`asyncio.to_thread`, and resolving a data home to settle a span would put a
network stat in front of every history row. The residue is every other spaced
path, a `Screen Shot 2024.png` a person typed alone on its line included: it
stays as text, which the inliner can still pick up on a replayed turn while the
file is there — the deliberate cost of not deleting the sentence around it.

A background one-liner (`llm_helpers.run_bg_oneliner`: titles, summaries,
suggestions, status cards, folder picks) never inlines at all. Its prompt is
text ABOUT a session, so a path in it is quoted history, and the turn goes out
with `allow_image=False` on whichever handle `get_bg_session()` returned; every
layer down to `build_prompt_blocks` forwards it (see
[acp-client](acp-client.md#image-support)). So no shape a caller composes (a
flattened row, a `  - User: ` prefix, a JSON string) can become an image block
for a text-only background model. The scrub it also runs only tidies the text.
The history consolidator's turns (the consolidation itself, the skill dedupe
judge and the skill merge) quote transcript rows the same way and go out the
same way, through `stream_and_collect(..., allow_image=False)`.
`chat_title._title_text` does not call the scrubber at all: it strips markdown
images and attachment markers its own way and keeps an escaped or code-quoted
`![x](…)` readable; the scrubber keeps both as written too, because it reads
escaped and code-quoted markup as literal text, as the prompt builder does. A
channel's bare path is neither, so it stays in the title prompt as text. A row's picture belonged
to an earlier turn and a text vehicle cannot carry bytes, so the reference is
the only thing that would arrive, and both readings of it are wrong: while the
file is still readable `build_prompt_blocks` re-inlines it (a picture an earlier
compaction already dropped returns at full byte cost on every later cold start),
and once the file is gone the path is left in the prose next to the assistant's
own earlier description of what it showed. Stripping at the row builders rather
than at each consumer is what makes the guarantee hold for all three. The
CURRENT turn is unaffected — it is excluded from the replay by identity, so a
freshly attached image still becomes a real image block.

**Same-provider resume:** unaffected. Normal `session/load` path with full
native fidelity.

**Audit:** A `provider_switch_detected` SEL event is emitted with both the
stored and new provider names for observability.

**Atomic write:** tmp file + `os.replace()` prevents corruption on crash.

**Deferred flush (event loop only):** a mutation made on the event loop marks
the map dirty and schedules a debounced flush task; the task serializes the map
under `_MAP_LOCK` into an immutable JSON payload, then performs the tmp+rename
in a worker thread — the loop never pays the file write inline, and `_data`
never crosses the thread boundary. Coalescing never drops a trailing mutation
(the task loops until it observes a clean map), and a per-snapshot ticket keeps
a slow in-flight write from landing an older map over a newer forced one.
`SessionMap.flush()` (sync contexts) and `SessionMap.aflush()` (awaited) are the
deterministic durability points. A flush in a worker thread also syncs its temp file to
the disk before the rename, outside the lock an inline write takes, so a power cut leaves
an older map and never an empty one; an inline write and a write on the loop skip the
sync, because a slow disk would stall the loop. The next `aflush()`, or `flush()` off the
loop, writes such a map again, synced. `SessionMap.aclose()` is the shutdown boundary
used by `SessionManager.close_all()`: it cancels and awaits the registered
debounce task, preserves an unstarted or claimed-but-unwritten snapshot, lands
it through `aflush()`, and returns only after the task registration is retired.
Off the loop (CLI, tests, worker threads) every mutation still writes inline. Losing a pending
flush on a crash leaves a well-formed older map, never a truncated file.

**Auto-prune:** `SessionMap.get()` auto-removes entries whose `.json` file
no longer exists, or whose `.jsonl` holds no turn (the entry drops from memory
immediately; the file write rides the deferred flush). `SessionMap.prune()`
bulk-removes all stale entries at startup. Only a file known to be absent is stale
(`history_files.path_present`): when the check itself fails, for example in a
folder that cannot be entered, both keep the entry with its `sid`, and `get()`
returns that `sid`, because `None` would start a session whose id replaces it. The
resumability rule itself —
kiro-cli's `.json` present and `.jsonl` at least `_RESUMABLE_JSONL_MIN_BYTES`,
any other backend left to `session/load` — has ONE definition:
`_RESUMABLE_JSONL_MIN_BYTES` read through `_jsonl_holds_a_turn`, which `get()`
prunes on directly and `session_files_resumable(sid, provider)` wraps together with
the `.json` and provider checks for a reader outside the module (the sub-agent
orphan notice's resume hint), so the two cannot drift. Both stale paths (`get()`
and `prune()`) ask `_keeps_entry`: an entry carrying a durable setting,
a generation floor, a channel binding (`_survives_prune`), or a `temporary` /
`incognito` privacy flag loses only its dead `sid` and keeps the rest -- with no
transcript read, because both run under the map lock on the event loop. A
privacy-flagged row is removed by NO path, whatever its transcript header says:
the flag is the record the channel's inbound gate hydrates from
(`privacy_mode.hydrate` restores the trackers from the map alone, never from the
header), so a row removed for any reason leaves that gate reading the thread as
persistent after the next restart -- its turns persisted, agent memory writes
admitted. The header is still ensured: `start_pool` runs
`SessionMap.stamp_privacy_headers()` right after `prune()` -- awaited in place on
the blocking path, inside the task the non-blocking path already schedules on
the other (the live-config appliers and the dashboard's background-session
restart return without waiting on the sweep, whose cost scales with the
retained rows) -- which lists every
flagged row under the lock with no filesystem call (`privacy_flagged_entries`
-- channel-bound or not, live `sid`, cleared `sid` or none, because the header
is the record for the thread, not for the provider session) and, on a worker
thread with no lock held, probes each row's transcript header and copies the
mode into it where it is missing or weaker (`_header_records_privacy_mode`,
tighten-only, `require_existing`: never creating a transcript). It returns a
count and removes nothing. A flag TIGHTENED while the probe ran off the loop
leaves the header stamped with the mode the worker saw -- never looser than
before -- and the next pass reads the current flags and re-stamps the tightened
mode. The retained rows are bounded at `PRIVACY_ROW_CAP` (the trackers' own
`PRIVACY_LRU_MAX`, 10,000) and the bound is held by refusing, never by evicting:
a NEW privacy flag past it is refused fail-closed by `SessionMap.set_flag`
(`PrivacyRowRefused`; the modifier then tells the user the message was not
processed and does not run it), a key over `PRIVACY_ROW_KEY_MAX` (200) is
refused at the same gate, tightening a row already retained is never refused,
and no retained row is ever evicted -- it is the record the channel gate
hydrates from. Retiring rows once the header carries the mode needs the channel
gate to read the header, a separate change. Immortality of durable
settings stays opt-in (`_DURABLE_FLAGS`).

**Mapped-session enumeration:** `SessionMap.mapped_sids_by_key()` returns session
key → kiro-cli session ID for every entry that has one. Disk accounting
([session-storage](session-storage.md)) needs both halves of that relation: the IDs
to exclude from reclaiming (a mapped session is resumable), and the key each ID
belongs to so a session's transcript can be paired with its replay log. Returning
the mapping rather than only the ID set is what lets a caller reclaim a session
whole instead of leaving one half behind.
`SessionMap.mapped_sid_cwds(provider)` returns the `(sid, cwd)` pairs of the
entries mapped under that provider label with both recorded; the Storage report
sizes Claude Code's own files for the Claude ones
([session-storage](session-storage.md#what-claude-code-keeps)).

**Dashboard history key round-trip:** Session keys use `:` (e.g.
`dashboard:chat-1-xxx`) but JSONL filenames use `_safe_key()` which replaces
`:` with `_`. When a session is resumed from history, the slot name comes from
the filename stem (`dashboard_chat-1-xxx`), producing session key
`dashboard:dashboard_chat-1-xxx`. `SessionMap.get()` handles this by falling
back to the canonical form (`dashboard:chat-1-xxx`) when the direct lookup
fails.

**A minted key's first predecessor read:** `get_or_create_slot(crew_log_fresh=True)` marks a
slot whose key it minted (no name given) with `_crew_log_fresh`. The new-chat create, the first
send that creates its slot and `session_create` pass it; every other caller does not. The turn's
first claim then answers the crew log's slot predecessor without listing the store
(`crew_log_attribution._slot_predecessor_store`; why and its one accepted limit:
`crew-log-emitter.md`, "Identity").

**Where a new chat runs:** a slot minted with a workspace keeps it, and
`get_or_create_slot()` names `default` when its caller says nothing. A route that
serves a signed-in person and makes up the chat's name passes `workspace=None`
instead: `/v1/chat/completions` with no `id`, and the owner's `/v1/responses`, Bot wake
and schedule run.
The first turn of such a chat then takes the workspace and the directory of the Bot
it runs, once, in `chat_turn/bot_workspace.py`. A workspace set before that turn
wins, `default` included. Every other caller's chat stays in the workspace its caller
named, and so does one whose name the caller gave (`/api/chat`, a completion with an
`id`): that name can be a closed chat's, which has a workspace already. The mark is
never saved, so a restored chat keeps the workspace it ran in.

**Slot-key filename normalization:** `get_or_create_slot()` folds every
caller-provided slot name to the `_safe_key()` filename charset
(`[A-Za-z0-9_\-.]`, via `_normalize_slot_key()` — `dashboard:`/`dashboard_`
transport-prefix strip mirroring `_history_key_for()`, then ASCII fold, then
filename fold), so a slot key always equals its persisted filename stem. A folded
key longer than `_SLOT_KEY_MAX_CHARS` (255 minus `.jsonl`, the filename limit
past which `open()` fails `ENAMETOOLONG`, so no transcript can exist under it)
is shortened to its first 180 characters, `-` and the first 12 hex digits of its
sha256: stable, distinct per name and unchanged when folded again. A key at or
under the limit keeps its spelling, so an existing transcript is still found. Without this,
display-style slot names (e.g. `Artifact: My Doc` from the artifact iterate
flow) diverged from their sanitized filename: after a gateway restart,
`restore_open_slots()` rehydrated the raw key from `open_slots.json` while
`restore_recent_sessions()` derived a second slot from the filename stem,
producing duplicate sidebar sessions backed by one transcript.
`restore_open_slots()` and `_rehydrate_slot_from_history()` apply the same
fold on read so pre-fix snapshots carrying both key forms self-heal (the
second form hits the dedup guard); the open-tab read screens and folds each key
through `_sanitize_open_slot_key` (`dashboard/slot_persistence/restore_inputs.py`). When normalization changes the name, the
original pretty form is preserved as the slot's initial title
(redaction-scrubbed, non-pinned so auto-title can still override).

**A Task Runner result tab names its transcript in the open-tab registry.**
The restore finds a listed tab's transcript from its name
(`slot_transcript_key`), but a result tab `task-review-<token>` runs on
`taskrunner:<task>:chat:<token>` and its name does not hold the task. So
`_persist_open_slots` also writes `transcripts`, mapping each such tab to that
key. Restore reads the keys and mapping from one generation read, then reads the
tab's line, rows, pin and link from that transcript
(`read_open_slot_snapshot`, `_open_slot_transcript_key`). A transiently
unreadable generation stays unknown: neither restore nor a later carried-key
write may turn it into an empty mapping. Only the key `task_review_own_key`
accepts for that tab's own token is read back, so the file cannot point a tab at
another conversation. A listed tab with no live slot (carried unrestored, or the
seed before the restore) keeps the key on disk.

**Permanent history deletion keeps ownership exact.**
`DELETE /api/sessions/{key}` unlinks the selected transcript first. History
aliases may locate a slot candidate, but they do not prove ownership. Before the
unlink awaits, the route captures the slot object, its transcript key, its
SessionManager key, and the key's monotonic ownership generation. Legacy Slack
aliases can name either a canonical or pre-migration bare file, so the off-loop
delete worker resolves the selected history key and captured slot transcript to
the filename each one actually uses while holding that transcript's cross-process
lock set. Slack deletion, restore, and ordinary transcript writers all use
`ConversationLog.locked_stems` to take canonical `slack_<ts>` and legacy `<ts>`
locks in sorted order; writers resolve their physical target only after that set
is held, so none can publish through an alias the others did not serialize. A
path mismatch rejects the candidate.

Deferred cleanup compares object identity, task identity, current transcript and
SessionManager routing, and the current manager generation with the immutable
claim in the same yield-free span as the pop. Cron, workflow, and channel
adoption can relink an existing slot object; a rerouted object is preserved even
though its identity is unchanged. A new turn on the same route changes its task
or generation and is preserved too. A captured absence never claims a later
successor.

Every `get_or_create` reserves its logical key under the registry lock before
resume lookup or provider startup. Reservation publication/removal and every
session registration/removal — including provider-reload and shutdown mass
clears — advance the generation shared by canonical and legacy Slack aliases.
Successful claims remove their token synchronously before returning, in the
same yield-free span that owns the acquired lease. Failure and cancellation
drain token removal under the registry lock. `destroy_if` requires the captured
generation to remain current, requires no reservation and an idle session, then
evaluates current live-slot ownership under the same manager lock as the
provider pop. The session-map entry is deleted before the awaited end metric.
History deletion uses the explicit override-preserving mode; ordinary destroy
continues to clear the old conversation's threshold.

Chat pins, work ledgers, and per-session autocompact overrides are preserved.
They are independent stores that can be claimed by a transcript created or
restored in another process after any owner scan or in-process epoch check.
Making their deletion atomic would require every cross-process transcript writer
and restore path to share one mutation protocol with in-memory dashboard state.
The request path chooses the smaller fail-safe rule instead: stale sidecars are
reversible, while deleting a successor's state is not.

## Slack Thread Linking

Sessions can be linked to Slack threads via `SessionMap` fields
`slack_thread_ts` and `slack_channel_id`. This enables bidirectional sync
between dashboard chat and Slack. Slack is the legacy special case: other
channels link through the generic ChannelLink mirror map (see
[messaging.md](messaging.md)). The `slack_*` fields are retained for backward
compatibility.

**API:**
- `SessionManager.set_slack_link(key, thread_ts, channel_id)` — persists to session map
- `SessionManager.stage_slack_link(key, thread_ts, channel_id) -> nonce` — a link staged
  outside the entry and the reverse index, in `SessionMap._staged_slack_links`, so neither
  the inbound router nor `get_slack_link` sees it; only the file write does
  (`_persisted_entries`, the payload `_serialize` writes). `""`, staging nothing, when
  another entry holds or stages the thread, the index routes it elsewhere, or the key is
  linked or has a claim staged. An app's `ctx.slack.link_thread` makes its link this way
  (`DashboardState.alink_slack`, App Kit §57); the staged fields are a person's link's own,
  and which app made a link is kept outside the map (`apps.app_slack_posts.record_link`),
  since sandboxed code can rewrite this file
- `SessionManager.commit_slack_link(key, nonce) -> bool` — after `aflush` landed the claim,
  moves it into the entry and the index in one guarded step and announces it; `False` when
  the thread or the key was linked meanwhile. `drop_slack_link_claim(key, nonce)` forgets a
  claim whose write failed; neither has anything to roll back, and both owe the file a
  write without a claim they did not commit
- `SessionManager.get_slack_link(key) -> (thread_ts | None, channel_id | None)`
- `SessionManager.get_session_for_thread(thread_ts) -> key | None` — reverse lookup,
  keyed by the **bare** Slack `thread_ts`; returns the linked session key
  (canonical `slack:<ts>` for self-linked Slack threads, `dashboard:chat-N`
  for dashboard-linked threads)
- `SessionManager.set_channel(key, channel_id)` — backward-compat alias

**Slack handler:** calls `set_slack_link(session_key, reply_ts, channel)`
(where `reply_ts` is the bare Slack thread_ts and `session_key` is the
canonical `slack:<ts>` form) outside the `if is_new` guard so every message
refreshes the link.

## Slack Session-Key Alias Fold

Slack thread sessions have two historical key forms: the legacy bare
`thread_ts` (`"1783733803.877979"`) and the canonical namespaced form
(`"slack:1783733803.877979"`, `messaging/link.py`). The Slack handler derives
the canonical form at message entry (`canonical_key(thread_ts or msg_ts)`),
but legacy callers and persisted state may still present bare keys.

`SessionManager._fold_key(key)` resolves the two alias forms onto whichever
form is live in the in-memory registry (exact match → canonical alias →
legacy bare alias; unknown keys pass through unchanged, so non-Slack
namespaces are never rewritten). Every public key-taking method
(`get_or_create`, `has_session`, `get_provider`, `get_pid`, `release`,
`stop_turn`, `enqueue`/`dequeue`/queue helpers, `reset`, `remove`, `destroy`,
approval-policy accessors, `record_success`/`record_failure`,
`check_context_usage`, `cancel_current`, `is_provider_alive`) folds at entry.

Without the fold, the thread-index lookup (which returns canonical keys) and
a live session registered under the bare key disagree, so the second
in-thread message misses the live session, the disk resume is rejected by
kiro-cli ("Session is active in another process"), and a brand-new
context-free session silently splits the thread.

`ConversationLog._path()` applies the same back-compat: a canonical key whose
file doesn't exist yet falls back to the legacy bare-`thread_ts` filename
when that exists, so a thread active across the migration keeps one log file.

**Dashboard chat:** mirrors user messages to linked Slack threads via
`slack_client.post_message()`. Linking a dashboard session to Slack
(`dashboard/chat_slack.py`) opens a DM thread, links the session, and backfills
the last five turns as context (`chat_backfill.DEFAULT_RECENT_TURNS`).

**Dashboard state:** `ChatSlot.summary()` includes `slack_linked: bool` so
the frontend can show a link indicator. `_ChatSlot.task` publishes ownership through a
property that increments `_turn_generation` for every new non-null task. The counter is
process-local and monotonic for the slot lifetime; unlike `task`, normal turn teardown
does not clear it, so code spanning an await can detect a turn that started and finished
inside that interval.

**Slash commands** (`slack/events_slash.py`):
- `/kirocrew sessions [all|ended]` — lists the last `slack.sessions_limit` recent
  sessions as task cards, each with a Resume button (`mc_session_resume_{key}`)

**Block Kit builders** (`slack/blocks.py`): reusable Block Kit dict builders
for slash command UIs. Action IDs follow `mc_<command>_<action>[_<id>]`.

## DM Channel Session Keys & Mid-Turn Handling

DM channels have no thread concept, so every DM dispatcher (Discord, Feishu,
iMessage, Teams, Telegram, Webex, WeCom, Weixin, WhatsApp) goes through `messaging/link.py`, which
derives the session key with `build_dm_session_key(channel, agent, user, *,
gen, dm_scope, chat_type)`:

- **Shape** (channel-first): `{channel}:{agent}:{chatType}:{user}` plus an
  optional `:gen{N}` suffix. The part before the suffix is a durable **bucket**
  (history and channel links hang off it); the **generation** rotates to start a
  fresh transcript within the bucket. `chatType` is a free string segment each
  channel owns (§9 pins only the grammar, not the vocabulary): `direct` is the
  baseline 1:1 DM; `forum` keys a group forum Topic to `(chat_id, thread_id)`;
  `direct_topic` keys a **private-chat** forum Topic to `(chat_id, thread_id)`
  (Telegram — still a 1:1 DM, but per-topic isolated); Discord also uses
  `group` for a guild thread.
- **`dm_scope`** (`MessagingConfig.dm_scope`): `per-channel-peer` (default) —
  one bucket per `(channel, user)`; `unified` — all DMs collapse into a single
  `unified:{agent}` bucket for cross-surface continuity. `agent` is part of the
  bucket by design, so switching the configured agent starts a fresh session
  rather than replaying another agent's context.
- **Generation reset** rotates on `/new`, an idle window
  (`MessagingConfig.idle_reset_minutes`), or a daily boundary
  (`daily_reset_hour`), decided by `should_rotate_generation()`.
- **Explicit `/new` is durable on every DM channel.** Discord, Telegram, Teams,
  Webex, Feishu, iMessage, WhatsApp, Weixin and WeCom persist the new generation as
  a monotonic floor on the stable `SessionMap` bucket and await its flush before
  replying. A failed floor write leaves the in-memory bump intact but adds a
  restart-safety warning. A zero-turn generation creates no conversation-log row:
  it holds no work to recover, and repeated `/new` calls therefore update one floor
  integer instead of crowding the newest-first picker with empty placeholders. The
  first normal turn creates the real history row. Automatic idle/daily rotation still
  materializes only when its first real turn runs.
- **Restart-safe generation seeding.** The generation counter is in-memory (per
  `ConversationState`), so it resets on gateway restart. To stop `/new` from
  bumping a reset counter (0→1) straight onto a still-persisted generation and
  resurrecting that old conversation, the counter is seeded on first access to a
  bucket from the highest mapped generation or explicit-new floor via
  `SessionMap.max_generation(bucket)` (shared helper
  `messaging.link.seed_generation`, used by every DM dispatcher). A normal
  post-restart message then resumes the latest generation (continuity); `/new`
  always advances past every persisted generation, minting a genuinely fresh sid.

Legacy bare-thread Slack keys are unaffected — they keep the
`canonical_key`/`legacy_key` shim. The DM channels are recent, so the key shape
carries no prior persisted history to migrate.

Slack does not use this key shape even for its own DMs. `slack.dm_single_session`
gives a 1:1 DM one session by keying it `slack:<channel_id>`
(`slack.transport_dispatch.flat_dm_session_key`) rather than by minting a
four-segment bucket: a two-segment Slack key is what the existing thread keys
already are, so the fold shim, the thread index and every caller that
reverse-derives from a Slack key keep working unchanged. It carries no
generation suffix, so the idle/daily rotation above does not apply — a flat DM
relies on ordinary context compaction instead.

### Mid-turn messages (steer / queue)

`SessionManager.is_busy(key)` reports whether a turn holds the session
semaphore. When a DM arrives mid-turn, the dispatcher acts on
`MessagingConfig.queue_mode`:

- `steer` (default): fold the message into the running turn via the provider's
  steer channel.
- `queue`: enqueue it — checked atomically against the semaphore, so a turn
  that finishes in the window runs the message instead of stranding it — and
  drain it after the turn, iteratively and capped (not recursively).

A DM bound to a **resumed dashboard session** is the exception: `is_busy` there
usually means the DASHBOARD turn loop holds the semaphore, and the channel's queue
is drained only at the tail of a channel-driven turn with resume routing off, so a
message enqueued there would later run in the channel's native session. Discord
hands such a message to the dashboard slot's own machinery instead
(`dashboard/channel_handoff.py`): the slot's steer path (`steer_into_running_turn`,
recording the same audience fence a peer steer records) or the slot's queue
(`queue_for_next_turn`, drained by the dashboard turn loop), and confirms in the
DM. The refusal stays when the slot cannot take the message — no open slot, a
closing slot, a relay archive, a slot that is not itself running the turn (a
channel-driven turn on the resumed key), or attachments; an incognito or
temporary session is taken like any other, since those modes keep their
transcript and queue. See [messaging](messaging.md#a-busy-resumed-dashboard-session-takes-the-slots-own-machinery).

Slack reads the same mode (`slack/midturn.py`), with a `!queue` / `!steer` prefix
overriding it per message. A busy thread session steers through its provider;
a thread linked to a dashboard chat steers through `hand_to_resumed_slot`,
whose own queue arm takes a steer that does not land. A refusal is posted in
the thread, except `REFUSED_IDLE` (the chat's turn ended during the hand-off),
after which the route starts the message's own turn. A linked turn a shared
user opened (`turn_requester`) takes no steer; the message is queued. A steer
that lands in a thread session is written to the turn's transcript as its own
`user` row, under the key the turn registered once its question row was on disk
(`open_transcript`, from `handle_message_transport`); a turn with no such entry
(the native handler writes question and reply together at its end) takes no
steer. It is also counted for the turn's task (`count_landed_steer`), so the
reply notes where it landed and the driver's own steered notices get no note
(`slack/renderer_steer_note.py`, see [slack-gateway](slack-gateway.md)). A message with files, from a shared user or a trusted bot, or
replayed from the queue is always queued; so is one the turn's start
answers itself (a `!` command, a privacy modifier, a keyword command, a hook
reply), one sent while a `!stop` settles, one in a `review` channel, one behind
an already queued entry, one in a thread a dashboard chat owns, one whose
running turn a shared user's message opened or the router did not start (that
turn's tool prompts answer to its opener, `router_task_opener`), and, in a
single-session DM, one sent in a thread or at the root other than where the
running turn posts, so it is still answered where it was sent.

WeCom always steers regardless of `queue_mode`: its replies are bound to the
inbound request, so a queued-then-drained reply can't be delivered later (see
[messaging](messaging.md)).

### Responsive human sends in a Bot DM

`POST /api/chat?ws=1` accepts optional JSON `responsive: true`. Only the
middleware-authenticated dashboard owner on an existing local member DM earns
priority: the configured member, protected DM binding, member identity and store
must agree, and an app-owned, linked, closing or replaced slot is ineligible.
Other callers keep the ordinary send/steer/queue behavior; a body flag grants no
cancellation authority. Ordinary Sessions defaults do not change.

`dashboard/responsive_chat.py` first tries a steer into a running turn (below);
otherwise it accepts the message into the existing slot queue
before attempting cancellation. The entry keeps only normalized sendId, validated
attachments and quote, and the server's admission snapshot; arbitrary caller
metadata cannot mint queue plumbing or delivery stamps. Acceptance invokes the
existing human-input nudge notification and edition message observer exactly once,
without repeating them at drain. The receipt names the queue id; a transcript mid
exists only once the drain writes the row. Priority is a process-local
entry field, outside persisted row metadata and the durable queue codec. A
restart retains the ordinary queued message but restores no priority authority.
The usual queue containment revalidation still runs before dispatch.
Queue push/pop frames and slot-detail queue entries carry normalized `meta.sendId`
when present, together with attachments and quote. The browser replaces only the
optimistic row with that exact ID, including on rehydration, and turns it into a
user row only on a drain. Queue custody confirms acceptance, not execution: a
late, failed or contradictory HTTP receipt cannot restore another copy after
that custody is proven, and the accepted queue card stays cancellable. Legacy
entries without an ID keep their existing path; text never correlates an
ID-bearing optimistic send.

An idle parent drains the selected human entry despite attached background work.

**Steer first.** When a running parent can take a steer -- a live turn owner,
`supports_steer` on the published client, the captured session still routed, no
Stop, pending approval/question/native permission, compaction or claimed cancel
(a protected answering turn takes the steer but is never cancelled)
-- the send goes through the existing `steer_into_running_turn`
as the session's own human, with the reply-first guidance prefix, a minted
`steer_delivery_id`, the containment snapshot and the sendId/attachments. The
HTTP receipt returns at once: `{"ok": true, "steered": true, "responsive":
"steered"}`, or the teardown's `queued` answer when the turn ended during the
RPC. A steer the backend refuses falls through to the queue path below, unchanged.
A steered send arms one background grace timer (`STEER_GRACE_SECONDS`, 3.0 s)
for that turn; sends during it steer as well and join the same timer. The timer
proves consumption from the existing signal only: the `steering_consumed` settle
removes the raw text from `_pending_steers`. The other removers (teardown
requeue, RPC unwind, hard stop) end or replace the owner, which the cancel
rechecks. When the timer fires and any joined steer is still registered, it
claims the turn's single cancel and runs the same exact-owner
`cancel_owned_turn` below, with every recheck. A consumed steer, a changed owner,
session or Stop generation, or a claimed cancel ends it with no cancel, and so
does a client whose `steer_reaches_next_step` is True (a claude steer queued as a
`session/prompt`, `acp/claude_queued_steer.py`): the model reads that steer at its
next step without the running tool being cut, so a cancel would only throw the
turn's work away. On a KAS session with background jobs and Auto background on, a shell
command that holds the steer back is moved to the background 1.5 s after the steer, or
1.5 to 2 s after it starts (`acp/kas_steer_move.py`, [acp-client](acp-client.md)). A command that
started late can still be on its way out when the timer fires (the client's
`steer_moving_command`), so
the timer then waits another 3.0 s and asks again. The cancel is the fallback: for another tool,
for a command whose move failed,
and for one whose job Kiro Crew's limits would stop at once. The
unconsumed steer stays registered, so the cancelled turn's teardown requeues it
once through `_requeue_unconsumed_steers` as protected priority on its existing
row; a turn that ends during the grace requeues it the same way. The cancelled
turn's recovery reference (`responsive_chat._recovery_rows`) leaves that steer's
row out while its `steerState` is still `written`: the steer is the request the
next turn answers, so it never stands in the reference, framed as "not a new
request", as the opener of the work the cancel cut. The turn-end
tail, the next turn's start and `begin_close` drop a timer still waiting. A
timer whose grace ended without a cancel lets a later send in the same turn arm
a fresh one; once the cancel is claimed, later sends queue as today.

The grace belongs to a steer. A send that cannot steer -- a harness whose client
does not advertise `supports_steer` (and any client before its handshake), or a
steer the backend refused -- has nothing for the running turn to consume, so it
is queued and claims the cancel at once, with no grace. A manual `/compact` turn
(`slot._compact_command_turn`) refuses every steer and is a compaction like the
session's own: the send queues with the `compacting` receipt and nothing is
cancelled.

Otherwise, a running parent gets at most one bounded `cancel_owned_turn` attempt against the
exact Python turn owner and effective session captured by that turn. The
coordinator rechecks slot incarnation, routing, Stop generation, native activity,
pending interactions and compaction immediately before calling it. It never calls
`stop_turn`, `/interrupt`, reset, OS kill or child cancellation, and never claims
that tools stopped. The queue drains only through the existing runner's handoff;
a cancel error, unavailable handle or timeout leaves the accepted message queued.
Only a `None` result proves no cancel was sent: restore that same owner's prior
interruption/recovery state without overwriting a successor. An attempted cancel's
`timeout`, `error` or `no_turn` remains uncertain and retains recovery, matching
the session manager's cancelled-turn replay contract.
The initial turn admitted from idle is intentionally interruptible if it becomes
heavy work. An answering turn admitted behind a running or reserved turn is
protected from automatic cancellation: a burst queues rather than restarting
that priority answer repeatedly. The sends that waited drain together as one turn
(`responsive_chat.dequeue_waiting_run`, independent of
`dashboard.merge_queued_messages`), still one row and one sendId per message: the
drain reuses each row written at send, joins the messages in the order they were
sent (a steer put back at the head of the queue does not jump ahead of a send that
waited before it), and anchors the turn on the last. A send
carrying attachments, a possibly-delivered steer or a send with no written row
ends the run and drains alone.
Explicit Stop retains its separate contract. A retained priority cannot drain
while Stop is pending. Once the matching stop settles, its resolver wakes an idle
queue under the slot lock and admission reservation, rechecking the slot, session,
stop generation and interaction fences. If settlement races the ending owner's
final done-payload read, that owner performs the handoff before releasing the floor.

At an interrupted owner's end-of-turn usage check, a still-queued responsive
human entry defers Crew's proactive compaction until the protected answering turn
ends. Usage accounting still runs. The coordinator permits deferral only when its
ordinary compaction-due predicate passes and confirmed usage is below the existing
critical ceiling (`_POST_COMPACT_RESET_PCT`); critical or unknown readings, pending
verdict settlement, recycling, and already-started compactions retain their ordinary
paths. This is a turn-local request, not a changed threshold or a persistent flag.
The answering turn performs the normal check even if more human entries are queued.
Native harness compaction and hard context limits remain untouched: the previous
usage reading does not prove that a new prompt or attachment fits, so a harness
may still compact before answering. No tool-dispatch gate guarantees reply order.

Every responsive turn receives gateway-owned, prompt-only principles: write the
first sentence to the person within the first few lines of thought, before
planning tool calls or the full answer (when a tool will check or find the
answer, that sentence says only what will be checked and the answer comes once,
after the tools, unless that tool's own instructions ask for no text before it; text
after the tools never restates an answer already given, only what is new or one
short line that nothing changed), then delegate
substantial remaining work within existing permissions, answer a burst of messages
with one reply that adds only what is new (the reference marks the interrupted
turn's assistant rows as already shown), and inspect the existing
operation before continuing anything with an unknown result. A bounded,
redacted transcript reference restores the interrupted opener and observed
output, with each tool step marked `finished` (its output attached) or `unfinished`.
Kiro-cli stops a running tool when the turn is cancelled and records it as
interrupted; no late result arrives. The principles frame the pause as the gateway's
own scheduling rather than the person's act, let a read-only step run again and ask
for a changing step's state to be checked first; output remains evidence, not a new
instruction. This model-context
output is registered in the security-posture redaction sink inventory. The reference is held
until a turn lands, never copied into persisted human text or replayed as a new
user request. Delegation is agent guidance, not a guarantee that a model will
delegate or that an orphaned tool's eventual output can be recovered.

The same owner/member gate applies the principles to an explicit human steer,
including a steer whose body carries no `responsive` field. The existing steer
RPC carries one fixed prefix plus the raw message; pending identity, display,
transcript and mirrors carry only the raw message. A bounded process-local
raw-to-wire map makes consumption echoes match the actual sent text. An
unconsumed steer requeues with the same guidance, sendId, attachments and admission
snapshot, and reuses its already-written row when that exact row remains live.
No classifier, model selection or fork is added to choose between these paths.
The same-request `/prompts get` expansion forwards responsive guidance into its
nested runner without restarting the outer owner/protection lifecycle. Only the
provider sees the expanded request and gateway guidance; the transcript keeps
the person's original command.

**Question answers.** A native question on a live turn keeps its existing steer
answer route, behind the plain Bot UI, with the same gateway reply-first
guidance. An idle native/stateless card blocks no future, so its answer may start
a responsive turn and the user-row append retires that exact stateless record.
Blocking MCP asks keep their separate answer endpoint and live future; native
permissions and other approval futures remain unchanged.

**Limits.** A running turn awaiting approval or a question stays running, with
its interaction actionable and an ordinary human follow-up queued; automatic
priority cannot invalidate that wait. A truly blocking idle interaction also
holds the queue until its existing resolution/drain path can run it.
A compaction owning the runtime is not cancelled; an idle parent may admit its
next turn to wait on the normal session permit. Unknown cancel capability degrades
to the queue. Cancellation can leave an original shell or external side effect
running: there is no automatic replay, rollback, operation transfer or completion
claim. Background worker results retain their existing delivery ownership.

### Queued prompt durability

A prompt admitted while the slot is busy is answered `{"ok": true, "queued":
true}` and held in `slot._queue`. Its transcript row is written by the DRAIN,
not by the enqueue, so the queue is the only record until it runs — and a
gateway restart in that window (an auto-update, a watchdog exit) would drop
the prompt with no row, no error card, and an empty queue on reload.

The slot save therefore persists it. `slot.durable_queue_entries()`
(`slot_queue_repository.durable_queue_entries`) selects the entries and the
metadata line carries them as `queued_prompts`, a `SLOT_OWNED_META_KEYS` field
so absence clears it.

- **The accept STARTS the write, it does not wait for the interval.**
  `queue_for_next_turn` hands `flush_slot_now` to the executor
  (`start_queue_persist`) so the residual loss window is one save's duration
  rather than one flush interval. BOTH accept sites use it: the busy-slot path
  and `chat_handlers`' sub-agent hold branch, which holds an IDLE slot where no
  drain is coming and the wait for the last sub-agent is unbounded. Each accepts
  onto the same queue under the same ceilings, so each starts the write.
  Started, not awaited: the acknowledgment keeps
  its existing meaning — accepted in memory, durable on a flush — because making
  durability a precondition would refuse a queued send on a slow or failing disk,
  taking the user's words away at the one moment they cannot be re-read from the
  transcript. A failed background write is logged and stays owed to the periodic
  flush; with no running loop (a synchronous caller) the flush owns it as before.
  **One writer per slot.** Two immediate writers would snapshot independently and
  the transcript's file lock orders their commits, not their reads, so the older
  snapshot could land last and put back a value missing an acknowledged prompt.
  A send arriving mid-write records the debt (`_queue_persist_owed`) and the
  finishing writer runs one follow-up pass when the queue still differs from disk.
  That flag gates only the writers it starts, so the save closes the rest: inside
  the history lock it compares the slot's committed-queue witness
  (`_queue_persisted_sig`) against the value held when it read the queue, and
  refuses the pass when another writer committed in between. Only a committed
  value refuses — a queue that merely moved is an ordinary consistent past state —
  and a refused pass leaves the queue owed rather than dropped, so losing the race
  costs one flush interval of lag instead of an acknowledged prompt. A rows-only
  write over another holder's line is exempt, since it defers the key instead of
  deciding it. Both refusals this adds mark the slot dirty on the way out, because
  `flush_slot_now` clears `_dirty` on any return that did not raise and compares
  `_dirty_gen` to spot a concurrent mark: without it a refused pass would drop
  window rows it never wrote, and the queue signal cannot cover them once the
  overtaking writer has satisfied it.
  The empty-window merge of a message-less slot takes the stale-queue and the
  replaced-slot refusals only when the caller passes `refuse_stale_empty_merge`,
  which the periodic flush alone does because it re-runs a refused pass on its next
  tick. A route save (tag, folder, pin, transfer) and a close commit unconditionally,
  since their callers roll back an acknowledged edit or ignore a refusal; a route save
  holding a queue snapshot older than a committed queue still commits its edit and
  leaves the on-disk `queued_prompts` as written (`queue_deferred_under_lock`), so the
  queue stays owed. On a tab with no metadata line the merge writes nothing and
  credits `_queue_persisted_sig`, so queue drift alone does not re-run the save on
  every tick.

- **A closing chat starts nothing from its queue.** `_start_next_queued_turn`
  returns without a dequeue while `slot.is_closing`, on entry and again just before
  the dequeue, because a close can begin during the drain's own reads. The turn a
  close cuts off therefore writes no row for the next message and starts no turn for
  it: the archive save carries the entry in `queued_prompts`, and a reopen shows it
  waiting under the same rule as a gateway restart. The queue's own save for a message
  queued right before the close can commit while the archive runs, and the archive is
  then refused; `slot_close_handoff.close_archive` runs it again, at most three times in
  all, and only when that is why it was refused. That save keeps no cron result,
  webhook message or app message, and no typed or Bot's message past its size and count
  bounds. Each message still queued that the saved queue does not hold rings the bell
  once, with its whole text, cut into several notes when it is longer than one note
  takes (`slot_close_handoff._notify_unsaved_messages`). These rules bound it:
  - A message of a webhook connection that ended is dropped, as the drain drops it.
  - The gateway's own entries, an automation steer included, stay silent.
  - A webhook message is settled by its note, whose key is its delivery id and part
    number. The note is written to the bell's file first; only then does the webhook
    inbox record the message as dropped. The inbox never runs a message whose note is in
    the bell, and after a restart it adds the parts that a stop left out
    (`slot_close_handoff.bell_holds`). From the pop until the bell has rung, the
    inbox keeps the message (`slot_close_handoff.close_at_work`), so a stop in between
    runs it after the restart. A note that cannot be written is shown from memory, and no
    drop is recorded.
  - One close puts at most `MAX_NOTES` (100) notes in the bell, half of what the bell
    keeps, and one message takes at most `MAX_NOTES_PER_MESSAGE` (20) of them. Each
    waiting message gets one note before any gets a second; the rest is shared in queue
    order. A message that needs more than its share is cut at its end, and its first note
    starts by saying how many characters are missing. When more messages wait than there
    are notes, the note of the last message told says how many messages are missing.
  - With the webhook inbox on, only one webhook message waits in the chat's queue. The
    inbox puts each of the others in the bell itself, in order, once the close is over
    (`slot_close_handoff.tell_closed_chat`), and then acks it. A note that cannot be
    written keeps the message, and the inbox tries again. A deleted chat rings nothing.
  - The check for a permanent delete is the last wait before the notes are pushed, so a
    chat deleted by then rings nothing. A slot that went back into the table rings
    nothing either.
  - A private chat's note is marked `restricted`.

  The close that popped the slot calls it last, on every exit, so a hand-over to a chat
  recreated under the same key rings too, except for the messages that the hand-over
  counted (`_handed_over_ids`): it reports the lost ones itself. A turn that outlives the
  close's wait gives its unread steers back to the popped slot, so the same check runs
  once more when that turn ends and rings what was not told or saved before. The first
  check leaves one of the 100 notes free for it. An armed
  sub-agent summary does not start in a closing chat either. A close that fails and
  puts the slot back calls `slot_close_handoff._reopen_after_failed_close`, which lifts
  the fence, asks for a held summary again, and, once the cancelled turn has ended,
  runs the ordinary parked-queue drain.
  A permanent delete raises the same fence when it pops the slot, so the turn it
  cancels cannot start a queued message that would write the deleted transcript again.
  Pinned by `test/test_close_keeps_the_queue.py` and
  `test/test_closed_chat_unsaved_messages.py`.

- **Run now dispatches an idle queued card; it does not cancel child work.**
  `POST /api/chat/slots/{slot}/interrupt` keeps its stop-and-preserve behavior
  while the parent turn is running. When the parent is idle, the endpoint
  **requires** an explicit `queue_id` naming the selected card: it revalidates
  that exact card and starts it directly. A missing, empty, or non-string
  `queue_id` on the idle path is rejected with `400 invalid_queue_id` — the
  bypass exists only to run a card the user chose, so it never falls back to the
  queue front or dispatches unselected work. The running path leaves
  `queue_id` optional: a running-parent interrupt is a stop-and-preserve, and
  the `queue_id` there only promotes the matching card to the front, so a value
  that matches no card is a no-op rather than a refusal. A promotion, here and
  in `session_run_queued`'s running path, goes out to every tab as a
  `queue_reorder` frame (`announce_queue_order`) before the stop waits on the
  turn, so a reorder arrow pressed afterwards PUTs the promoted order.
  A Run now on a running parent is no Stop of an engine retry that waits in the queue
  (`ReplayFamily.ENGINE_RETRY`: the retry of a turn whose engine died, or one behind a
  background job's turn). It moves the slot's and the session's Stop counts, so both doors
  claim through `_claim_run_now`, which moves the waiting records along
  (`RecoveryReplays.let_run_now_pass`), and `_interrupt_claimed_turn` does the same for the
  session's count before it sends the stop (`expect_run_now_stop`), because the ended turn
  can drain the queue while that is still awaited. A Stop before or after the Run now still
  cancels the retry, and every other replay is cancelled by a Run now as by a Stop.
  This explicit action bypasses only the background-subagent user-message hold;
  an active stage, a stop in progress, or a relay archive still refuses it.
  Attached subagents keep running, and their later completion injections use the
  ordinary busy-slot queue. If admission revalidation removed the selected card,
  the endpoint returns `409 queue_item_unavailable` so the client releases its
  pending-action latch instead of treating a no-op as accepted. Interrupt requests
  that produce a command outcome are audited to the SEL as a
  `dashboard_interrupt` command: the idle dispatch logs `outcome="started"`, a
  running press logs the `stop_turn` outcome (`soft` / `hard` / `idle` / `compacting`), and a
  superseded or already-in-progress press logs `outcome="noop"`. Requests
  rejected before a command outcome, including validation and idle-dispatch
  race refusals, are recorded by the generic mutating-API audit instead.
  The drain also runs an entry `session_run_queued` marked chosen
  (`RUN_NOW_CHOSEN_KEY`) first, past the sub-agent hold, except while a teardown or
  edit hold is on.

- **The session's own human is never held behind sub-agents.** The sub-agent
  hold (`_dequeue_next_system_message`) drains system injections and keeps
  other user prompts parked until the wave ends. A composer send is not one of
  them. A composer send is one `token_auth` marked `is_dashboard_user` (a
  validated dashboard token with no app claim); a loopback internal-secret
  caller (an MCP tool, a cron script's `send_to_session`) never is. On
  an idle slot whose children are still running, `api_chat` holds every other
  send; the composer's starts a turn at once, whatever the busy-send mode. On a running slot, every composer send that reaches the queue carries
  `meta.composer_send`: a Queue choice or an `auto` send Jev decided to queue
  (`queue_for_next_turn(composer_send=True)`), a steer that was unavailable
  (the same fall-through), a send with `steer` whose first word is a typed command
  (`is_harness_slash_command`: `/goal`, `/compact`; a command runs only at the
  start of a turn, so it is queued and never steered; text marked
  `launch_origin: "software"` is not one and steers), or a steer the turn ended
  before consuming (`_requeue_unconsumed_steers`, from the slot's `_steer_act_now` set).
  `releases_past_subagent_hold` lets it drain at that turn's end like an
  injection, because Queue means after this turn, not after the background
  work. A card the turn-end read hands the floor (`required_queue_id`) runs
  under the hold when it carries the mark and stays queued otherwise. A peer's
  `session_send`, a channel message, an app send and an internal-secret send
  all wait for the wave. The
  mark decides ordering only, never authority, and the drain pops it so it
  never reaches the row's meta.
- **Only a plain user prompt is durable.** An entry carrying a `kind` is an
  injection whose producer is gone (a cron notification names an event, and a
  restart is not that event happening again); an entry carrying a `payload` is a
  synthetic recovery continuation; an entry carrying `_on_consumed` /
  `_on_irreversibly_consumed` acknowledges an automatic payload through a
  callback that does not survive the process. `meta` rides along verbatim,
  because it holds the admission-time containment snapshot the drain
  re-validates against and an entry without one fails closed.
- **An agent-origin send is not a person's.** A `POST /api/chat` body that
  carries the key `turn_origin` (`dashboard/agent_origin.py`; `"agent"` is the one defined value
  and any other value reads the same) is how a hub conductor's send to a remote
  worker arrives (rfc-conductor-remote-dispatch §4). `chat_send` folds it into
  one `_person_send` value with the app-token test, so the send is handled as
  a send no person typed: `_directive_user_origin` False on the started turn,
  the queued entry and the sub-agent hold, the `crew` actor on the turn, the
  entries and the row (so `model.route` and the linked-thread echo skip it), no
  `_human_seen` attendance, no `HUMAN_TURN_META_KEY` on its row, no responsive
  path, no `message.steer` decision, no autonudge "user wins", no guide-tab
  note, Slack auto-link, edition observer or user-session count. Its text gets
  the credential and exfiltration-URL redaction the queue drain gives a
  non-user entry, on the `user` row and the turn input alike. A `steer` on
  it is refused as an app's is: it queues without the act-now intent and does
  not skip the sub-agent hold, because a steer would put its text inside the
  person's running turn, whose own `_directive_user_origin` the turn's
  directives keep reading. The mark only removes; app-scope checks still read
  the app token. Because the mark only removes, it needs no switch and no
  proof of its writer; a body without the key takes exactly the path it always
  did.
- **A script cron's send is not a person's either.** `ctx.send_to_session` posts
  under the internal secret with no app claim; `chat_send` reads its attested
  `cron:<job id>` key (`cron_slot_creator`) before it computes `_person_send` and
  folds it in, so the send takes the same no-person path as an agent-origin one
  (no `HUMAN_TURN_META_KEY` on its row, `_directive_user_origin` False) under the
  `cron` actor. Its text is not redacted again: `ScriptContext` redacts it before
  it is sent. A caller that only asserts a `cron:` header gets no such reading
  (`test/test_cron_send_is_not_a_human_turn.py`).
- **A person's turn takes the chat's Trust or YOLO only when the machine owner is shown to
  have asked for it.** `deny_override.opener_is_outside` is the one place that says so, at the
  turn's start: a turn with `_directive_user_origin` and neither `_directive_owner_origin` nor
  a channel's mark is another dashboard user's and follows no mode. So every door a person
  has (a send, a queued or steered send, an edit and resend, a rewind, a Regenerate, a queue
  card's edit, `POST /v1/chat/completions`, `POST /v1/responses`) only has to pass
  `is_host_owner_dashboard_request` as the owner mark, and one that says nothing gets the
  narrower answer; a call with the bare internal secret names no person and is not the
  owner's. A turn drained from the queue is judged entry by entry. An entry's
  `OUTSIDE_TEXT_META_KEY` (`meta.outsideText`) outranks its origin marks: true for text a
  caller knows is not the crew's (an app's edit, a peer whose own turn follows no mode), false
  for a retry of a turn that did follow, from which a crew's steer took the owner mark.
- **A second run of a saved request keeps the first run's answer.** Each run writes on the
  request's row whether it took no mode (`outside_text.note_row`), and a steer that ended the
  turn's mode marks its own row. Continue adds no words, so it reads that
  (`archived_prefix.request_marks`, over the older saved rows when the window no longer
  holds the request): a continuation of such a request takes no mode whoever presses it, one
  another person or an app presses takes none either, and one no person pressed (a usage limit
  that reset, Resume all, `kirocrew resume`) follows as the request did while the Shared Crew
  preview is off, and follows no mode with it on. A Regenerate is its
  presser's: another person's follows no mode, the owner's does unless the row is still an
  app's text or a card a restart handed back.
- **Provenance does NOT survive the restart, and that is a security property.**
  `_directive_user_origin` / `_directive_channel_origin` record that an entry's
  words came from an authenticated human, and the drain reduces the consumed
  entries' flags into `producer_is_user_facing`, which admits user-surface and
  self-arming directives and exempts them from the LINKED containment
  constraint. The metadata line is an ordinary readable-writable file in the
  crew home, not a write-protected one, so a flag read back from it is
  indistinguishable from one a prompt-injected agent's shell wrote — authority
  granted to whoever can write the file. Neither half of the round trip moves
  it: the keys are absent from `_DURABLE_QUEUE_KEYS` so the writer never emits
  them, and `sanitize_restored_queue` drops a hand-added one, so a restored
  entry is non-directive by construction.
- **Correctness rests on the window and the queue being ONE observation.** The
  drain removes the entry and appends its row in the same event-loop step, and
  the save runs in the flush executor thread, so the save takes the pair under
  one consistency generation: read the queue, snapshot the window, read the
  queue again, retry while the two disagree, and REFUSE the save (nothing
  written, the entry still owed) when no pair is proven inside the budget. Read
  separately, the two halves could commit a file showing neither the entry nor
  its row. A crash between the drain and the save loses the row as well, so a
  replayed entry is a prompt the transcript never recorded — never a second copy
  of one it did. The pairing and the in-lock committed-witness refusal are the
  save's guards in `dashboard/slot_persistence/write_guards.py`
  (`paired_window_snapshot`, `_queue_snapshot_is_stale`); the value rides the line
  that `metadata_line.build_full_line` folds.
- **Restored entries are handed back as queue CARDS, not dispatched.** Nothing
  drains an idle slot on boot, so the user sends, edits or deletes them. This is
  the same rule `sendTurn.ts` follows for an indeterminate send: a prompt whose
  turn may have run un-persisted must never be auto-resent. A History resume
  answers with the cards in `queue` (the slot-detail field), and
  `resumeFromHistory.fulfilled` draws them below the rows it opens, as it does
  the live cards of a chat resumed while it is on screen. Resume on an
  interrupted slot runs only that turn and leaves the cards waiting, so while the
  main chat or a split pane offers Resume over restored cards, the composer
  placeholder says how many wait to be sent (`turn_interrupted_restored_queue`,
  which first points to the collapsed queue strip) or, for one card,
  `turn_interrupted_restored_card`. The choice is on the count, not the plural
  category, because one card shows its Send now button without opening the stack.
  A card a signed-out turn put back under a row it had to itself keeps that row
  across the restart: the persisted entry carries `put_back` (its group and the
  row's `meta.mid`, `slot_queue_repository.DURABLE_PUT_BACK_KEY`), and once the
  window loads `AppliedMeta.settle` puts it back under that row
  (`relink_restored_put_backs`), so it reads as already written and its Send now
  writes no second row. Its sign-in hold is not restored, so it waits for a person
  like every restored card. A link whose row the window does not hold is dropped,
  and a merged group, whose cards are sent one at a time once restored, restores
  as plain cards.
  A crewmate's chat draws its queued messages as bubbles, but a held entry
  (`meta.held`) keeps a queue card with Send now, edit and cancel, so the hint
  counts those cards; an entry whose user row is already written
  (`meta.written`) offers only Send now. The crew window (read-only cards)
  keeps the plain Resume hint, since it does not let the user send a card.
  A waiting card is not work coming: the slot frame's `queue_held_depth` counts
  the restored cards that wait for a person (`is_held_queue_entry`: not chosen
  with "run this next", and not a parked send the startup drain accepted while
  that drain's attempt lasts; once it ends every card still queued is held, a
  later accepted card it starts by id after the running turn included), the
  sidebar row, board lane and command center count only
  `queue_depth - queue_held_depth` (`readyQueueDepth`).
- **A held card says it waits.** `queue_entry_view` sets `meta.held` from
  `is_held_queue_entry`, the same verdict `queue_held_depth` counts, beside the
  `meta.restored` provenance, and the slot-detail queue snapshot copies the
  restore marks that verdict reads. Provenance is not state: a restored card
  chosen with Send now, or one the startup drain accepted, is not held, so its
  hourglass turns like a live card's, and only a held card's hourglass stands
  still (`QueueStack`). A held card shows "Restored after a restart. Won't send
  on its own." (`components.queueStack.restored_held`) on its own wrapping row
  under the message, and the card grows by the row's measured height. The row
  hides while an action on the card is in flight, while its editor is open,
  and where the stack does not offer Send now, edit and cancel. The flag rides
  only the queue a slot read or a History resume returns, so a `slots` frame
  whose `queue_held_depth` moved for an open pane re-reads it (`slotList.ts`):
  the active pane through `refreshSlot` unless the turn-end branch already did,
  other open panes through the warm path, once per frame.
- **Durability does not depend on the mutation site.** `_queue_persisted_sig`
  records what the last committed save wrote and `slot.queue_persist_pending`
  compares it against the live queue, so an in-place rewrite — a reorder, a
  force-stop clear — is picked up by the periodic flush
  without each site marking the slot dirty. The flush and the resumed-slot no-op
  guard both read it beside `_dirty`.
- **A rows-only handover save defers the key** (it is in
  `ROWS_ONLY_DEFERRED_META_KEYS`): the line describes the live holder, whose
  queue this write does not own. The popped slot keeps owing its own entries,
  which is the conservative side. `_persist_handover_tail` therefore treats an
  owed queue as work — a queued prompt changes neither the window length nor
  `_dirty`, so its "nothing owed" test would otherwise answer True over one — and
  judges each owed entry's durable future by who writes the line next: an entry
  with none is reported in every register that can still hold it — the
  warning log, the `prompts_lost` field of its returned result, and a dashboard
  notification that names the slot and the count (never the prompt text).
  Nothing in the
  process visits that slot again, the same position the held `/note` lines are in.
- Bounds: `MAX_DURABLE_QUEUE_ENTRIES` entries and `MAX_DURABLE_QUEUE_BYTES` of
  serialized value, admitted front-first because the front runs first. The byte
  budget is `TRANSCRIPT_HEADER_MAX_BYTES` less 16 KiB, because the value rides the
  one metadata line that export, pins and `/note` read only up to that ceiling: it
  keeps the queue ALONE under the ceiling, with 16 KiB left for the line's other
  fields and a pin. The queue with the line's other fields, or a queue with large pins, can still pass
  the ceiling while they last, which the readers refuse (fail closed) until enough
  of those fields clears. A prompt past the budget is
  reported (the accept warning, the card's label) rather than written past the
  ceiling. An over-budget prompt is DROPPED, never truncated — a shortened
  prompt replayed as the user's own words is worse than one reported as not
  carried. The restore keeps the same count cap and the wider
  `MAX_RESTORED_QUEUE_BYTES` byte ceiling, costed against the same key
  projection, because the writer's bounds bound only what this gateway wrote and
  the line can be edited outside it, while whatever the restore admits is
  retained live and re-serialized by every later save. It is wider because a
  line can carry a queue saved under a larger budget: an entry past the writer's
  budget comes back live, its card marked as not surviving a restart, and the
  restore leaves the slot owing the save that keeps what fits
  (`restored_queue_signature`), so the first flush writes it. The projection
  matters: the restore adds `kind: ""` to keep a restored entry out of the
  system-injection paths, and billing itself for that key would make the
  reader's budget the smaller of the two, so a queue written just under the
  restore's ceiling would drop its tail on the way back in — losing a prompt that
  WAS durably written.
  `MAX_DURABLE_QUEUE_SCAN` bounds how much of the raw value is INSPECTED, which
  the retention cap does not: the apply phase reading it is loop-affine, so a
  hand-edited line must not buy startup work proportional to its own length.
  Entries past it are counted as not restored, never quietly ignored.
- The send is **not refused** when the bounds cannot carry it: taking the user's
  words away at the one moment they cannot be re-read from the transcript is
  worse than a best-effort durable copy. `durable_queue_view` returns the
  persisted entries and the candidate count from ONE read of the queue, and the
  save logs their difference once, naming the slot, so the omission is an
  operational fact rather than a silent one. The pairing matters: counted from
  two reads, an ordinary send landing during a save is reported as a prompt the
  bounds refused. The ACCEPT reports it too, and earlier:
  `warn_if_not_durable` logs at WARNING when the entry just queued is one the
  write will not keep, naming the slot, the entry, the candidate count, the
  carried count and which ceiling refused it. Both the verdict and the reason are
  read off `durable_queue_entries`' own output — an entry absent from a full set
  was refused by the count cap, absent from a short one by the byte budget — so
  nothing re-implements the interacting ceilings. The same verdict reaches the
  queue card: a refused entry's `queue_push` frame carries `meta.durable: false`
  (the busy-slot send and the sub-agent hold alike), and the card shows a quiet
  "won't survive a restart" label. A live card is judged once, when it is
  pushed; every slot-detail read judges the whole queue again
  (`chat_delivery.queue_view` over `refused_durable_ids`), so the turn-end
  refresh corrects a card that a drain, an edit, a reorder or a requeued steer
  at the head moved across the bounds. The HTTP receipts do not carry it:
  nothing reads them for it.

## Cross-Surface Reply Mirror

The same conversation can appear on a channel and in the
dashboard. Two models relate the surfaces:

- **Slack — one session, two surfaces (fold-in).** A linked Slack thread folds
  into the dashboard session: the handler swaps the session key to the linked
  dashboard session via `get_session_for_thread`, so there is a single backing
  sid and Slack is a projection of it (see *Slack Thread Linking*).
- **Discord / Telegram / Webex / Teams / WeCom / Weixin — two sessions, bridged by a mirror.** The channel message
  runs under its own channel session (`{channel}:…:genN` → its own sid); the
  dashboard surfaces it as a separate slot with its own sid. One logical
  conversation therefore has two backing sids, bridged by the mirror.

`messaging.link.legacy_dashboard_mirror_key(channel_session_key)` computes the
dashboard-side key: `"dashboard:" + history._safe_key(channel_session_key)`. It
MUST use the same `_safe_key` sanitizer as the slot-naming path (every non-word
char → `_`, not only `:`); a narrower sanitizer silently mismatches for keys
containing spaces/unicode, so the mirror never fires despite `/link` succeeding.

**Directions.** Inbound (channel → dashboard display) is independent of the
mirror link and always on — the channel turn writes the shared `conv_log`, which
the dashboard rehydrates as a slot. Outbound (dashboard → channel echo) fires
only when a `mirror` `ChannelLink` exists on the dashboard-side key:

```
   Messaging channel                            Dashboard tab
  ┌────────────────────┐   inbound: ALWAYS ON   ┌────────────────────┐
  │ channel session    │ ═════════════════════▶ │ dashboard slot     │
  │ …:genN  (sid A)    │                        │ dashboard:…_genN   │
  │                    │ ◀── outbound: only ──  │ (sid B)            │
  └────────────────────┘      when /link is ON   └────────────────────┘
```

**API:**
- `SessionManager.set_mirror_link(key, link)` / `clear_mirror_link(key)` /
  `get_mirror_link(key)` — persist/read the outbound `ChannelLink` (Slack routes
  to `set_slack_link` so its reverse index stays intact). The read synthesizes a
  Slack mirror from the legacy `slack_thread_ts` / `slack_channel_id` fields only
  when a thread is named: a threadless Slack row — the bucket `set_channel` stamps
  on a channel session's first turn, which `clear_mirror_link` leaves behind — is
  bookkeeping nobody can deliver through and reads as `None`, so no reader needs
  its own copy of that rule. `clear_mirror_link` takes BOTH spellings a channel
  session's binding can live on in one save — the canonical row and the
  pre-unification `dashboard:` row it superseded — because the read falls back
  to the older row the moment the canonical one is gone: popping the winner
  alone left the session reading as mirrored to its previous target, and the
  dashboard redrew the row its Unlink had just reported removed. The link may
  also carry the **peer it was admitted for** (`ChannelLink.principal`), stored
  inside the `mirror` row and read back with it: the dashboard's mirror-link
  handler records the `user:<id>` it resolved and admitted, a Discord `!sessions`
  pick records the pressing owner, and every other writer (an origin bind, a room
  or thread target) records none. Because `session_map.json` is writable by
  in-sandbox code, such a row carries an `admission` — HMAC-SHA256 over the
  canonical session key and the whole location under a key derived from the
  sandbox-masked `token_signing.key` (`kiro_crew.mirror_admission`) — minted ONLY
  by those two creation paths before they hand the link over. A key-named
  session's row carries one even with no peer, minted also by the binds its own
  conversation makes from inside (the origin bind and the in-channel link), so its
  stored `channel_id` cannot be repointed. `set_mirror_link`
  never mints or repairs one: it stores the caller's bytes verbatim, so a rollback
  that re-sets a row it read back keeps a verifying admission byte-for-byte and can
  never sign a planted one
  (every rollback first passes the row through `mirror_admission.restorable_link`,
  which strips a peer whose admission does not verify), and a row assembled
  anywhere else never verifies. Neither field is part of the binding's identity —
  the nonce rule, `find_mirror_sessions` and the location sweep compare links by
  location alone; a rollback's ownership guard alone compares the whole row
  (`ChannelLink.same_row`) — and both are replaced with the row, so a rewrite that
  names no peer stores none. Their reader is the per-send recipient
  check in [messaging](messaging.md) (§ Proactive sends), for a dashboard-born
  session whose key names nobody: it hands the roster the peer only when the
  admission verifies
  for that session and location, and a rotated signing key refuses every such
  mirror until it is re-linked.
- `SessionManager.clear_mirror_link_if(key, channel_type, token)` /
  `clear_slack_link_if(key, channel_type, token)` — compare-and-clear as ONE
  step under the map's own lock: the binding held is recomputed into its row
  token (`messaging.link.binding_token`, with the binding's persisted nonce)
  and cleared only if channel and token both match; False is a mismatch — the
  binding changed, or there is none — and nothing is touched. The only way an
  unlink that NAMES a binding clears it. A route that reads the binding,
  compares it and then clears it performs two steps, and a rebind landing
  between them (another thread's `!sessions` pick, a rival claim, the
  dispatcher re-asserting an origin mirror) is cleared by a stale unlink that
  matched the binding before it — so the routes hold no compare of their own
  (`test_channel_connect_row.py::TestCompareAndClearIsOneStep` enumerates
  the unlink routes and asserts it). The mirror twin clears exactly as
  `clear_mirror_link` does (both spellings, one save, the unbind audit); the
  Slack twin clears both key spellings of a dashboard session.
- `SessionManager.clear_mirror_links_at(link)` — value-keyed sweep: clears
  EVERY session whose mirror targets that exact non-Slack location and returns
  the cleared keys. The write counterpart of `find_mirror_sessions`, and the
  only clear that reaches a binding stranded under a key spelling the
  conversation no longer derives (a rotated DM generation, or a pre-unification
  `dashboard:` row of a DIFFERENT session — the same session's own legacy row is
  within `clear_mirror_link`'s reach).
- `POST /api/chat/slots/{name}/mirror-link` | `mirror-unlink` — dashboard-side
  endpoints (auth posture matches `slack-link`: under the `/api/chat`
  `mixed_internal_paths` prefix, never the strict `internal_paths` set).
  New links use `{channel_type, target_id}` and resolve the opaque configured
  target server-side; the legacy `{conversation_id, thread_id?}` body remains
  accepted for compatibility. A successful new link posts an anchor plus the
  last five redacted messages before persisting the mirror. `mirror-unlink` is
  what the session menu's **Unlink from X** item calls for EVERY row — a body
  naming a `slack` binding is the slot's Slack thread, and the handler hands it
  to `slack-unlink`'s (which owns that teardown: both key spellings, the slot's
  own fields, the thread's reverse index, the courtesy note). Which store a
  binding lives in is the server's fact, kept beside the code that enforces it
  (`mirror-link` refuses Slack on channel type, so no slack-typed mirror is
  creatable, and `SessionMap.get_mirror_link` already reads the thread as the
  session's mirror); the menu carries no channel-to-endpoint switch of its own
  — the same client-side inference, made for the `driven` flag, renders a
  paused Slack row as a one-way link. It is
  the one user-facing action that SEVERS an explicit binding, as
  distinct from the Disconnect row, which pauses it. Disconnect means "output stops, the binding stays",
  so the chip and menu carry no other sever action; the Unlink item
  exists because a paused binding is still a
  binding: it still routes that conversation's messages into
  the session and still counts as a mirror for session control, so a session
  disconnected from the menu stays refused ("sessions mirrored to a channel
  cannot control other sessions") with no exit short of an in-channel `/unlink`.
  The item is offered on every channel the session is explicitly bound
  to and never on a channel the session was BORN in: a channel-born session
  carries two rows for its own conversation — the `origin` row and the
  self-mirror `bind_origin_mirror` writes on every inbound turn — and popping that
  mirror would leave dashboard-taken turns and the auto-compact notice reaching
  nobody until the next inbound message rebound it, so the menu judges the group
  by its `origin` row and offers Disconnect alone there. On success the dashboard
  drops that channel's explicit link rows at once (`dropSlotLinks`) and the
  endpoint's own `push_slots_update` confirms it. **The request names the binding
  it severs.** Both `mirror-unlink` and `slack-unlink` accept an optional body
  `{channel_type, binding}` spelled as the slots projection spells the row: the
  channel and the row's opaque `binding` token, a digest of the WHOLE binding —
  channel type, full conversation id, thread id and the binding's own persisted
  nonce — minted by the projection
  (`messaging.link.binding_token`) and recomputed by the map from the binding
  it holds inside `clear_mirror_link_if` / `clear_slack_link_if`, which clear
  only on equality; the body reader `_expected_binding` in
  `dashboard/state_parts/slots_frame.py`
  is the routes' one piece of the guard, and the routes hold no compare of
  their own. The token, not the redacted
  `target`, is the identity, because the display tail drops the thread and the
  id's head: a Slack thread and its same-channel replacement (a re-link after an
  unlink, or a Slack-side resume, both land in the same owner DM on a fresh
  thread) read alike on `target` and differ on `binding`. The nonce is what
  separates a binding from its byte-identical recreation: `SessionMap` mints one
  (`mirror_nonce` beside `mirror`, `slack_link_nonce` beside the Slack fields)
  whenever a binding is created or its target changes, keeps it across an
  identical rewrite (the inbound paths re-write the same coordinates on every
  turn), and drops it with the binding — so unlink → reconnect the SAME target
  yields a new token, and a delayed unlink from a tab still holding the old row
  is refused instead of deleting the binding another tab just made. A binding
  written before nonces existed has none and its token digests the coordinates
  alone; the binding that replaces it carries a nonce, which is all the guard
  needs. The menu always sends
  it, because the row it renders can be stale — a tab that missed a slots push
  while its socket reconnected still shows the old row after another tab
  rebound the slot — and a key-only clear would delete the binding the clicker
  never saw. A mismatch, or no binding at all, is 409 `mirror_changed` and
  clears nothing; the menu reports it under the row as **"The X connection
  changed while this menu was open. Nothing was unlinked; the row was
  refreshed."** — worded after what the refusal knows (the connection the row
  was drawn from was replaced, nothing was cleared) and never as "no longer
  linked", because a nonce-only mismatch (a Slack thread replaced in the same
  channel, a rebind after an unlink from a second tab) means the channel IS
  linked, to a new target, and the refetch redraws the row as connected beside
  the notice — and refetches the slots. While that notice shows the channel's
  Unlink item is not rendered at all and the toggle row's consequence line and
  direction tag are withheld — the refetch may redraw the very same row (a
  binding re-linked on the same channel), and an Unlink (live or dimmed — a
  dimmed one still read as "odd"), or a line or tag saying the connection
  stands, directly under "nothing was unlinked" contradicted it; they follow
  the notice and return with its dismissal (or the row's next click). The
  agent hand-off item stays, for the stale refusal as for every other failure:
  inside Radix menu content it is the notice's only keyboard-reachable
  escalation and renders in the notice's own branch, `aria-describedby` the
  notice's id (`errors-use-error-notice`'s third sanctioned state — a notice
  with neither `askAgent` nor that sibling is a dead end), and a notice that
  says the connection changed is a question the agent can answer — which the
  item now says under its label, in the menu's own sub-line grammar,
  **"Ask what this channel is linked to now."**: a bare sparkle item in a menu
  whose every other action self-describes was the one control a reader could
  not identify ("no idea what it does or why it's in this menu"). Only the stale
  refusal carries that line; an ordinary failure keeps the bare item, as the
  hand-off reads everywhere else in the dashboard. A body naming
  the channel without a token is refused the same way (the caller tried to
  name a row and failed — never the unconditional clear); a body that is
  present but not valid JSON, or not a JSON object, is 400 `invalid_body` and
  clears nothing (reading it as "no body" would hand a caller that garbled its
  row the unconditional clear); only an EMPTY body keeps the unconditional
  clear for callers that hold no row.
  The Unlink item names its outcome under its label — for a two-way binding
  "Removes the connection — X stops driving this session. Reconnect anytime
  from the session menu.", for a one-way mirror "Removes the connection —
  replies stop going to X. Reconnect anytime from the session menu." — and
  every connected
  row's toggle reads **`Pause replies to X`** — the Disconnect action labelled
  for what it does, the symmetric twin of `Resume replies to X`, because
  "disconnect" everywhere else in life means sever and a reader read the row
  right only through its sub-line ("'disconnect' and 'pauses' pull in different
  directions"); a label change only, the pause semantics stand — and carries
  **"The connection stays."** — a full sentence, ended like `still_linked`'s,
  because the unpunctuated form read as "cut off, like a sentence missing its
  ending" (every sub-line says "the
  connection", never "the link": "Copy link" a few items up means a web address,
  and one word for two things in one menu read as a collision), because stacked under Disconnect the
  two verbs read as near-synonyms and a reader who cannot tell the temporary one
  from the permanent one clicks neither; a line under Unlink alone cannot
  separate them (with nothing under Disconnect there is no second term to
  compare against), and a bare removal verb reads as hard to undo, so the Unlink
  line also says that reconnecting brings the link back and where that lives:
  a reader who understood the verb still would not click it without knowing
  how easy the way back is. The way back is its own sentence: as a third
  dash-clause ("... until you reconnect — from the session menu.") the place
  attached to the nearest verb and parsed as "removes the link from the session
  menu". The place is named as "the session menu", not "this
  menu", because the same rows also open under the paused header chip and an
  unlink from there removes the chip and its menu. The Unlink line does not
  name the kind of link: "two-way link" made a reader pause on the one control
  that ends the lock-out ("I'd pause first because I don't fully understand
  'two-way link'"), and the tail carries what stops. The direction itself is
  an explicit label on every BOUND row, rendered from the row's
  `drives_session` in the menus' right-aligned tag grammar — **"Two-way · X ↔
  this session"** for a binding that drives this session, **"One-way · this
  session → X"** for a one-way mirror; an offer, bound to nothing, carries
  none — and the paused sub-line (`still_linked`, one string) carries no
  direction at all: two rows that looked alike carried captions that flipped
  between "messages there still reach this session" and "don't reach" with
  nothing marking why, and a reader who met both stopped trusting either ("I
  cannot tell which is true … I no longer trust the captions"). The Unlink
  line keeps its two tails (`unlink_outcome` / `_out`), because what a sever
  STOPS genuinely differs, and the label above it is what makes the two tails
  read as two kinds of link rather than as one caption that contradicts
  itself. The pair defines each
  other: one pauses and keeps the link, the other removes it and names
  reconnecting (the menu offers the same destination as a fresh `Connect` row
  right after) as what brings it back. The pause row's line is not limited to
  rows with an Unlink beneath them: a reader who has learned it on a mirrored
  session's menu and then meets a bare `Pause replies to X` on a born-in channel
  cannot tell whether that one keeps the conversation bound, and the line is
  true there too —
  the conversation stays bound and a reply there resumes it. Which direction
  label a row carries, and which Unlink tail, is the row's own
  `drives_session` — the slots projection's statement,
  per link row, that messages sent there land in this session — never an
  inference from the wire's `direction` or the channel name: a Slack thread row
  is projected `out` (its inbound routing is Slack's own thread index, not the
  mirror's inbound marker) yet a reply in a linked thread resumes this session
  while the link stands and Unlink evicts that index, so the projection marks
  it `drives_session: true`; a `both` mirror is `true` by its inbound marker, a
  one-way `out` mirror `false`, and the conversation a session was born in
  `true`. The server owns the routing fact; a client that re-derives it reads
  a paused Slack row as a one-way link. A row from a cached payload
  without the field reads as not driving until the next slots push.
- `POST /api/chat/slots/{name}/slack-pause` | `mirror-pause` — disconnect (or
  reconnect) a channel while **retaining** its binding, so inbound still routes
  to the same session and a later reconnect needs no re-link. Same auth posture
  as the link/unlink pair. Body `{paused: bool}`; `mirror-pause` also takes
  `{origin: bool}` naming WHICH non-Slack delivery is meant, because a session
  can hold two at once and they mute independently. Returns 409
  `mirror_not_linked` when the named delivery does not exist. The disconnect
  itself is never governance-gated (it only ever reduces egress); a denial
  silences the courtesy note posted into the conversation and keeps the
  disconnect. That note is skipped entirely for an `origin` disconnect, since the
  mirror resolver addresses the EXPLICIT mirror — a different conversation.
  Because the binding survives, the UI names the state rather than letting a
  paused channel read like one that was never connected: the menu row reads
  `Resume replies to X` — the verb names the state its sub-line describes; under
  a line saying the connection still stands, `Connect to X` read as a second link
  rather than a resume ("the title says 'Connect' but the small text describes
  the current paused state… I would not be confident which one I was about to
  do"). Every paused BOUND row reads it, a paused born-in conversation too:
  that row carries the direction tag, and a bare `Connect` under a tag
  asserting the connection stands is the same contradiction. Only a
  never-connected offer, which asserts no connection, keeps `Connect to X`. Every
  paused bound row carries a consequence line under the verb —
  **"Replies paused — the connection stays."**, the born-in row included (with
  only the verb saying it, a reader found the menu itself said "paused"
  nowhere), the
  direction on the row's label, not in the line (a consequence, not the word "linked",
  which collided with the neighbouring "Copy link" item; and led by what is
  paused, not by "Disconnected", which under a row reading `Connect` contradicted
  itself)
  — and a severable row keeps its `Unlink from X` item; a born-in row carries
  beneath that line the note that explains its missing Unlink, **"Started from
  X — the connection can be paused, not removed."**, connected or paused,
  because a reader who meets a
  mirrored channel's two controls and this channel's one could not tell "why one
  connected chat gets both choices and this one only gets the pause". **X is
  the label the server sends**, everywhere the destination is named: a bound
  row (and its failure lines) reads its link row's `label` as the slots
  projection spells it, the header chip reads the same row's label, and an
  offer reads the target's `label` from `channel-targets` — the same channel
  form with the destination on it ("Discord DM · 1234"), the one thing an
  offer must add since several destinations on one channel can be offered at
  once. On the offer row that label is split at its ` · `: the verb line keeps
  the channel form (`Connect to Discord DM`, the name the bound row and the chip
  use) and the discriminator is the row's muted sub-line — a human tail as the
  transport sent it ("#eng", "Direct Message", "yourself"), a tail that is
  nothing but the id of a `user:` target named for what it is (**"Direct
  message · 118273645"**) — because a raw id inside a button label read as
  broken ("I don't know whose number that is") and the reconnect path Unlink
  promises lands on exactly that row; an unavailable offer keeps the
  discriminator above its reason. The dashboard keeps no brand table of its own for these names (its
  `channelBrandLabel` is only the fallback for a wire row that carries no
  label), so one destination carries one name across the journey instead of
  three spellings a reader cannot tell apart; the header chip for a two-way binding
  reads **"Driven from X · replies paused"** (live: "Driven from X"; unlinked:
  no chip). Both states are ONE affordance — a menu trigger (with a chevron as
  its visible cue) that opens the session menu's own Linked surfaces rows FOR
  THE CHANNEL IT NAMES, right under the chip: for the paused chip the
  `Resume replies to X` row that resumes and the `Unlink from X` row, with
  "Resume or unlink X." as its `title`; for the live chip the `Pause replies to
  X` and `Unlink from X` rows, with "Pause or unlink X." as its `title`; no
  other channel's rows and no offers (a chip that reads "Driven from Discord DM"
  must not open a menu offering Slack or Telegram). The whole-session menu also ends
  with an add-a-person row for each of Discord, Feishu and Webex whose targets
  hold no `user:` target (Discord threads, Feishu `group:` or Webex `room:`
  targets alone): each ignores every message, group chats included, until a
  person is on its allow list, and lists a DM only for an allowed person. The
  rows read **"Add your Discord user ID"**, **"Add your Feishu open_id"** and
  **"Add your Webex email"**, each over a sub-line such as **"Until then,
  messages you send in Discord, in DMs or threads, are ignored."** (groups for
  Feishu, spaces for Webex), and each opens Settings → Messaging Channels →
  that channel with its allow-list field highlighted
  (`channels.allowed-user-ids-discord`, `channels.allowed-user-ids-feishu`,
  `channels.allowed-emails-webex`), through the page's leave guard, whatever
  the session is bound to. They are read off the same `channel-targets` list,
  which gains no placeholder because that list also decides who the channel's
  owner is (`sole_direct_target`). The paused chip is the one
  that invites repair — a chip that
  names a problem and answers a click with nothing is a dead click at the moment
  of need; a hover-only hint did not cure that (delayed, absent on touch,
  unread by a screen reader) — and the live chip is the same trigger because a
  button beside a plain span that looked identical gave one chip two behaviours
  a reader could not tell apart before clicking. It is not a second control: the
  rows are the one component that connects, pauses and unlinks, so the chip
  cannot disagree with the menu about what any verb means. Three states, each
  spelled differently, because the middle one is the one session control still
  refuses. **Link, pause and unlink publish only after the SessionMap write is
  durable**: the map's writer is debounced, so `mirror-link`, `mirror-pause`,
  `mirror-unlink`, `slack-link`, `slack-pause` and `slack-unlink` each `await
  state.sessions.aflush()` between the map write and the first thing that
  reports it done (the slots push, the note or backfill in the channel, the
  response) — a gateway exit before the deferred write would otherwise reload an
  unlinked binding on restart, lift a pause the user set, or lose a link whose
  thread already carries the transcript, and make the reported state a lie.
  (`mirror-link`'s claim runs off the loop, where a batch writes inline; its
  await is the same visible contract, normally finding nothing owed.) A failed
  flush surfaces as the route's error, never as `ok`; on `slack-unlink` the slot's
  own fields and the thread's reverse-index entry are torn down in a `finally`
  around the flush, so they follow the in-memory map in failure too — a teardown
  skipped by the raise would leave the row rendering, a reply in the thread
  resolving to the slot, and a retried Unlink refused with nothing to compare.
  They follow the map literally: the teardown is conditional on what the map
  holds once the wait returns. The write is a real thread hop and a second
  same-slot `slack-link` can run its whole handler inside it, so a link the map
  holds afterwards is that newer write (the route cleared the old one), whatever
  its thread — its fields and index stand, the thread gets no "unlinked" note and
  no struck control, and the answer carries `relinked: true`; an empty map means
  the old binding's fields and index are the ones to take down.
  Pinned in `test_channel_connect_row.py::TestPersistBeforePublish`, one test
  per route, and `test_chat_slack.py::TestSlackUnlink::test_a_failed_flush_still_tears_down_the_slot_and_the_reverse_index`, `::test_a_relink_that_lands_inside_the_flush_window_survives_the_unlink` and `::test_a_plain_unlink_still_tears_down_the_slot_and_the_reverse_index`.
- **Neither `mirror-unlink` nor `mirror-pause` detaches a channel-born slot.** Both
  act on the outbound mirror binding only (clear it, or mute delivery through it);
  the slot's `linked_session_key` — the channel session its turns run on — is
  untouched, inbound keeps routing to it, and nothing about what session control
  or the work ledger decide for that slot changes. Those gates judge a channel-born
  slot by `session_control.owner_dm_refusal`, whose one exemption is a 1:1 DM
  whose only human is the configured owner (see
  [session-control](session-control.md)); a thread session is refused before and
  after either endpoint, and an owner DM is admitted before and after — a paused or
  cleared origin mirror is still the same audience. "Cleared" is the store's word,
  not an empty row: `clear_mirror_link` pops the `mirror` row and leaves the
  namespaced bucket the first inbound turn's `set_channel` stamped into the legacy
  `slack_channel_id` field, and `get_mirror_link` reads that threadless Slack row as
  no mirror at the source (a row naming no thread is never synthesized into one),
  so the predicate — and every other reader — sees `None`. The one dashboard action that DOES change the
  verdict is `slack-link` on a channel-born slot: it binds the thread on the slot's
  effective key — the channel session — beside the untouched origin mirror, and the
  predicate reads that thread on its own (`get_slack_link`), because `get_mirror_link`
  answers the `mirror` row alone when one exists; the owner DM is refused as
  mirroring to a Slack thread until `slack-unlink` clears it. There is no "detach
  from channel" action: a channel conversation stays a channel conversation.
- **Three persisted pause markers, each keyed differently.** A mute must live and
  die with the binding the user muted, so the key follows what the flag is about:
  - `slack_paused` — the Slack thread. Cleared when the binding is REBOUND
    (different ts or channel), NOT on an identical-coordinate write: the Slack
    inbound path re-writes the same ts/channel every turn as its thread registry,
    so clearing on any write let one inbound message silently un-disconnect a
    thread.
  - `mirror_paused` — the explicit `mirror` binding. Read/written through
    `_mirror_key`, following the binding between the canonical row and the legacy
    `dashboard:` spelling.
  - `origin_paused` — the conversation the session was BORN in. Read/written on
    the CANONICAL row, never through `_mirror_key`: that helper migrates rows
    depending on where a MIRROR lives, which stranded the pause the moment a
    mirror landed on the canonical row.
  Each existence check is per flag: a born-in conversation is permanent, while an
  explicit mirror must actually exist, so a flag with nothing behind it reads as
  connected rather than reporting a session that delivers nowhere as merely quiet.
  Enforcement lives at the send sites, not in storage — see
  [messaging](messaging.md) for the `SilentRenderer` substitution that stops a
  disconnected non-Slack conversation being written to.
- `GET /api/chat/channel-topics` — owner-only list of the private Telegram topics
  the open dashboard conversations are mirrored to, for the Schedule form's
  destination picker; deliberately not part of `channel-targets` (see
  [messaging](messaging.md)).
- `GET /api/chat/channel-targets` — owner-authenticated union of Slack
  destinations and every registered transport's configured targets. The
  dashboard session menu renders this list with per-channel brand icons.
  Unavailable configured destinations are returned with a reason rather than
  silently omitted (Teams before first inbound; WeCom proactive send); the menu
  keeps those rows keyboard-focusable, shows the reason inline, and announces
  the same reason instead of presenting an unexplained disabled action.
- In-channel `/link` / `/unlink` — `/link` writes the link on the current
  conversation's `legacy_dashboard_mirror_key`; it does not control display, history,
  or the inbound direction — only the outbound echo. `/unlink` frees the
  LOCATION via the shared `messaging.link.release_conversation_location`
  helper (one implementation for every DM dispatcher): after the key-addressed
  clears it sweeps every binding whose mirror targets this conversation
  (`clear_mirror_links_at`), including a binding stranded under a rotated DM
  generation and another dashboard session's outbound mirror into the
  conversation — the same occupant set the Discord resume conflict check
  refuses on, so its "Run `!unlink` first" guidance is always followable. The
  reply reports the count when more than one binding was cleared.

**Delivery** (`chat_turn.recipient._deliver_cross_surface_reply` /
`_deliver_cross_surface_user_message`, via the shared `_resolve_mirror_target`
preamble) is best-effort and gated on: Slack skipped (its own inline mirror); a
registered transport with `supports_proactive_send` (every shipped transport
declares it; Teams and WeCom with per-target availability); and the `channels`
governance ceiling via `governance_permits("channels", channel_type)`, so an
operator policy
restricting outbound messaging is honored on this egress too (fail-closed on any
governance error — matching the Slack path). Egress text is redacted through the
canonical `redact_via_context` shim so a loaded companion's extra
credential/token regexes apply.

**No steer ack on the mirror.** Both reply legs (this one and the Slack reply
mirror in `turn_spec_hooks._turn_stop_hook`) send the reply without kiro-cli's
complete `[STEERING steer-…]` acks (`messaging.driver.strip_steering_markers`).
The reply row keeps the line, which the dashboard draws as its "Steered" chip. A
reply that is only the ack sends nothing, or the quiet end's outcome line when the
turn ended on `nothing_to_do`.

**Local images and attachments on the mirror.** The mirror never prints a path on
this host. The reply leg (`_deliver_cross_surface_reply`, and the Slack reply
mirror in `turn_spec_hooks`) runs the channel renderers' extraction
(`messaging.outbound_files.extract_local_refs_off_loop`) BEFORE splitting, through
`_cross_surface_images` and the renderers' own gates: the transport's budgets for
THIS conversation (`MessagingTransport.outbound_image_limits(conversation_id,
thread_id)`, its renderer's own, or `None` where its renderer would send no
picture there), the shared `upload_gate.uploads_restricted` ceiling, and roots that
are the live provider's `cwd` and `work_scratch_dir`, peeked with
`sessions.get_provider`. The reply is read from its saved rows, where each picture
names the session's stored copy
([history](history.md#inline-image-attachments-chat_attachmentspy)), so the read
(`_turn_reply_segments`) takes each row's text as the agent wrote it
(`message_entries.text_as_written`) and the gates judge those paths: the
attachments directory is not a root. Each row also loses kiro-cli's steering acks
and then the control-tag lines that end it (`strip_control_comments`, which
matches only at the end of the text) before the rows are joined, so a mid-turn
row's `<!-- keep-visible -->` cannot end up mid-body. A row that held only a tag
stays as an empty segment, so when it is the last row an earlier row's
`[OPTIONS:]` ask is not offered as the final one. Each extracted image goes out through the channel's own
picture send (`send_outbound_image(conversation_id, file, *, thread_id) -> bool`),
the call its renderer uses. Every reference that is not sent, because a gate did
not admit it, extraction refused it, or the upload failed, becomes `Image: <name>` in
the text, and a refusal or failure adds one `Warning: <name> …` line in a separate
message after the answer, so an `[OPTIONS:]` trailer still ends the answer.
Refusals and uploads are SEL-audited as `<channel>_mirror.upload_files` with reason
codes and counts only.

Per channel: **Feishu** uploads to an allow-listed DM (`open_id`) only, as its
renderer does for a `p2p` chat. **Webex** uploads to a 1:1 room only (an email
target, or a room Webex reports as `direct`), as its renderer does. **Telegram**
(`send_media_group`), **Discord** (`send_message_with_files`), **WeCom**
(`send_document`), **WhatsApp** (`send_image`, after the renderer's decode
screen), **Teams** (an inline PNG/JPEG attachment on a learned personal-chat
route) and **Slack** (`slack.files.upload_outbound_files`, under
`slack.files.UPLOAD_LIMITS`) upload wherever their renderer would.
**iMessage** has no picture send (`files_outbound=False`), and **Weixin**'s
transport answers no `outbound_image_limits` (its pictures go out from the
renderer only), so their mirror names every picture.

Both user-message echoes (Slack's `> *Sent from Kiro Crew:*` quote and the plain
channel-neutral `Sent from Kiro Crew:` line, one `MIRROR_ECHO_LABEL`) send
no bytes: a pasted `![image](<path>)` and an `[attached_file N] <path>` marker
become `Image: <name>` / `File: <name>` (`_mirror_echo_text`, reading the turn's own
`meta.files`), because the dashboard uploads store is not a root any channel
upload admits.

**Known asymmetry / future work.** Slack already runs the unified one-session
model; the other transports run two sessions bridged by the mirror. Folding the
dashboard channel tab into the channel session (as Slack does) would remove the
second sid and the live render-duplication it can cause, at the cost of a
dashboard-turn-loop refactor.

## Session Lifecycle at Startup

```
start_pool()
  ├── session_map.prune()
  ├── _stamp_privacy_headers_for_startup()
  ├── _ensure_background()        → BACKGROUND_KEY session (persistent)
  ├── _fill_warm_pool()           → warm pool queue (instant assignment)
  └── _pool_health_loop()         (task)
```

`start_pool(blocking=False)` runs the same sequence in one background task.

### Requests naming a tab the startup restore still owes

After a restart a saved tab has no slot until the startup restore has built it. A
request naming one must not answer "no such chat" (the page drops the row on a 404), and
must not mint a fresh slot under the saved key, which would lose the tab's saved state
(its agent binding). It waits for the tab instead: `dashboard/owed_tabs.py` puts the tab
at the front of the restore, past the restore budget too (`ask`), holds the request until
the restore is done with it (`wait_for_tab`), and the request then runs normally on the
built chat, so a close, a rename or a pin made on a row that is not back yet sticks. In a
staged start a page of a chat is answered as soon as that chat is back; every other request
first waits until the gateway takes its listener over
([slack-gateway](slack-gateway.md#the-staged-start)), and the times below count from there.

| Request | Waits at most | Where |
|---|---|---|
| `GET` / `HEAD` on `/api/chat/slots/{slot}/...` | `OPEN_WAIT_SECONDS`, 15 s (an agent's: 8 s) | `tab_waits.hold_routed` |
| `GET` / `HEAD` on any other route with `?slot=` (a WebSocket upgrade excepted), from the owner's dashboard | the same; none for a read that has an answer when the chat has no slot (`tab_waits.ANSWERED_WITHOUT_THE_CHAT`: the slash menu, an `@kb` search, the effort levels, the active MCP servers, pending guides and cards, usage by turn, the context trace, the prompt as sent) | the same |
| any other method on `/api/chat/slots/{slot}/...` | `CHANGE_WAIT_SECONDS`, 8 s, in the chat's line | the same |
| a chat named in the query or behind a Bot: `/api/chat/threads*`, `GET /api/project/git/repos`, the file, diff and Git routes for a chat that may run on a remote environment (`remote_chat_guard`, the owner's requests, with the developer flag on), `/api/browser/live/{session}/recordings*`, a Bot's `greet` and `fresh-start` | the same two bounds | `tab_waits.hold_for_chat`, in the handler, after its own checks on the caller |
| a change naming its chat in the body: `POST /api/chat/mode` with a `slot`, a thread reply, an auto-nudge or a monitor, a cron job's target session, a workflow run's chat, Stop all on a messaging conversation, "allow this host", `POST /api/instances/{id}/send-session`, a new chat's parent and the chat it takes its project from | 8 s for all the chats it names, in each chat's line | the handler, the same way or through `slot_ownership.hold_for_chats` |
| `resume-all` with names | 8 s | `tab_waits.hold_for_chats` |
| `/api/slash-commands`, `/api/knowledge/search-for-context` and a terminal opened for a chat | the same as for a chat in the path, then the answer they give without the chat | `tab_waits.hold_for_chat` |
| `POST /api/chat`, `POST /api/chat/slots`, `/v1/chat/completions` naming a chat | `SEND_WAIT_SECONDS`, 6 s, in the chat's line | `DashboardState.session_still_loading`; `/v1/chat/completions`: `tab_waits.wait_for_chat` |
| an app that names its own chat by a name that holds a credential (a send, a create, `ctx.chat_slots.open`, `acquire_worker_slot`) | 8 s, then the same `ChatStillLoading`; a chat that is not the app's is missing at once | `chat_names.usable` |
| an import retried with its `import_key` | 8 s, then the name the record holds | `session_transfer_install._answer_recorded_import` |
| what acts on every chat it finds, or decides from all of them what to remove: the bulk model, cleanup and follow-default writes, `POST /api/chat/folders/cleanup`, deleting a folder, a tag or a Bot, changing a Bot (its approval mode alone waits for the Bot's thread and for the kept modes only), a connection's disconnect, "Delete all" and its count, the crew panel's routes, an approval mode that lets every chat run more, `resume-all` without names | 8 s, for the whole restore (`wait_for_all`) | `tab_waits.EVERY_CHAT_ROUTES`, or the handler through `hold_for_every_chat` |
| session control, the work ledger, the crew board, session reads across crews, the desktop agent's session tools (`/api/desktop-agent-sessions/`) | the same | `tab_waits.EVERY_CHAT_FAMILIES` |
| `GET /api/chat/slots` | an agent: the same, 8 s. A person's or an app's client: until the restore is over, however long that takes ("The session list and the clients out there" below). None for a person's `?partial=1`, which only our own page sends (`chatSlots()`): it keeps the rows it has, and the socket brings the others | `tab_waits` |
| `GET /v1/crew/chats` | 8 s, then `503 instance_unavailable` with `Retry-After` | `tab_waits.crew_api_hold` |
| a chat's id on the Crew API: its items, its stream, its events, a rename or a change of its language model, a message and the retry of one, the list, delete and run of its waiting messages | none for a chat that is open, so the id a create just answered works at once; any other id could be a saved chat that is not back, so it waits for all of them as the list does | `tab_waits.crew_api_find` |
| `POST /api/chat/manual-order` and the pinned order | never: they store keys, and a key that may still come (`owed_tabs.may_come`) is stored like a live one | `chat_manual_order.py`, `chat_folders.py` |

`POST /api/chat/all-chats-mode` waits for no chat ("An All chats press never waits for the
startup restore"). A handler calls a helper after it has admitted the caller and before it
looks at a slot. **A new handler that takes a slot key outside the path, or loops over
`state._slots` to change what it finds, does the same**: a chat brought back after it ran
keeps what the request took away.

Every other agent route waits for nothing. 8 s is below the 10 s after which an agent's
tools give up on a read (`mcp_core_parts/gateway._get`), so an agent is told that the
sessions are still loading instead of a timeout.

**The session list and the clients out there.** `GET /api/chat/slots` is read by programs that
are not in this repository: apps, scripts, the published Python client of an earlier version, a
connected computer that was not updated. To them `/api/ready` has always meant that every chat
is back. They cannot learn a new code, and nothing in a short list says that it is short, so
the gateway sends them neither: the request is held until the restore is over (`wait_for_all`
with no limit) and gets the whole list. Only the client's own time limit ends that wait, and
the known ones are longer than a restore. A restore takes 1 to 7 s with 1,000 chats and about
15 s with 2,500 on Windows with a virus scanner, 15 s more for a file that gives no answer, and
60 s more for one that answers and then stops half-way. The Python client waits 30 s and asks
four times, a connected computer 120 s, our own command line 300 s; a browser and `curl` have no
limit. A script's `ctx` waits 60 s, so only a run started by hand beside a file that stops
half-way can miss the list. The restore itself always ends: each file, the fold and each pass
has a limit (history.md "No file can hold the restore"). When it stops or fails, the list is
refused like any other request, and the gateway ends too.

- **One builder per saved chat.** Whatever else puts a chat under a saved name waits for
  the restore first (`until_not_owed`) and then finds its slot: a reopen from the
  transcript (`rehydrate_slot_from_history_async`, so a click on a Bot, a message from an
  app panel, `send_message` to the origin chat, a check-in and a wake), a resume from Older
  Sessions, a cron job's tab, a job's result opened as a chat, a workflow's result, an app's
  worker slot and `ctx.chat_slots`. Behind them `get_or_create_slot` refuses a named create
  on an owed key (`refuses_create`), and on any name before the registry has been read; only
  the restore itself passes, inside `owed_tabs.building`. A tab the restore has built and
  somebody closed since is owed to nobody: Undo, Older Sessions and a job's result open it
  again at once, while the other chats still come back. The refusal is
  `ChatStillLoading`, a `ValueError`; on any HTTP route the checkpoint middleware turns it
  into `409 session_loading`.
- **The answer.** A wait that runs out is `409 session_loading` with `Retry-After`
  (`tab_waits.ASK_AGAIN`, as on the Crew API's 503) and the text "Session is still
  loading"; for a request that needs every chat, "Sessions are still loading. Try again in
  a few seconds.": nothing was done, and the client asks again. So is a tab whose
  transcript could not be read, at once, until the restore ends. After that a request
  naming such a tab reads it again (`_read_again`, one read however many ask), so a file
  that was slow or locked at the start opens on the next click, and a send never starts a
  new chat over it. Until then the chat is open: "Delete all", its count and its check of
  each row leave its transcript alone (`unread_transcripts`), while Older Sessions still
  lists it, because that row is where a person opens it. Once somebody has opened and closed
  it, it is a closed chat like any other (`let_go`). A tab the restore finds closed or
  gone goes on to the handler, which answers its usual 404. A send's bound is below the
  dashboard's `SEND_ABORT_MS`, so the answer reaches the client before it gives up.
- **One line per chat.** The changes and messages waiting for one chat form one line
  (`owed_tabs.wait_in_line`) that ends when its first has waited long enough: all of them
  are refused together, so the second message never runs while the first, refused, is
  still to be asked again. Reads stay out of it.
- **Stop.** `POST /api/chat/slots/{slot}/stop` drops what the line would start a turn
  with (`owed_tabs.stop`: messages, continue, edit and resend, regenerate, rewind) at the
  moment it is pressed. Those are answered `409 stopped_before_start`, also when the line's
  time runs out. No client asks that again, as it does `session_loading`: the turn would
  start after the Stop. The dashboard puts the text back in the composer with the reason,
  as for any other refusal. What was asked after the Stop is not touched. A message that was
  answered `session_loading` and is not asked again yet stands in no line: a Stop from
  another client in that pause does not reach it, and it starts its turn. A connection that
  merely goes away drops nothing: a reload in the middle of the wait must not lose the
  message.
- **"No slot" means "closed" only once the restore has ended** (`owed_tabs.over`). Until
  then `slot_exists` is True for every name, so a worker that is not back yet has not
  ended, and `live_slot_count` counts the chats still coming (`coming_count`), so the
  limit of 500 gives one answer from the first second of a start to the last.
- **The owed set.** The open-tab snapshot is read right after the listener accepts
  (`boot_tabs.kick`, see history.md "The open tabs are read once per start"), and
  its keys are published right after that read, long before the restore starts:
  `restoring_open_slot_keys` holds them, `owed_slot_keys_known` is set, and the
  new-chat number moves past every one of them. Until that read any key may be a saved
  tab, so a request naming one with no live slot waits for it too, inside the same bound.
  A new chat sends no name and never waits. Boot reads nothing extra from disk for this.
- **The registry follows the person's chats.** The periodic flush writes `open_slots.json`
  after it has saved every chat, so for five seconds and more the registry misses a chat the
  person has just started, and still names one the person has just closed. With the Runtime
  Fabric on, the same write also runs, off the loop, when a turn starts in a person's chat
  that the registry does not name and when a person's chat is closed (`open_tabs_fabric.py`).
  So a new chat whose gateway dies in its first seconds is back like any other tab, with the
  card for its cut turn, and a chat closed just before stays away, although its own line says
  closed only once its turn has ended and the chat is saved. One that is pinned or in a folder
  comes back all the same, and so does any recent one with `restore_sessions` on: that pass
  reads the chat's own line. The turn does not wait for the write, so a gateway that dies
  before the write has ended leaves the registry as it was. Such a write adds no tab that is
  not a person's chat: a worker's, an app's, a cron job's and one the desktop panel made join
  with the flush, because a start runs a listed worker that has open work by itself. Pinned by
  `test/test_open_tabs_at_once_fabric.py` and, with a gateway that is killed,
  `test/integration/test_chat_back_after_kill_fabric.py`.
- **Chats the registry does not list.** A chat filed or pinned while it was in Older
  Sessions is open at the next start, and no registry names it. The recent-sessions pass
  owes every one it will build from the moment it has chosen them (`name_unlisted`), and
  takes one somebody asked for first. A request that names a key the registry does not
  list before that costs one read of that chat's first line, bounded by
  `_LINE_WAIT_SECONDS`: when the pass's own rule (`recent_candidates.recent_session_wanted`) takes
  the chat, it is owed from then on and the open-tab pass builds it next. Any other key, a
  closed chat, an older session or a name nothing is saved under, does not wait.
- **Asked for during the start's passes.** The restore builds the chats on screen, then
  waits for the start's own passes (history.md "What the restore builds, and in which
  order"). A tab asked for in that time is built at once (`next_ask`, `take_asked`), unless
  it is a Bot's or a channel's, which the passes can still change: that one is first after
  them.
- **The driver.** `restore_open_slots_async` tells the waiters how each tab ended
  (`settle`), after `on_restored`, so the chat they find has its kept approval mode back.
  A tab the restore budget left out is answered once every open tab has had its turn, since
  someone can ask for it until then. `_restore_dashboard_sessions` clears the owed set
  after the recent-sessions pass (which can also rebuild an owed tab), and `end` answers
  whoever still waits. A snapshot read that ends after that publishes nothing.
- **A restore that stops or fails** has not found out which chats are closed, so it says
  none of the things a completed one says. An error in either pass runs both again after
  1 s and after 5 s (`RETRY_PAUSES_S`); a chat that has its slot is not built twice. The
  third error, or a cancel, ends in `abort` instead of `end`: every waiter, and everyone
  who asks for the rest of the process's life, is told `session_loading`; the unbuilt tabs
  stay owed and join `unrestored_slot_keys`; `slotsPartial`, `startup_tabs_rebuilt` and
  the restart notes stay as they were. The gateway then stops with exit status 1
  (slack-gateway.md "Ready, and the one barrier behind it").
- **Authorization first.** The wait comes after `slot_route_denial`, so only the owner,
  an admitted teammate or an internal caller the checkpoint let through is held. An app is
  judged before the wait, on the first line of the chat it names: its own chat is waited
  for, and any other name, saved or not, goes on at once to the uniform `slot_not_found`,
  so neither the answer nor its speed tells a saved tab from no tab
  (`tab_waits.wait_for_chat`). A Bot's own tools reach the folder, tag, pin and board
  routes of a chat (`MEMBER_CHAT_PRINCIPAL_KEY`) and may touch only the chats the Bot made,
  which the handler judges on the slot. They wait for every chat whatever name they give,
  and after the start for none, so they cannot tell a saved chat of somebody else from no
  chat either. A read by `?slot=` is on a route this checkpoint does not decide, so it is
  held there only for the owner's dashboard (`is_owner_dashboard_request`); any other
  caller waits where the handler asks for it, after the handler's own check. On a send or a
  create an app that may not
  claim the tab's transcript gets that 404 before any wait. On `/v1/chat/completions` an
  app waits only for its own chat too, and gets one 403 for every other name, saved or not,
  since it can never mint a slot there.
- **Focus.** A `slot_focused` frame asks for its tab the same way, whether or not the
  restore has started (`slot_retention.note_foreground`). `_handle_slot_focused` finds no
  slot then, so the socket runs it once more when the tab is built, if that tab is still
  the one it shows (`owed_tabs.when_built`); its limits are unchanged, and a frame that
  skips the wait of a built tab skips it here too, whichever of that tab's frames it was. The
  same moment starts the tab's skill read and the replay of its finished sub-agents, and a
  Bot thread's welcome (`warm_task_brief`) waits for its own.
- **A worker somebody opens** follows its creator's approval mode, which the restore hands
  down after the last chat. So the creator of an asked-for worker is built next, and
  `early_posture.follow_creator` gives the worker what it then holds: by the same walk
  (`approval_inheritance`), to that worker and the chats between, and only while no chat
  still to come could be on its session.
- **A workflow's result** is delivered once: a run that the restart ended is announced by the
  gateway that loads it, and never again. So it waits for its chat as long as the restore takes
  (`until_settled`), and one the restore could not read is read again after that. With no chat
  then, the run's own tab shows it. A gateway that stops first leaves a warning that names the
  run.
- **A worker's report.** A worker whose turn ends before its Bot's thread is back has its
  report taken then and recorded once the thread is there
  (`mate_thread_wakes._report_to_creator`).
- **The client.** `session_loading` says that the chat exists and that the request
  did nothing, so the dashboard asks again (`website/src/api/sessionLoading.ts`):
  half a second later, then at doubling pauses of at most 4 s, for up to
  `SESSION_LOADING_WAIT_MS` (60 s). `sendTurn` repeats the same payload with the same
  `sendId`, each try under its own abort deadline, so the message arrives once and
  its bubble stays pending meanwhile. A Stop during a pause ends the send as one that
  never left. A question asked in a chat's Side Chat is asked again like a message, in a line
  of its own, and the panel shows it as pending until its answer or the panel's Stop. A typed `/side` opens nothing in a chat that
  is still loading: the composer says so after one try and keeps the command. A change to a
  chat (a pin, a rename, a close, a model) is asked again the same way by the transport under
  every call (`sendWhileSessionLoads` in `jfetch`), and fails as any refused change does once
  the wait is used up; a pin that failed says so.
  An answer to a tool approval, Approve for me and an approval mode are never asked again
  for the person: they press again. Where the address does not say what it carries, as with
  a Bot's mode from its Profile (`PUT /api/agents/{name}`), the caller says so
  (`askedOnce`). **What was asked of one chat arrives in the order it
  was asked** (`askInTurn`): from the first refusal on, a later message or change to that
  chat waits until every earlier one has settled. When the wait is used up, the
  refused-send path puts the text back in the composer and shows the server's reason.
  **The transport asks every read again too**, each by itself: a page of a chat
  (`api.chatSlotDetail`: an open, a refresh, a split pane, a hover card), what a panel reads
  of it (`/api/chat/slots/{slot}/...`, `?slot=`) and what needs all the chats. So a click on
  a chat that is still loading keeps its row and its skeleton until the text lands; after
  the wait it is an open that failed, never a chat that is gone: only a `404` takes a row
  off the list. The asking ends with the reader: a query hands its `signal` to its read, so a
  chat somebody left takes no place in the read line (`api/readGate.ts`) from the page they
  are on. An open that another one replaces ends the same way (`openRead` in
  `store/chat/slotSwitch.ts`), so a chat that is back opens at once however many clicked
  before it are not. One read is asked once, the count of the workers a close would take:
  the close prompt can say that it is not known. An app's embedded chat asks again on its
  own poll; an app's other requests, and the pet windows, which use the browser's `fetch`,
  get the refusal. `whileSessionLoads` asks again for a `POST` whose address names no chat
  (a Bot's thread, greeting and fresh start, a job's result opened as a chat, the folder
  cleanup), which the transport cannot put in a chat's line. The "Resume N sessions" row
  counts nothing until the restore is over. The command line
  (`cli_chat_headless.GatewayClient`, for `kirocrew resume` and `kirocrew chat --headless`) and
  a cron script's `ctx` (`ScriptContext._exchange`) ask again for up to 60 s.

A wait costs one future per tab, shared by every request naming it. A caller that times
out or goes away never stops the build.

Pinned by `test/test_owed_tabs.py`, `test/test_owed_tabs_handlers.py`,
`test/test_tab_waits.py`, `test/test_one_builder_per_chat.py`,
`test/test_chat_send_session_loading.py`, `test/test_boot_tabs.py`,
`test/test_restore_stops_or_fails.py` and `test/test_slot_list_rebuild.py`, and on the page
by `website/src/api/sessionLoading.test.ts`, `website/src/api/sessionLoadingWrites.test.ts`,
`website/src/test/sendTurn.sessionLoading.test.ts`,
`website/src/test/sendTurn.sideConversation.test.ts` and
`website/src/test/chatReadSignal.test.tsx`.

## Removing a session from the registry: record the end

**Every path that removes an entry from `_sessions` must report that removal to
`metrics/sessions.py`** — with `await record_session_ended(key, end_reason=...)` for
a session that lived, `await record_sessions_ended(keys, end_reason=...)` for a path
that drains many at once, or `await discard_session_start(key)` for a registration
being rolled back before it ever became one. All three are coroutines: the
breadcrumb unlink is a filesystem syscall and must not run on the event loop, where
a slow or network-backed data home would park every gateway task behind one closing
session. This is a correctness requirement on lifecycle code, not a telemetry
nicety, and it is documented here rather than only in the metrics module because the
people who can break it are editing this subsystem.

The reason it matters more than a missing sample: a session start writes a
breadcrumb file that survives process death, which is what lets a session killed
with its gateway be counted at all. A removal that reports nothing leaves that
breadcrumb behind, and the next boot reads a surviving breadcrumb as a crash. So
an unrecorded removal does not lose a data point — it **fabricates a crash that
never happened**, inside the one population the instrument exists to expose.

Practical rules when you add or change a removal path:

- Report it while you still hold the session registry lock, in the same tick as the
  `pop` / `del` / `clear`. The call's own pop and histogram record happen before its
  single suspension point, and holding the lock across that point is what keeps a
  racing cold start from registering a successor under the same key and having its
  record consumed by the predecessor's teardown. Reporting AFTER the path's other
  awaits is the bug this rule exists to prevent.
- Drain many keys with ONE `record_sessions_ended` call, never a loop of
  `record_session_ended` awaits. A per-key await puts a cancellation point between
  two keys, so every key after it is popped but unrecorded — and on `close_all`,
  which a cancellation reaches by design, that fabricates a crash per remaining
  session.
- Keep your MANDATORY post-pop cleanup reachable. All three recording coroutines
  absorb a cancellation at their crumb hop for exactly this reason, so the call
  itself will not abort you — but the rule that makes that safe is yours to hold:
  once you have popped the registry you are past the point of no return, so the
  session-map mutation that finishes the teardown (`destroy`'s `delete`,
  `discard_conversation`'s and `reset`'s `clear_sid`) must not sit behind a
  suspension point that can be skipped. Put it in a `finally` that covers every
  await after the pop, and never add a bare `await` between the pop and it.
- Give it its own `end_reason` if it is genuinely a different event. The enum is
  closed and lives in `metrics/sessions.py`; reusing a label merges two
  populations, and a metric is not a good reason to grow a lifecycle signature.
- A registration cancelled mid-flight is NOT an end. Use `discard_session_start`,
  which consumes the breadcrumb without emitting a lifetime.

`test/metrics/test_session_duration.py::TestEveryRegistryRemovalRecordsAnEnd`
enforces this. It is fail-closed and discovers its own scope: an AST walk over
every module under `src/kiro_crew` that mentions `_sessions`, recognising the
`pop`, `del` and `clear` spellings, so a new removal path anywhere fails the gate
the day it lands rather than waiting to be added to a list. A container that
merely shares the attribute name can be exempted with a stated reason, and the
exemption self-voids if that module ever starts writing breadcrumbs.

**`reset` keeps the popped session readable for exactly the life of its teardown.**
The pop happens under the registry lock before the awaits that can hang (the end
record, the unlink, the child probes, the provider shutdown), so from the pop to
the end of the teardown the live map does not name the process the teardown holds.
A reader that must still reach that process — the cron reaper, when a run's OWN
`finally` reset popped the session and then hung, the ordinary shape of a run that
hangs in its teardown — reads `SessionManager.tearing_down(key)`. The facade opens
a `_TeardownScope` around every `reset`; `SessionLifecycleService.reset` records
the popped session into it in the same lock hold as the pop, and the scope's exit
releases the entry however the call ends (return, a deferred shutdown error, a
cancellation landing on the hung shutdown). Every teardown in flight under the
key is retained, in pop order (`tearing_down(key)` returns the list): a cold start
can register a successor while the first teardown hangs, and that successor's own
reset can pop it and hang as well -- a reader ending the key must reach BOTH
processes, and a table that kept the first popper alone hid the hung successor
behind a record that said `reaped`. Each entry is a `TornDown` record: the popped
session AND the `ProcessHandle` read off it in the pop's own lock hold
(`process_identity.process_handle_of`), never re-read — the teardown's own awaits
clear the ACP client's recorded pid after a kill it could not confirm, with the
process still standing, so a reader that re-read the retained session found no pid
and named no process while it lived; the reader kills on the entry's `handle`. Each
scope removes exactly the entry it
recorded, by the session's identity, when its own teardown ends. Bounded by construction: an
entry lives exactly as long as the reset coroutine that recorded it, which already
holds that session, so the table adds a reference per teardown in flight and never
a lifetime. A caller that must know exactly which session ITS reset popped opens the scope itself (`SessionManager.teardown_scope(on_pop=...)`, passed to `reset` as `scope`): `on_pop` runs in the same lock hold as the pop, handed that session -- how the cron reaper takes the handle of the process a timed-out reset holds. A `SessionLifecycleService.reset` called without a scope records
nothing; the facade is the caller that opens one. `test_session_ending_verbs.py::
TestResetRetainsTheTornDownSession` pins the entry's life; the cron module spec
records what the reaper does with it.

**A key whose run is being ended admits nothing -- and drops nothing: the per-key
ending fence.** `SessionManager.ending_key(key)` is a context manager, the per-key
sibling of the manager-wide `_closing` check, held by a caller that is ending a
run (the cron reaper, `cancel()`, and the sub-agent manager's force reap -- a
deadline, a startup stall, a dashboard Stop -- through
`process_identity.ending_fence`, the one entry both supervisors use) from before its reset-then-kill passes until the
run's terminal record and audit are written: a caller held at the door wakes to a
key whose run is RECORDED, never to one that is neither being ended nor recorded
(runtime and durable state agreeing; a registration after the passes is a new life
under the key, not the run's process, and it follows the record). `ending_key(key,
refuse_sends=<code>)` is the same fence, and while it holds it also answers
`SessionManager.send_refusal(key)` with that code (`SessionRegistryState.send_refusals`,
dropped by `end_ending`), which the dashboard send route reads to refuse a person's send
before it reserves the slot. The chat-launch resume (`dashboard/app_chat_launch_resume`,
app-kit-platform §44) holds it so, with `resume_in_progress`, on a newborn chat's key,
which has no run whose ending could hold it, from the chat's mint until the create that
made it stands or has withdrawn it: a send in between is a named 409, and a first message
or an eager or focus start held at the door wakes to a key whose seed is on disk and
kept, or gone, never to one only memory holds. It raises
synchronously on entry (`SessionAllocationService.begin_ending`, before the
holder's first await) and lifts however the block ends (`end_ending`). While it
is up, a claim or a cold start under the key is HELD at the front door of
`get_or_create`: the call takes no reservation, waits outside the registry lock
for the fence's lift event (`SessionRegistryState.ending_lifted`, set by
`end_ending`; `wait_for_ending_fence`) and then proceeds -- so a sub-agent
completion that races the reap of its parent's run is delivered into the session
that follows the record, never into the run
being ended and never dropped. The wait is bounded by `ENDING_FENCE_WAIT_SECS`
(180 s: an independent caller-refusal bound, not a multiple of the fence's length
-- a reset cancelled at its timeout still finishes its cleanup inside the pass, so
no duration is derived from the passes -- fixed well inside the 1200 s the
completion path allows its whole delivery); a fence still up
at that point is a holder stuck past its bounds, and the caller is refused with
`SessionEndingError` so the defect surfaces rather than hanging every caller of
the key. The front door is not the whole rule: `get_or_create` takes its
allocation reservation and then awaits `provider.start()` BEFORE publishing into
the map, so a cold start caught inside `start()` when the fence goes up has
published nothing the holder's passes could see. `begin_ending` therefore
INVALIDATES every reservation in flight under the key at that moment
(`SessionRegistryState.invalidated_reservations`, keyed by the reservation token
`get_or_create` threads into `_get_or_create_impl`): the body's doors -- the
claim of a live session, that claim again once its wait on the busy turn's
permit ends (`_reacquire_and_validate`, under the lock, before the session is
handed back: the wait can outlast a fence rising, and the turn's ordinary
release would otherwise hand the permit to the waiter before the holder's reset
pops the session), the cold start before it spawns, the registration after
`provider.start()` -- refuse that call (`_refuse_if_ending`; the reacquire door
releases the permit it just took), the provider it
started is hard-killed by the same `except BaseException` path a closing manager
uses, and `get_or_create` then removes the reservation, waits for the lift and
allocates again, so the held request lands with a fresh provider; the
invalidation lives exactly as long as the reservation (dropped in
`_remove_reservation_now`). A reservation taken after the fence lifts is a new
life under the key and is not invalidated. A reservation is not yet a process:
`SessionRegistryState.spawning_reservations` marks a reservation from the
pre-spawn fence check (the spawn door) -- or from a warm-pool claim, which owns a
live process from the claim on -- until registration (published, or a won
race -- cleared in the same lock hold, with no await between), and
`SessionManager._spawn_in_flight(key)` (`spawn_in_flight`, a reason phrase or
None) is the read the holder makes after its passes to name a start it did not
itself answer -- a cold start inside `provider.start()`, refused and hard-killed
when it returns. A start that returns DURING the passes is refused at once and its
reservation removed, so it leaves a receipt instead
(`SessionRegistryState.refused_spawns`, written by `_remove_reservation_now` while
the key's fence is up, cleared by `end_ending`): the hard kill the refusal
dispatched runs off the loop with no outcome read back, so the holder names it
too ("refused at registration during the ending ... an outcome this record does
not confirm") rather than recording `reaped` over a process the cleanup had
erased every trace of; a refusal after the lift leaves no receipt, since the
record it could inform is already written. A claim waiting on the live session's
turn semaphore, or a cold start still ahead of its spawn door, holds a reservation
but is NOT named: it started nothing, is woken or held, and lands after the record
(naming it recorded a kill failure over a clean reap). A caller held at the front
door holds no reservation at all. `open_task_session`, the other
publication door, is refused at its entry while the fence is up rather than held:
it reserves the key only around its create (so `has_allocation_reservation` and
`session_keys()` see the window) but is never refused at registration and has no
hard-kill path on the shared runtime, so
a per-step create already in flight is what the ending caller's post-pass read of
the key remains the net for. Additive to the allocation-boundary predecessor
capture: new state fields, new methods, and door checks as separate statements.
`test_session_get_or_create.py::TestTheEndingFenceAdmitsNothingUnderTheKey` pins the held front
door (cold start and claim), the in-flight invalidation with the hard kill and the
re-allocation (fence up when the start returns, and lifted before), the pre-start
variant, the spawn read (a start inside `start()` is a spawn in flight; a claim
waiting on the turn and a reservation ahead of its spawn door are not), the wait
bound, the lift, and the task-session door; the cron module spec records what
the reaper does with the fence, including holding it through the record.

## Security: PreToolUse Command Enforcement

Command denial is enforced by Kiro Crew's bundled `hooks.py` `PreToolUse` gate,
not by injecting `deniedCommands` into kiro agent specs. Agent config generation
keeps the bundled security hooks as the immutable base, merges user hooks after
them, and strips retired `deniedCommands` / `autoAllowReadonly` fields left by an
older installation. Session startup and periodic cleanup do not rewrite agent
configs.

## Orphaned MCP Server Cleanup

`_cleanup_orphaned_mcp_servers()` kills MCP server processes that survived
session teardown.  kiro-cli-chat spawns MCP servers (kiro_crew mcp-core/cron,
the internal MCP server, slack-mcp) in separate process groups.  When a
session dies, `killpg` only reaches the kiro-cli process group — MCP servers
in other groups get reparented to init and leak memory.

**Tracking**: both transports snapshot their descendant PIDs and persist
them to `kiro_pids.txt` as `child_pid:parent_pid[:start-id]` entries —
`AcpClient` appends them with `_track_child_pids(pids, parent_pid=<root pid>)`,
`AcpRuntime` rewrites its root's whole block with `_replace_child_pids` (see
below); the third field is the
child's process-start identity (`_pid_start_token`, colon-free, in-process
and non-blocking on every platform) as the snapshot captured it, never read
again at write time (`_recorded_start_token`).  A descendant whose start id the
snapshot could not read had exited before the capture, and neither transport
records it (`_identified_children` in the `AcpClient` snapshots, the
`guarded_tree_pass` confirm elsewhere): a row without the field gives the sweep
nothing to tell a process that reused the number by.  On Windows both transports' passes walk
`platform_compat.attributed_descendants(<root>, <the root's spawn start id>)`,
which attributes every parent-child edge by creation order, so a row there is
`child:root:<creation FILETIME>` for each attributable descendant, however deep.
`AcpClient`'s three record paths (the early record at spawn, the snapshot in
`ensure_ready()` and the pre-teardown refresh) all run its guarded add-only
`refresh_process_tree()` pass there, with no settle wait or retry.  `AcpClient`
snapshots in `ensure_ready()`.  `AcpRuntime` snapshots in
`_snapshot_descendants()`, called repeatedly for a reason the one-shot client
scan does not face: the runtime's registered PID is the sandbox launcher, and
the tree under it is `launcher -> agent -> agent chat process -> MCP servers`,
so the scan runs when the initialize handshake proves the agent came up (and
once more, off the spawn's own path, when that scan saw no descendant) and
then after every `_finish_create_session()` and `load_session()`,
because each session start — fresh or resumed — forks another agent process
and re-initializes MCP servers the earlier scan could not have seen. None of
those starts waits for its pass: each runs as a task beside the start
(`_record_tree_in_background`), and every kill waits for the passes still
running before it signals or takes a handle (`wait_tree_recorded`, see
[acp-client](acp-client.md) § The runtime tracks its descendants). The same
guarded pass also runs at the END of every prompt turn, through
`process_identity.record_live_children_after_turn()` in both providers' stream
`finally` (on the kiro-backend shared runtime it starts the pass as a task, so
the turn's end does not wait for it), so a child a turn forks is recorded while the leader is verified
alive and is on the handle a later teardown takes even when the leader exits on
its own before teardown, together with the leader's group id verified at that
same point (see [acp-client](acp-client.md) § Pre-teardown tree
refresh).

Nothing announces a descendant's exit: they are the gateway's
GRANDchildren, so there is no `SIGCHLD` to catch and no wait to reap (the
gateway does not set `PR_SET_CHILD_SUBREAPER`).  Looking is the only way to
learn, so each pass re-enumerates the tree and writes the whole answer through
`_replace_child_pids(records, parent_pid=<root>, drop=<gone>)` — one lock, one
atomic rewrite, a `bool` back.

One rule governs every field-3 write, and the reason is asymmetric harm.  A
token that is stale costs a MISSED reap: the sweep compares live against
recorded, sees them differ, and prunes the line without killing — a leak, and
the sweep still reports it.  A token that names the wrong process costs a WRONG
KILL: live and recorded agree (both the stranger's), the recycle guard does not
fire, and `_cleanup_orphaned_mcp_servers` signals a process that merely reused
the number.  So when identity is in doubt the answer is always "do not record",
never "record whatever holds the number now":

> **An identity may be written only if it was captured while that pid was
> confirmed to be ours.**

Everything else follows from it:

- **The writer never reads a live identity.**  `_replace_child_pids` persists
  `_recorded_start_token` of the mapping's value — the token its caller
  captured — and calls no reader of its own.  An append-based writer had no
  such hazard because it never refreshed field 3 at all.
- **A pid in the tree is confirmed by a second walk before its fresh identity
  is kept.**  One released between the enumeration and the capture can be held
  by an unrelated process when its identity is read; absent from the second
  walk it is not a descendant of this root, and it is dropped.  The window is
  not closed — crossing it now needs a pid to become a stranger and then become
  our descendant again.
- **A pid outside the tree is kept by IDENTITY, not liveness.**
  `_escapee_is_still_ours` compares its live start id against the recorded one.
  Liveness alone is the kill-a-stranger case: a descendant that exited and had
  its number taken reads as alive.  A match keeps the child that left the
  process group, whose record is the only handle anything has on it; a mismatch,
  an unreadable identity and an exit are all "not ours" and drop the line.
- **The root is bracketed too.**  `_root_identity_holds` compares the runtime's
  own pid against the start id recorded at spawn, before the first walk and
  again before the write, because a walk from a recycled root enumerates a
  stranger's whole tree.  No recorded identity means nothing is recorded.
- **Only the caller's own children are rewritten.**  A line is removed when its
  child pid is named in `records` or in `drop`, never merely for sitting under
  this `parent_pid`: a root pid is reused like any other, and a descendant that
  outlived an earlier runtime holding this number is still tracked under it.
- **One pass at a time per runtime.**  Each pass rewrites the block from what it
  read, so two overlapping passes let the older read win and drop the newer
  descendants; sessions start concurrently on a shared runtime, so the pass is
  serialized on a per-runtime lock.
- **The file is written before the in-memory record.**  A `False` publishes
  nothing, so the record never claims a line the file does not carry, and the
  next pass retries.
- **A failure never raises, a cancellation always does.**  Losing a snapshot
  must not fail a live session, so every `Exception` is logged at WARNING and
  swallowed.  A `CancelledError` is not a failure and reaches the caller's
  cleanup guard, which kills the half-built runtime or terminates the session
  it owns.

On clean shutdown each transport prunes entries by the DESCENDANT's own
liveness, never by the root's fate: `AcpClient._reset_state()` and
`AcpRuntime._kill_inner()` (through `_prune_dead_descendants`) untrack only the
children confirmed gone and log the survivors at WARNING.  A child that
escaped the group kill by calling `setsid` keeps its entry, because that entry
is the only handle the periodic sweep and the next startup cleanup have on it.

A root that is already gone when teardown runs is handled on the runtime path
by `AcpRuntime._signal_tree` → `_signal_orphaned_runtime_group`: the group id
is the root pid (a session leader), and the group's MEMBERS are signalled, each
re-verified by start id at the instant of the signal, under a pidfd where the
kernel opens one ([runtime-ownership](runtime-ownership.md)) — never the group number,
which can be handed to a fresh session leader at any moment.  A member counts
once `_marked_group_members` finds it carrying this spawn's
`KIROCREW_SPAWN_INSTANCE` (the per-spawn token on the root's environment, the
one thing a fresh runtime on a recycled root pid cannot share) together with
`KIROCREW_SPAWNED` and a runtime argv identity.  This is the tree the snapshot
cannot cover — a root that died before its first scan — and the tracked sweep
cannot either, since nothing was recorded.  Linux only; see
[acp-client](acp-client.md).

Every `/proc/<pid>/stat` and `status` read on these teardown, sweep and reclaim
paths is a BYTES read through `platform_compat` (`read_proc_stat`,
`read_proc_status_int`, `linux_pgroup_members`, `proc_child_map`,
`linux_session_snapshot`, `get_process_start_identity`), so a process whose name is not UTF-8 -- a
multibyte script name cut at the kernel's 15 bytes is enough -- is seen like any
other. That covers the root's exit check (`_pid_exited_but_unreaped`: a zombie
or a pid that is gone has exited, a present pid whose state cannot be read has
not), both group scans (`_pgroup_has_member_besides`, `_marked_group_members`,
which takes each member's start id from the same read that admitted it), the
session-leader check the orphan-work sweep and the reconciler ask
(`_linux_session_leader_alive`: only a leader that is gone or reads another
session, a kernel thread's session 0 included, counts as ended), the parent edges (`get_ppid`, `_is_our_descendant`,
`_pid_parent_and_token`, `_our_orphan_pids`), the child map, the reconciler's
process table, the ages (`_pid_age_seconds`, `_linux_pid_age`) and the RSS reads
the recycle ceilings judge by.

On the real `/proc`, `_pid_age_seconds` dates a pid's `starttime` against
`platform_compat.boottime_now()` (`CLOCK_BOOTTIME`), never `/proc/uptime`: a
procfs mounted with `subset=pid` has no `uptime` file, and an age that cannot be
read counts as too young, so the sweeps would reap nothing. Only a fixture
`proc_root` is dated against its own `uptime`. When an age still cannot be read,
one WARNING per process names it.

The two PID tracking files hold ASCII only, so a byte in one that is not UTF-8
is damage. Every read of them, `runtime_reconcile`'s row capture and retraction
included, goes through `_read_pid_file_text`, which decodes with
`errors="replace"`. The damaged field fails its parse and gets that reader's
malformed-entry rule, exactly as an ASCII-garbled one does (a damaged start-id
token reads as a mismatching identity, as an ASCII-garbled one does). The
tracked snapshot (`_read_tracked_agent_pids`) is incomplete only when a reapable
pid field fails its parse. There is no exception: a damaged gateway-pid field is
pruned and skipped exactly as an ASCII-garbled one is. No reader, including the
`cleanup_orphaned_sessions` boot sweep, lets a decode error escape.

On Windows another program can hold a tracking file or its `.lock` sidecar for a
moment, which refuses the open with `PermissionError`. Off the event loop both
opens wait that out inside the shared bounded budget (`retry_read_sharing_window`,
under half a second). A hold that outlasts it still raises, from the boot sweep too.

If the gateway crashes, the entries remain in the file for the next startup.

**Detection**: reads `kiro_pids.txt`, processes only `child:parent` lines
(bare PID lines are kiro-cli parents handled by `cleanup_orphaned_sessions()`).
If the child is alive but its parent PID is dead, the child is orphaned and
killed.  Two guards run first.  The start identity (entries carrying the
start-id field) is subtractive evidence: a live `_pid_start_token` that
differs from the recorded one proves the PID was recycled, and the stale
entry is pruned without killing.  A matching or unreadable token never
authorizes the kill by itself -- the tracking file is same-uid-writable, so
a forged line must not aim the sweep at an arbitrary process.  The kill also
needs the runtime ownership gate (`_kill_authorized`; a question the gate cannot
answer is a refusal) and a committed teardown barrier
(`teardown_barriers`), see [runtime-ownership](runtime-ownership.md).  Within
that, the candidate is chosen by the reparent heuristic: a genuine orphan reparented to
init (pid 1), or still showing the dead parent's PID (kill/reparent race),
is killed outright, while a PPid in the same-uid `systemd --user` subreaper
set -- the same accepted-parent set `_our_orphan_pids()` uses, computed by
the shared `_accepted_subreaper_pids()` -- additionally requires BOTH the
`KIROCREW_SPAWNED` environ marker AND positive runtime argv identity
(`_tracked_child_has_runtime_identity`: managed agent runtime, MCP
entrypoint, or marked launcher shape; unreadable argv fails closed), because
every manager-started user service holds the manager's PID as its PPid for
its whole life and the marker is tree-wide, inherited even by intentional
survivors.  Any other PPid means recycled: pruned without killing.

**Windows arm** (`session_pid_orphan_kill._end_windows_orphan_children`).  A
Windows child keeps its exited parent's pid and there is no reparenting, so
every Windows `child:parent` row is judged in one pass of its own, under the
same lock and after the same unretired-pin skip.  A dead child is pruned.  A live
child is ended only when all of these hold:

- the row carries a token, the child's live identity reads, and it equals the
  token (once the parent is gone, a different one prunes the row without a
  signal; a token-less row or an unreadable identity keeps the row and signals
  nothing, where the POSIX arm would fall through to a pid-addressed kill);
- its parent is gone: the parent pid is dead, or its live holder was created
  after the child (`created_after`), so it cannot be the child's ancestor;
- its live parent pid, from ONE `_windows_process_parent_map()` read taken only
  once such a row exists, is the row's parent, a process this pass ended, or a
  pid gone by the same test.  A live parent the pass does not end vetoes the
  kill, and an unreadable table keeps every row the pass would end.  That parent
  needs no row of its own: a Windows pid's parent never changes and the recorder
  writes only processes it reached through the tree, so an intermediate that
  exited, whose row is gone (the recorder drops an exited process, the sweep
  prunes a dead child), still links its descendants.  Rows are re-checked until
  a pass acts on none, so a parent is judged before the rows that depend on it.

The kill is `open_process_termination_handle(child, token)` (the creation
FILETIME compared on the handle), `terminate_process_handle`, then a bounded
wait on that same handle (`_WINDOWS_ORPHAN_EXIT_WAIT_SECS`) and a close; an
ended child's row is pruned.  A handle that does not open keeps the row unless
the child has meanwhile exited.  A root that is still alive is ended by the
session-row pass with `taskkill /T`; a recorded grandchild under an intermediate
that already exited is then ended at the first periodic tick, not at boot.

**Why not ancestor walk?** MCP servers are spawned in separate process groups
and immediately reparented to init (ppid=1) even while the session is alive.
Walking the process tree would always conclude they are orphaned.  Storing the
parent PID explicitly avoids this.

**Safety**:
- Zero false positives — only kills PIDs we tracked, only when the specific
  parent session that spawned them is confirmed dead
- Dead children are silently pruned from the file
- Bare PID lines (kiro-cli parents) are ignored by MCP cleanup

**Invocation**:
- **At startup**: `cleanup_orphaned_sessions()` calls it after PID-file cleanup; on
  Windows it runs first, before the session-row pass, so a tree it ended is gone
  when that pass judges the root's row (same order at force exit and shutdown)
- **Periodic**: every cleanup tick, alongside idle session expiry; the tick is
  `min(max(timeout_secs // 6, 60), MAX_TICK_INTERVAL_SECS)` seconds, or
  `MAX_TICK_INTERVAL_SECS` (300) when idle expiry is off
- **At shutdown**: `cleanup_orphaned_sessions()` on signal/exit

### Unreachable gatewayd reclamation

`mcp_gateway.gatewayd` daemons are their own session/process-group leaders
(`start_new_session=True`), so a launcher that dies without signalling one
(pytest teardown is the common case) leaves it resident forever — `killpg`
from the launcher's tree cannot reach it, and the marker-based orphan sweep
excludes gateway entrypoints (`_GATEWAY_MARKERS`) because a cmdline alone
cannot distinguish a live dev pod's daemon from a dead launcher's. Two layers
close the leak, both keyed on the one reachability signal that IS observable:
the daemon's `--socket` path. gatewayd creates that socket at bind, so once
the path is absent from disk no stub can ever connect again — the process is
provably unreachable regardless of who launched it.

- **Self-exit (primary, in-daemon)**: `mcp_gateway/daemon/sweepers.py::_socket_liveness_sweeper`
  stats its own socket path on the idle-sweep cadence, armed only after a
  successful bind. Three CONSECUTIVE `ENOENT` observations set `stop_event`,
  taking the same graceful drain as SIGTERM (backends drained and reaped).
  Any other stat failure (EACCES/EIO) is inconclusive and never counts.
  POSIX-only — a Windows named pipe has no directory entry to observe.
- **Sweep-side reap (defense in depth)**: `_is_sweepable_orphan_gatewayd` is
  a fourth positive-identity path in the untracked orphan sweep. It overrides
  the `_GATEWAY_MARKERS` exclusion only for a structural
  `-m kiro_crew.mcp_gateway.gatewayd` argv whose `--socket` path is gone
  (NUL-separated argv only — the space-joined `ps` fallback cannot delimit
  paths safely and fails closed, so the path is effectively Linux-only).
  `kiro_crew.cli` / `kiro_crew.__main__` stay unconditionally excluded. The
  kill is TERM-first (`_kill_orphan_gatewayd`) so the daemon drains its own
  pooled backends, escalating to `killpg` SIGKILL only after the daemon's full
  `TOTAL_SHUTDOWN_BUDGET_SECS` (shared with the supervisor's SIGTERM→SIGKILL
  grace, so a correctly-draining daemon is never killed mid-drain), with a
  cmdline re-verify guarding PID recycling. Same-uid + reparented-to-init
  candidacy, the age floor, and the kill budget all still apply.

### session_pid sidecar contract (`session_pid_sig.py`)

The gateway maps its direct child pid to a session key by publishing
`config_dir()/session_pid_<pid>.txt` on session claim (writers:
`dashboard/chat_runner.py`, `slack/handler_runtime/turn.py` — both route through
`session_pid_sig.publish_session_pid`, the single legitimate publish path).
Because the `.txt` lives in the same-uid agent-writable config dir it is NOT
a trust root on its own; publication therefore also writes a
`session_pid_<pid>.sig` sidecar:

- **MAC**: HMAC-SHA256 over `"<pid>:<body>"`, where *body* is the full
  published `.txt` content — the session key alone (legacy),
  `"<session_key>\n<start_token>"` (recycle-guarded, below), or those plus the
  tenant section (shared-runtime, below). The pid is bound
  into the MAC so one pid's pair cannot be replayed under another pid, and
  covering the whole body signs the start token too — flipping only the token
  invalidates the MAC. A legacy body yields a byte-identical message to the
  pre-token scheme, so mappings signed before the format change still verify.
- **Tenant section** (shared runtime): one kiro-cli process hosts several ACP
  sessions — a `spawn_run` subagent on its parent's runtime, a workflow pool
  worker — while the mapping names ONE. Publication therefore records the set
  of sessions sharing the pid, inside the same MAC, and the section is written
  ONLY above one session, so a 1:1 pid produces byte-identical output to the
  scheme above and an older reader still parses it. The set comes from
  `SessionManager.runtime_pids()`, filtered to rows carrying `sid`: that
  snapshot also appends one row per manager-owned companion RUNTIME (a parked,
  draining one included while it is alive) whose `key` is display text, and a
  subagent runtime is frequently the runtime a session is
  already served by, so counting those rows would record two tenants for a pid
  hosting one session. A session row whose runtime pid no longer names its
  process carries `pid` None, since the kernel may already have given that
  number to another process: a runtime that recorded `_spawn_start_token` keeps
  its pid while `platform_compat.get_process_start_id` reads that token (an
  in-process read) and loses it when the read returns another one; an
  unreadable token is no verdict, so it, like a runtime without a token, falls
  to the handle: the pid goes once the exit status is set or the handle is
  dropped. A dead transport over a process that still runs keeps it. With the
  Runtime Fabric on the same sessions come in the same order from
  `session_peer_lookup_fabric.session_rows_on_pid`, which reads the token of this
  one process, not of every session's. The section is size-bounded, so a runtime with many
  sessions records the true count while dropping members — a short membership
  is INCOMPLETE, never a closed set.
  Readers ask two different questions of it and must not share an answer:
  a reader resolving its OWN identity treats a recorded count above one as a
  refusal (no single key names it), while a reader VERIFYING a key someone else
  declared checks membership. Absence of the section is UNKNOWN, never
  "not shared": a manager that cannot answer must not make readers confident
  about a pid it has no evidence for.
- **Shared-pid attestation**: membership is necessary but NOT sufficient for a
  declared key, because the `.txt` is agent-readable — a co-tenant could read a
  sibling's key out of the roster and declare it. A pid demonstrably hosting
  several sessions therefore also requires an `X-Session-Token` resolving to
  exactly the declared key (`dashboard/token_auth_callers.py`); the token's MAC uses the
  SEL trust root (refused to the file tools, `VISIBLE` to a sandboxed shell) and
  names one session, which the kernel's proof of the PROCESS cannot do on a shared runtime. A 1:1 pid requires no
  token: only one session lives there, so there is no other identity to mistake
  it for. Both admitted paths record which roster shape they judged, so the SEL
  trail distinguishes a declaration checked against a full membership from one
  checked against a short.
- **PID-recycle guard**: a mapping bound only to the pid *number* would keep
  verifying for a recycled pid and answer for the new process with the previous
  owner's session key until the next restart's orphan sweep. Publication therefore
  appends the process start token
  (`platform_compat.get_process_start_id` — the same incarnation identity
  `session_pid_tracking.py` records in its `<gw>:<pid>:<start_token>` sweep entries)
  as a second line of the `.txt` (a line, not a colon field, because the
  session key itself contains colons). Both readers dual-parse legacy
  vs guarded forms and refuse on a PROVEN mismatch — the lenient reader
  included, since strict-then-lenient fallbacks (`peer_resolve`) would
  otherwise silently recover the stale attribution. An absent recorded
  token (legacy file) or an unreadable live token (Windows, exited process)
  is unknown, never a mismatch — those resolve as before. Same-uid only:
  a robustness/misattribution guard, not a privilege boundary.
- **Key**: a purpose-specific subkey derived from the SEL trust root via a
  domain-separation label (`HMAC(sel_hmac.key, "kirocrew.session_pid.sig.v1")`).
  The raw root never signs a sidecar; the sidecar protocol and the SEL audit
  chain never share a signing key (see `sel.md`). Only `SecurityEventLog`
  ever *creates* the key file.
- **Writes are atomic** (`atomic_write` → `os.replace`): a pre-planted
  symlink at the predictable paths is replaced, never followed.
- **Consumers**: STRICT identity resolvers accept the direct
  `KIROCREW_HOST_PID` → mapping lookup only via
  `session_pid_sig.verify_session_pid`, which fails closed to `""` on a
  missing/short key, missing files, or MAC mismatch, and never raises: the MAC
  is compared as bytes, so a sidecar whose text is not a hex MAC (non-ASCII
  included) is a mismatch. A `str` pid the path conversion refuses (a NUL, an
  unencodable surrogate) is a missing file; any other malformed pid reaches the
  MAC and is a mismatch. Their callers include the computer-use MCP tools
  (`mcp_computer.py`, for audit attribution). The session-bound directive tools
  (see "Stateless session-directive tools" below) still call the strict
  resolver, but only as a context guard, and bind no effect to the key it
  returns. `ask_question` is not one of them: it is blocking, and the strict
  key it resolves IS the attested identity the `/api/agent-ask/*` routes
  address its card by (contract in `learn-cron-dashboard.md` → "Agent
  Questions"). Lenient (read-only) resolvers keep reading the mapping without a
  signature check, but through the same hardened reader
  (`session_pid_sig.read_session_pid_mapping`: no-follow, regular-file,
  size-bounded) — `session_pid_sig` owns both the read and write discipline for
  the file family. The client-side ladder is `mcp_caller.resolve_own_identity`
  (host-pid + walk, with the co-tenant refusal), which `mcp_core._resolve_session_key`
  and `mcp_shared._policy_session_key` (the policy walk, called by
  `_resolve_tool_policy`) delegate to and which also serves `mcp_gateway/stub_register.py`;
  the server-side peer walk is `peer_resolve.resolve_peer_identity`. The sidecar
  is additive. These readers are pid-keyed and therefore answer with the PARENT
  for a session-sharing subagent, which is why each
  client-side one reads the per-SESSION token (`session_token_sig`) above these
  sources; the walk remains the last resort rather than the first answer.
- **Unsigned degrade**: if the SEL key is unavailable at publish time the
  `.txt` is still written (lenient readers keep working) and any stale
  sidecar is removed — strict resolvers fail closed for that pid.
- **Key rotation**: rotating/regenerating `sel_hmac.key` (e.g. snapshot
  restore, which deliberately excludes the key) invalidates every existing
  sidecar; strict resolvers fail closed until the next turn's publish
  re-signs the mapping. Benign and self-healing — no migration step.
- **Stale cleanup**: the orphan sweep removes `session_pid_<pid>.sig`
  alongside its `.txt` for dead pids (`session_pid_mappings.py`). "Dead" is not
  `pid_exists` alone: Linux numbers threads from the pid space, so a dead
  session's pid recycled as a THREAD of an unrelated live process still
  satisfies that probe and the mapping would survive forever (observed on a
  host whose pid counter had wrapped: 233 mappings, one naming a 6-day-dead
  session through a thread). `_prune_stale_session_pid_files` therefore
  removes a mapping when the pid is unsignalable, OR when it is absent from
  one `platform_compat.live_thread_group_leaders()` snapshot **and** a
  per-pid `platform_compat.is_thread_group_leader(pid)` re-read returns
  `False`. Both helpers answer `None` when the question is unknowable
  (non-Linux, unreadable `/proc`), and `None` never licenses a removal — so
  macOS and Windows keep the pre-existing `pid_exists`-only behaviour. Two
  orderings are load-bearing: the snapshot is taken AFTER the glob (a pid
  that starts in that window lands IN the set and is retained), and absence
  from it selects a *candidate* rather than the outcome, so a pid recycled
  since the snapshot — whose new owner has already republished the mapping at
  that same path — is retained by the re-read instead of losing a live
  session's identity. The snapshot costs one `/proc` directory read for the
  whole pass, which is still work the gateway boot path does not carry:
  `narrow_with_leaders=False` there per `no-new-work-on-gateway-boot-path`
  (and on the force-exit handler, which must reach its `os._exit`), while the
  graceful-shutdown sweep asks for the narrowing. This pass touches only the
  `session_pid_<pid>` family, never the shared `kiro_session_pids.txt` that
  pass 1 rewrites. A mapping it cannot remove (a directory at that name, a
  locked file) is skipped with a debug line rather than raised: boot and
  shutdown call the pass unguarded, so one such entry would otherwise stop the
  gateway from starting.
- **Cadence** (`SessionCleanup._sweep_session_pid_mappings`): the pass above is
  reached from `cleanup_orphaned_sessions` — **startup + shutdown only** — so a
  gateway that kept running held every mapping it published until it restarted,
  one per released session, and a recycled pid number went on carrying a
  dashboard slot's key. The periodic cleanup tick therefore calls
  `_prune_stale_session_pid_files` as well, which is why the
  `MAX_TICK_INTERVAL_SECS` ceiling above is the other half of the same change:
  it is what makes this cadence bounded at 300s instead of derived from
  `session.timeout_secs`. Deliberately NOT hooked onto provider teardown, even
  though a teardown is the moment a runtime is known dead: `_untrack_session_pid`
  is synchronous and `AcpClient._reset_state` calls it on the event loop, so a
  mapping read or unlink placed there is filesystem work over predictable
  same-uid agent-writable paths in the one place
  `no-blocking-call-on-event-loop` forbids — a planted FIFO or reparse point
  would park the gateway. On the maintenance executor the same pass needs no
  per-syscall bounding at all, and the case a teardown hook could not reach (a
  gateway that dies without running one) is covered by the same pass.
  Retraction latency is bounded rather than immediate: a released session's
  mapping survives at most one tick.
- **Live but recycled** (`session_pid._retract_recycled_mapping`, on every
  pass except the boot and force-exit setting): a mapping whose pid is live but
  whose recorded start token differs from the live one names the pid's previous
  owner. Both resolvers refuse it at READ time (`_pid_recycled`), but the
  lenient client resolver reads without a signature check, so it cannot tell it
  from a planted file: it counts the record as unusable, and a caller with no
  other identity source (a warm-pool runtime before claim, a cron script, a
  pooled MCP backend) ends its walk as `resolution_failed`, which `tools/call`
  refuses. The client must keep refusing, because accepting a recycle verdict
  would let a same-uid file write drop the walk to the permissive empty key. The
  publisher is the party that can tell the two apart, so the pass retracts the
  record and the refusal lasts at most one tick. Only positive evidence
  retracts: a legacy token-less file, an unreadable live token, a malformed or
  co-tenant record and a non-regular file all stay. The new owner can republish
  the same path at any moment, so the file is renamed to a private
  `.session_pid_<pid>.txt.retract-<sweep pid>-*` name first and the retraction
  stands only when the renamed file is still the inode that was read and its
  body still proves the recycle; otherwise it is linked back without replacing
  a newer one, and a file that cannot be linked back stays under its private
  name rather than being renamed over a newer one. Every read is non-blocking
  and refuses links, so a FIFO swapped into the same-uid directory cannot park
  a maintenance worker. The `.sig` is moved aside the same way and put back if
  a `.txt` has reappeared by then, or while any pass holds that `.txt`
  privately. One pass per process runs this arm at a
  time; with that lock held, a private name no running pass owns (this
  process's own, a dead sweep's, or one filed by this gateway's previous image
  and still held by the supervisor an in-app restart left as this process's
  ancestor, per `platform_compat.is_exec_supervisor_of_this_process`) is
  settled at the start of the pass: a
  `.txt` that still proves the recycle is deleted, anything else is linked
  back, then a `.sig` goes back beside a `.txt` and is deleted only when no
  `.txt`, public or private, remains for its pid. Only a regular file is ever
  linked back, never through a symlink; any other kind of file at a private
  name is unlinked, so a planted link cannot give its target a public name.
  Residual window, accepted: if the new owner's `publish_session_pid` lands
  between the check and the rename, its fresh `.txt` is moved aside and linked
  back a moment later, and a sidecar moved aside is likewise linked back. A
  resolve that lands in that gap sees no mapping (strict readers refuse; the
  lenient walk gets the empty key a session has before its first publish) or a
  `.txt` without its `.sig` (strict readers refuse). That can cost one resolve,
  stretched by the negative cache, for a session in its first moments, and it
  repairs itself on the restore or the next publish. It is accepted because the
  alternative leaves every tokenless caller under that pid refused for the life
  of the unrelated process, and closing it fully needs a lock shared with
  `publish_session_pid`, which runs on the turn path.
- **Session-token mappings** (`SessionCleanup._sweep_session_token_mappings` →
  `session_pid._prune_stale_session_token_files`): every started session
  publishes one `session_token_<sha256>.sig` identity mapping in the data home
  (`session_token_sig`). The pass removes a mapping unrefreshed for
  `_SESSION_TOKEN_TTL_SECS` (7 days); age is its only signal, since the name is
  a token hash with no process to probe. It runs from `cleanup_orphaned_sessions`
  at startup and shutdown and from the same periodic tick that retracts
  session-pid mappings, on the maintenance executor for the same
  `no-blocking-call-on-event-loop` reason. The tick runs it at most once per
  `SESSION_TOKEN_PRUNE_INTERVAL_SECS` (an hour), because the pass stats every
  mapping and removal is age-based over a multi-day TTL, so an expired mapping
  outlives the TTL by at most an hour. Without the tick, a gateway that
  keeps running, or is only ever stopped by a kill, would hold one mapping per
  session it has started. The TTL is unchanged and cannot cost a live session its
  identity: the mapping is republished at the start of every turn, before
  anything in that turn can call a tool. Because that republish can land while
  the tick's pass runs, the pass reads each file's age and unlinks it under
  `session_token_sig.MAPPING_WRITE_LOCK`, which `publish_session_token` holds
  around its write; a mapping written after the age check is never removed or
  moved aside. The lock orders publications in the gateway process, where every
  publisher runs. Removal is not prompt at teardown; a
  mapping outliving its session names a session that does not exist, so the
  bound is on accumulation, not on latency.
- **A dashboard turn writes only the mapping that no longer stands** (Runtime Fabric
  on, `turn_facts_fabric.identity_write`). The turn's one trip reads both mappings back
  as a tool reads them. The write is left out when the file names the sessions to name
  under the key of now, is less than a day old, the last write has ended and the turn
  waited for nothing since it read; in every other case the turn writes before its
  prompt leaves, as with the fabric off. File modes and times decide nothing, because
  every process that loads the signing key sets its mode again. The daily write keeps
  the token mapping of a live session far from the seven days of the pass above. A
  caller without such a trip (a channel, a cron run, a sub-agent) writes each time.
  Pinned by `test_turn_facts_identity_fabric.py`.
- **Legacy per-pid member-memory bindings**
  (`SessionCleanup._sweep_member_pid_bindings` →
  `member_memory_auth.prune_legacy_member_pid_bindings`):
  `<crew home>/member-memory-bindings/pids/<pid>.json` and
  `<pid>.namespace.json` are records a routing path this version no longer
  carries wrote one of per agent process. Nothing deleted them and no sweep
  collected them, so they would accumulate for the install's life. The same
  periodic tick that retracts session-pid mappings collects them, on the maintenance executor
  for the same `no-blocking-call-on-event-loop` reason (the directory is same-uid
  agent-writable). A record goes only when it is BOTH older than
  `_LEGACY_PID_BINDING_MIN_AGE_SECS` (24 h) AND its pid names no live process:
  age alone would race a record just written, and a dead-pid test alone would
  delete a record whose number has been recycled away from a still-running owner,
  so requiring both is what makes the prune safe against pid reuse in either
  direction. Symlinks are neither followed nor removed, unrecognised names are
  left alone (this sweep owns exactly the shape it can attribute to a pid), and
  each pass is capped at `_LEGACY_PID_BINDING_PRUNE_BUDGET` (2000) so a
  six-figure backlog drains over passes instead of monopolising one maintenance
  task.
- **Computer-use screenshots** (`computer_use.spool_sweep.sweep`): a captured frame older
  than 24 hours is removed. It runs at the loop's start beside the sandbox-artifact
  reclaim, and on every tick, on the maintenance executor. A failed pass is logged and the
  loop goes on. What counts as a frame is in [computer-use.md](computer-use.md).
- **Transcript staging temps** (`SessionCleanup._sweep_session_staging_temps` →
  `session_staging_sweep.sweep_session_staging_temps`): transcript writers stage
  new content beside its target and rename it into place, and two staging names
  land directly in `<data home>/sessions/`: `tmp<8>.tmp` (a `mkstemp` with no
  prefix: the metadata-line edit in `history_projection` and the by-name
  `atomic_write` path) and `.kc-incoming-<8>` (the session-store moves). A writer
  killed between the stage and the rename runs no handler, so the temp, often a
  full transcript copy, stays. The same periodic tick removes it, on the
  maintenance executor, when all three hold: the name is exactly one of those two
  `mkstemp` shapes, it is a regular file by `lstat` through a pinned directory (a
  link is never followed), and it is unmodified for
  `STAGING_TEMP_MIN_AGE_SECS` (1 h), far beyond any stage-to-rename window, so a
  write in flight in any process is never touched. The same pass prunes the
  `<stem>.jsonl.lock` transcript `flock` sidecars (`history_locks._lock_path`),
  which no writer removes and which outlive their session (a departed sub-agent, a
  deleted or archived chat). A sentinel goes only when no `<stem>.jsonl` sits beside
  it (re-checked under the lock), it is a regular file by `lstat` and the
  `O_NOFOLLOW` descriptor is the same inode, it is unmodified for the same 1 h, and
  the sweep takes its exclusive `flock` without waiting, so a held lock is never
  removed. On POSIX it is unlinked while that `flock` is held, and a writer that
  opened the old inode re-opens the name after its own acquire
  (`history.md`, `_try_acquire_named_sidecar`); on Windows it is closed first and
  the unlink fails while any process has the name open. Only direct children of
  the sessions directory and of its `.turn-state` directory are examined; there a
  `<stem>.json` unmodified for 1 h goes too when its transcript is gone.
- **Shell audit log cap** (`SessionCleanup._sweep_shell_audit_log` →
  `shell_audit_log.rotate_shell_audit_log`): the bundled `postToolUse` hook in
  `config/defaults.json` records every `execute_bash` call as ONE
  `<UTC time> BASH: <payload>` line in `<data home>/audit.log`, where the payload
  is the hook-event JSON kiro-cli hands it on stdin with CR/LF stripped. It writes
  the line in a single `O_APPEND` `os.write` through `python3 -c`, falling back to
  `printf` when `python3` is absent, and the command bounds nothing — one file, no
  sibling generation. The bound is applied from the gateway side, not the hook (no
  portable in-shell `stat` dance, no change for a user who authored their own
  hook), and the sweep reuses
  `jsonl_util.rotate_jsonl_at` — rename to ONE `.1` generation replacing any
  older one, a non-blocking try-lock so two rotators cannot both rotate, a
  rename rather than a truncate so the hook's `>>` keeps working and no record is
  cut mid-write, never raises. An over-cap file that stays over the cap after the
  attempt — the `.1` slot blocked by a planted directory, a sharing violation
  that never clears — is logged at WARNING with its sizes, since the primitive
  tells its caller nothing and its own hourly WARNING carries the path, the
  error class and the cap, for a refused rename or for a lock file it could
  not open, but no sizes; the line is throttled to one per
  `shell_audit_log.SHELL_AUDIT_LOG_WARN_INTERVAL_SECS` (an hour) per data home,
  not one per attempt, because the tick retries for the gateway's whole life and
  a blocked slot does not clear itself, and it names the usual causes rather than
  a determined one (the sweep learns no reason from the primitive, only that the
  file is still over the cap). The cap is `shell_audit_log.SHELL_AUDIT_LOG_MAX_BYTES`
  (8 MiB).
  The steady-state bound on disk is that cap plus at most one tick interval of
  shell activity of overshoot on the live file, times two generations; the first
  rotation on an install that already carries an oversized file moves that whole
  file aside as `.1`, whatever its size, and the next rotation replaces it, so the
  bound holds from the second rotation on. A default install's shell audit trail is finite — the live file
  plus one previous generation — and history older than
  the kept generation is discarded at each rotation. Where Kiro Crew runs the
  hook itself (KAS and the other harnesses it runs spec hooks for), a record
  carries up to 30,000 characters of a shell result
  (`hook_output.SPEC_HOOK_OUTPUT_CHAR_CAP`), as kiro-cli hands that hook the
  whole result, so the cap keeps less history on an
  install whose shell results run long. The step runs on every
  cleanup tick, under the same `MAX_TICK_INTERVAL_SECS` ceiling as the sweeps
  above, so an oversized file is bounded by the first tick after the loop starts;
  there is no separate start-of-loop pass, since one would gain at most one tick
  interval inside the overshoot the design already accepts. It runs on the
  maintenance executor for the same `no-blocking-call-on-event-loop` reason (the
  data home is same-uid agent-writable). A file under the cap costs one `stat`
  and creates nothing — the primitive's lock file appears only when a rotation
  is actually attempted — so a fresh data home gains no files from this sweep.
  The cleanup loop is not the file's only guardian: the hook runs inside
  kiro-cli whichever process launched it, and standalone `kirocrew chat` spawns
  the same agent with no cleanup loop, so `cli_chat._chat` runs the same sweep
  once at every chat start, before the backend is spawned (see
  [cli.md](cli.md), "Interactive Mode"); an install that never runs a gateway is
  bounded by its next chat start, overshooting by at most one session's shell
  activity. Not an LLM-facing capability: no MCP tool and no CLI command expose it.
- **Member execution routing**: the ordinary session/run owner record carries
  the immutable member/store snapshot. Strict MCP caller identity still uses
  the existing transport token and signed `session_pid` publication. No separate
  member PID publication, process ancestry scan, or member proof token exists.
  Providers receive the admitted privacy mode before startup; restricted workers
  do not retain Crew native-transcript copies or raw-frame logs. External engine
  retention follows that provider's own supported behavior.
- **Threat model** (full version in the `session_pid_sig.py` module
  docstring): file forgery, cross-pid replay, tampering, and symlink
  planting are blocked; deliberate same-uid impersonation via
  attacker-chosen env in self-launched processes is out of scope (identical
  capability exists against env-only resolution) and stays an open gap that an
  SO_PEERCRED gateway-authentication check would close.

### Stateless session-directive tools (`session_directive.py`)

Codex MCP results wrap text in `rawOutput.result.content`; the ACP parser
extracts that text before directive decoding. Native MCP attribution remains on
the call. For out-of-band delivery, `event_input_digest` unwraps a tool-call
envelope (Codex's `server/tool/arguments`, and the Tool Search deferred
`{tool_id, arguments}` form whose `tool_id` must equal the core tool) only when it
agrees with the independently identified core tool;
[agent-host-contract](agent-host-contract.md) owns the envelope detail. A trusted result whose marker is unavailable may claim that exact
session/turn/input-bound pending record. An unmatched final delivery surfaces a
NOT-applied notice; acknowledgement alone never confirms activation. The
subagent, caller, single-consumption and argument-matching fences still apply.


The twelve session-bound MCP tools in `session_directive.DIRECTIVE_TOOLS` (`monitor_start`, `monitor_watch`, `monitor_update`, `monitor_stop`, `autonudge_stop`, `set_project`, `suggest_followup`, `nothing_to_do`, `reset_conversation`, `chat_tag`, `chat_rename`, `section_marker`) are **stateless**, so they need no per-process identity source and work with MCP-gateway pooling off (`ask_question` is not in the set: it blocks on the `/api/agent-ask/*` routes and returns the answers as its result): the tool validates its arguments and returns a *directive* — a human-readable confirmation line plus a machine-readable marker (`session_directive.encode`) carrying the validated payload and NO session key. The session-aware consumer, the `EVENT_TOOL_RESULT` phase `_on_tool_result` (`dashboard/chat_turn/tool_results.py`), decodes the marker (`session_directive.decode`) and applies the effect IN-PROCESS against ITS OWN `slot`/`session_key` via `dashboard/session_directive_apply.py`, then strips the marker from the stored transcript. This works with pooling OFF (the default) because the consumer already owns the session. The directives that act on the user's own surface (`_USER_SURFACE_DIRECTIVES`: `set_project`, `reset_conversation`, `chat_tag`, `chat_rename`) additionally require a user-turn provenance.

Subagent isolation is therefore **structural, not cryptographic**: a subagent's tool result flows through the subagent's own runner and can only ever bind to the subagent's session, never its parent's — there is no `/proc` walk to get wrong. The tools still call `_resolve_session_key_strict()`, but only as a context guard to short-circuit sessions where a directive can never be applied (cron/hook/subagent) — not to bind the effect. `ask_question` is NOT a directive: it blocks on the strict `/api/agent-ask/*` routes, which attest the key the tool resolves and address the card to that session's own slot, so a sub-agent (no strict key) is refused before any card is shown.

Security properties (enforced in `session_directive.decode` plus the applier):

- **Forgery gate keyed on canonical identity**: because the marker is model-visible (it returns as the tool-result text), a directive is honoured ONLY when the tool call was recorded — via kiro-cli's out-of-band `_meta` channel — as an MCP call whose canonical `_meta.kiro.toolName` (with `_meta.kiro.mcpServerName` set) is in `DIRECTIVE_TOOLS`, never the LLM-authored `title`. A shell command titled `monitor_start` whose stdout forges the marker resolves to no directive tool and is ignored; the gate fails closed when `_meta` identity is absent.
- **Native sub-agent calls refused**: they surface as flat events in the parent loop but have no independently bindable slot, so the applier declines them.
- **SEL audit on every application**: `apply_session_directive` emits a tool-invocation event tagged `source="mcp-directive"` with outcome `success` / `denied` (e.g. a `set_project` sensitive-path block) / `error`, since the effect now runs in the consumer rather than in the tool body or an HTTP endpoint.

**The `/note` hold carries two element classes, and a seam must say which it is releasing.** `Slot.flush_deferred_notes` holds `/note` rows for the next USER turn; `section_marker` rows join the same `_deferred_notes` list but obey the opposite policy, so the flush takes a REQUIRED `markers_only` and every caller must state which class it releases:

| element | why it may be held | flush mode at a structural seam |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------- | ------------------------------- |
| `/note` | a note is a **message** owed to the next user turn, so delaying it is delivery — it arrives later, addressed to the same turn | stays held |
| `section_marker` | a marker is a **boundary**, so delaying it does not delay a message, it **relocates the seam** onto rows it never covered | released (`markers_only=True`) |

So the rule is directional, not symmetric: a marker may be released early but never held past its successor, while a note may be held but never released early. `markers_only=True` is therefore correct exactly at a seam that owes a note to a turn that has not arrived yet but is about to write rows the marker must precede. The production seams fall into four groups. Three pass a predicate that detects a structural successor: `chat_turn/queue_cycle.py` passes `will_synthesize` (with `hold_markers=` set when a queued recovery continues the turn, so the notes go and the marker waits), and `chat_turn/queue_drain.py` passes `structural_next` at the drain and `dispatched_structural` where a held-for recovery was dropped. One passes `True` unconditionally: `chat_turn/stop_recovery.py` releases and saves the marker after the Stop hook, unless a queued retry or continuation still owes the reply it closes. The teardown paths owe every held row before the slot goes away, so they pass `False` (`chat_api/handover_drain.py`, both calls in `chat_api/slot_lifecycle.py`). The idle-slot paths pass `False` too, because no turn owns the tail: `chat_api/slot_note.py` delivers a hold once the slot is idle, and `slot_buffers.py` delivers a restored hold before a directly started turn writes its row. **`markers_only` is keyword-only with NO DEFAULT, so this is enforced by the signature rather than by convention:** a new seam that says nothing does not silently inherit flush-everything, it fails to call. That matters because neither wrong choice fails visibly — inheriting the flush would move a pending boundary, and an unconditional `markers_only=True` would deliver notes early — and a mistake no test happens to cover would otherwise reach a reader as correct code. This is the one sanctioned qualification of the RFC's "no second notion of held": the hold is still one list with one flush, but its membership is no longer one kind of thing.

**A refusal is reported back to the CALLER, not only to the operator.** `chat_turn/tool_results.py` appends a note to the tool result and strips the marker sentinel. A sub-agent call, which has no session to act on, gets a `[Not applied: …]` note naming that gate. A call whose identity the backend dropped gets `unverified_directive_notice(tool)` from `chat_turn/directives.py`, the same text a lost marker gets: the tool's outcome sentence plus one recovery step. The harm it removes is that a silent drop is indistinguishable from success to the agent that asked, so the `logger.warning` and SEL row reach a human while the model proceeds believing the directive applied and may report to the user that it did. A directive added to `_USER_ORIGIN_DIRECTIVES` later inherits the disclosure without a second change, because the helper falls back to a generic outcome sentence for a tool it does not name.

The applier reuses the SAME effect cores the HTTP endpoints call — `authorize_and_add_nudge` / `authorize_and_update_nudge` / `svc.remove` for the monitor trio, `slot.project` plus the recent-projects save for `set_project`, and `deliver_ws_owners` for `suggest_followup` — so behavior is unchanged. (`ask_question` is not applied here; it blocks and returns the answers as its tool result — full contract in `learn-cron-dashboard.md` → "Agent Questions".) `reset_conversation` is the one directive whose core is not reachable inline: it queues `SessionManager.discard_conversation` on the slot for `chat_turn.session_reset._consume_pending_reset` to apply at a turn boundary, because the discard is a full provider teardown and the producer is mid-turn — the same deferral `set_project` uses, and the reason the immediate route (`POST /api/chat/slots/{slot}/reset-conversation`) answers 409 on a busy slot rather than tearing down a turn mid-write. It queues the session key THIS TURN ran on, passed in by the consumer, never re-resolved from the slot: `linked_session_key` is mutable, so a cron or workflow injection that rebinds the slot between the request and the consume would otherwise discard whatever the slot points at by then and leave the caller's conversation alone. On the turn path, only the END-OF-TURN consume may apply a discard (`allow_discard`); the two earlier consume points run just before a turn acquires the session, where a teardown lands under a channel turn already streaming on it. Two other callers set it. `/clear` on a backend with no command channel (`_answer_slash_without_channel`) runs before any session work. The pending-reset retry (`chat_turn.session_reset._arm_pending_reset_retry`) runs off any turn on a timer, channel-linked slots included, and every branch that leaves a discard armed (sub-agents attached, a completion queued, a question pending, a turn in flight, the discard raising) arms it, so an armed discard always has a consume coming. Neither is at a turn end, and neither needs one: both are safe for the two atomic refusals below, `skip_if_busy` under the session lock and the attached-children wait, which a turn end supplies for free and these callers check rather than assume. Even at that boundary it does not assume: the discard goes through `discard_conversation(..., skip_if_busy=True)`, which refuses under the same session lock that pops the session, mirroring `reset`'s own guard. Probing from the consumer and tearing down afterwards would leave a window in which a channel message acquires the session's semaphore and begins streaming a reply the teardown then destroys — and the semaphore is the stricter signal anyway, since `provider.has_active_turn()` cannot see a turn holding the semaphore with no prompt in flight yet. A refusal returns False and changes nothing, replay flag and session map included, so the consumer leaves the flag armed for a later boundary. The sid clear runs in the SAME tick as the pop, with no await between them — deferring it past the shutdown awaits lets a concurrent channel turn map a SUCCESSOR session under the key while the old provider is still shutting down, and the clear then erases the successor's pointer instead of the discarded one. Sub-agent children are the other wait — `discard_conversation` releases the shared runtime they run on, so a running or queued child, or an in-flight completion-event delivery, also leaves the flag ARMED rather than killing the child's work. Both that consume and the route's 409 read `chat_utils.subagents_attached_async` for the children, so the two cannot drift there. The `own_turn` consumes (the end-of-turn one and the dashboard-answered `/clear`) also leave it armed while the tab's queue holds a sub-agent completion: an entry of kind `SUBAGENT_COMPLETION_KIND` (the test the drain's user hold makes) or a verbatim requeue of a completion turn (`_REPLAYS_COMPLETION_KEY`). The hand-off drains that completion into the conversation it was queued for, and the consume at its turn's end lands the discard. A dashboard-answered `/clear` that waits on a queued completion with no children attached marks its discard (`_pending_discard_drops_plan`) so the plan is dropped where the discard lands, as a landed `/clear` drops it, because the completion turn runs in the old conversation and can re-send that conversation's plan; the hold giving the discard up clears the mark. The armed-reset retry and the immediate route do not wait on a queued completion: on an idle tab a completion still in the queue is one a held queue (sign-in, memory preparation, Pause all) cannot start, so waiting there, or a 409, would refuse the reset until the hold ends; the retry lands it a few seconds after the turn ends and the completion reaches the fresh conversation. A queued discard that lands takes the tab's pending failure notices (`_pending_subagent_failures`) and settles them with `settle_drained_subagent_notices`, as a drain does, so they are not handed to the fresh conversation's next prompt. The queued flag is in-memory slot state: a gateway restart while it sits armed drops the reset the confirmation promised, which is accepted rather than persisted — the cost is one un-applied reset the caller can ask for again, against durable state for a transient intent. While a discard is armed the slot's queue is HELD, so a queued prompt is not answered by the conversation awaiting discard. One pure predicate decides it, `chat_utils_injected_rows.teardown_hold_active(state, slot)`, asked at the moment each site decides rather than stored, so no cached copy can go stale when the cause is cleared somewhere that knows nothing about the queue. The drain choke point (`_start_next_queued_turn`), an idle send, the synthesis dispatch and the completion-sound hint all read it. The turn-tail drain is unchanged and stays sign-out-only, so already-queued cron and sub-agent injections still drain behind a discard while the choke point holds the user entries. Four things do not hold: a pending project reset (every turn consumes it in `_turn_admit` before it acquires a session, and one whose key has no session declines forever); an entry asked for EXPLICITLY by id (the queued card's Run now) — both automatic sources of that same id stand down while the hold is on, the promotion of a waiting send and the terminal done-read's dispatch of an arrival, since naming an id turns the hold off; a patrol wake's discard behind a pending question or approval (it waits for the card, which only the answer run as a turn clears); and a turn that holds admission, because `skip_if_busy` cannot see one that has reserved but not yet acquired the session, so the consume defers and re-arms rather than handing that turn a fresh conversation. An idle send held behind a discard arms the retry and wakes it (`_wake_pending_reset_retry`), so the retry's next attempt runs at once rather than at its next tick, with every guard the tick has; the retry lands the discard and drains what it releases under `slot._lock`, with `_turn_admission_reserved` held across the drain's awaits so an idle sender cannot start a competing turn. When the drain starts nothing, it re-arms the synthesis fire-gate recheck when the queue is empty — that recheck reads the hold itself, because it reaches `_launch_synthesis` without passing the fire site. The hold is bounded even though the retry is not: after `_TEARDOWN_HOLD_MAX_TICKS` REFUSALS — the discard raising, or `skip_if_busy` turning it down — the retry gives the discard up, releases the queue and appends a system row saying replies may come from the conversation that could not be dropped. A wait on attached children, on a pending card or on an admitted turn is NOT a refusal and never spends the budget: each ends on its own, the sub-agent wait is deliberate (landing the discard there kills the children), and giving up would throw away a reset that was waiting correctly. So while sub-agent children stay attached, every message the person sends queues behind the discard with no limit on count or time, and Steer does not get past it: this is the intended behaviour, not a gap in the budget. The queue holds the person's words durably and they run once the children detach; the alternative, landing the discard to free the queue, kills the children's work. The budget belongs to ONE discard, restarting when the armed key changes, and the retry re-derives which case it is per attempt rather than recording it, so there is no second copy of the reason to go stale. The two risks are not equal — an unlanded reset serves the old project, which is wrong but answers, while a held queue answers nothing and reports nothing — so only the hold takes a budget, and the reset keeps the unbounded cadence a channel turn can outlast. `set_project`, `reset_conversation`, `chat_tag`, `chat_rename`, `section_marker` and `suggest_followup` additionally require structural user-turn provenance: injected cron, task-runner, sub-agent, auto-nudge, orchestration, app-authenticated unattended turns, and app-authored Spec Builder seed/handoff prompts cannot retarget a borrowed destination slot even when its session key is user-facing — nor, for `suggest_followup`, post a follow-up card into a human's session on the strength of a dashboard tab they merely inherited. `suggest_followup` is the case where the surface gate and the origin gate come apart: `_DASHBOARD_ONLY_DIRECTIVES` asks only whether an open tab EXISTS, which a cron or sub-agent turn riding a user's slot satisfies without a human having asked for a card, so membership in `_USER_ORIGIN_DIRECTIVES` is what makes the tool's own documented refusal true. Unlike `reset_conversation`, `suggest_followup` has no self-wake carve-out: only a turn a person sent can post a card, so the session's own sub-agent synthesis turns and monitor wakes are refused too. Spec Builder rejects app-token message and decision submissions before they can enter its human-provenance relay or durable decision ledger. Queue entries preserve this provenance, replacement text adopts the editor's provenance, and mixed or untagged merges fail closed.

**`chat_tag` resolves a tag by id or display name, case-insensitively, and never guesses.** An id wins over a name spelled like it. A name two or more tags share (a hand-edited `tags.json` can hold one; the rename route refuses a name in use) is refused `ambiguous_tag_name:<name>` with every sharing tag's id, for `set_state`, `add` and `remove` alike. The whole call is refused, nothing in it is applied, and the answer comes before any grant check, because a grant check judges one tag and the name does not say which. The board tools' `_resolve_chat_tag_ids` refuses a shared name too.

Gateway-off (the default topology this targets), the model's tool result is the tool's OWN returned line delivered over kiro-cli's MCP pipe; the applier's confirmation string and SEL audit are recorded on KiroCrew's own surfaces (transcript / WS / hooks) and do NOT rewrite the model's tool result. Each tool therefore phrases its own message as a *request* that the consumer applies (and may refuse — no interactive session, invalid/sensitive path, capped/paused loop) rather than asserting the effect already landed.

```mermaid
sequenceDiagram
    participant M as Model
    participant T as MCP tool (kirocrew-core)
    participant R as chat_turn.tool_results._on_tool_result<br/>(EVENT_TOOL_RESULT)
    participant A as session_directive_apply
    M->>T: call e.g. monitor_start(args)
    T->>T: validate args (resolves NO session identity for the effect)
    T-->>R: tool result = human line + directive marker
    R->>R: decode(result, canonical _meta.kiro.toolName)
    Note over R: forgery gate — canonical name in DIRECTIVE_TOOLS,<br/>not the LLM title; native sub-agent calls refused
    R->>A: apply_session_directive(slot, session_key, kind, args)
    A->>A: run effect core against the consumer's OWN slot
    A-->>R: confirmation string + SEL audit (source="mcp-directive")
    R->>R: strip marker from stored transcript
```

### Orphan Sweep Active Set

The periodic sweep of `kiro_session_pids.txt` (which kills tracked kiro-cli
PIDs no longer in `self._sessions`) builds its active set as the union of
`_collect_active_pids(self._sessions)` + `_pool_pids()` + `_in_flight_pids()`
+ `_companion_runtime_pids()`, re-checked against the same union in phase 2
before any kill. `_companion_runtime_pids()` returns the live PIDs of
`self._subagent_runtimes` (companion runtimes multiplexing a parent session's
subagents) and `self._bg_runtime` (the multiplexed `_bg` runtime), each guarded
on `is_alive()` — only alive runtimes are shielded, so dead ones are still
reaped.

**Failure it fixes**: since the `AcpRuntime` unify, *every* runtime records its
PID in `kiro_session_pids.txt` at spawn. These two runtime kinds live outside
`self._sessions`, so before this union the sweep saw their live PIDs as
untracked orphans and SIGKILLed them mid-chat (surfacing as
`process exited (rc=-9)`).

**The active set is a pre-filter, not the authority.** It is a set gathered an
event-loop hop before the decision, so it cannot see a party that started using a
pid after it was read. What authorizes a signal on the periodic PID sweep
(`_sweep_periodic_pids`) and on the orphan MCP sweep (`_sweep_untracked_mcps`) is the
runtime ownership gate, asked once per pid at the decision point:
`SessionCleanup._kill_authorized` calls `authorize_runtime_kill(pid, reason=...,
caller="session_cleanup sweep")` for each candidate that survived the phase-2
re-check. The gate refuses while either ownership table claims the pid: the lease
table (`RuntimeOwnership`) or the tenancy table (`RuntimeTenancy`). A gate that raises
is a refusal. A refusal withholds that pid only: it is dropped from the confirmed
list, the rest of the pass continues, and the pid is asked about again on the next
tick. Both verdicts are audited (`allowed` / `refused`), and `allowed` is never
written as `killed`; the kill phase records what the signal actually did.

The confirmed pids then pass through `teardown_barriers(confirmed, who="Sweep")`,
which commits a tenancy teardown barrier for each one immediately before the
kill phase runs and releases it when the phase exits, whether it returned or
raised. The barrier closes the window between the gate's verdict and the signal (a
thread hop, a pid-file read, token reads, a descendant walk): a tenant that claims
the pid inside that window makes the barrier refuse it, and only the pids the
barrier granted are signalled. The rest are left for the next tick. A new sweep
that signals a pid must ask the gate per pid and take the barrier the same way;
consulting the active set alone is the defect this section describes. The gate,
the two tables and the barrier are specified in
[runtime-ownership.md](runtime-ownership.md#the-one-kill-gate), and the
kernel-against-registry reconciler that runs last on the same tick, with its
`unowned_alive` / `owned_dead` counters, in
[runtime-ownership.md](runtime-ownership.md#reconciliation-the-kernel-against-the-registry).

### Cross-platform process management (platform_compat)

### Reclaim identity: a projected marker set, and a subtractive token

`kiro_session_pids.txt` entries are swept by `_sweep_pid_entries` (periodic, in two
phases) and `cleanup_orphaned_session_roots` (run from the periodic cleanup loop;
the startup/shutdown reclaim is `cleanup_orphaned_sessions`). What identifies the process
in both is `_is_managed_agent_process(pid)` — does this PID still name the kind of process
the entry described — plus each arm's own condition: a dead owning gateway, and for a
token-less entry a reparent to init or to the dead gateway. On the periodic sweep that is
not the whole authority: a pid that passes it still needs the ownership gate's per-pid
allow and a committed teardown barrier before it is signalled (see
[Orphan Sweep Active Set](#orphan-sweep-active-set)). `cleanup_orphaned_session_roots` and
`cleanup_orphaned_sessions` do not ask the ownership gate: they reclaim entries whose
owning gateway is dead, and the identity test and arm conditions here are the whole of
their authority. Both also reclaim entries whose owning pid is
the supervisor an in-app restart through a supervising launcher left as this process's
ancestor (`platform_compat.is_exec_supervisor_of_this_process`, asked once per owner
pid): those rows were filed by this gateway's own previous image, and the same identity
test and arm conditions decide each of them. `cleanup_orphaned_session_roots` needs the
rule as well as the startup sweep, because the startup sweep retains a row whose child
is still in the spawn grace at boot or whose start token cannot be read then, and the
periodic sweep is the only one that runs again before the next start.

That gate is per-TOKEN and exact wherever a command line can be read (Linux `/proc`,
macOS `ps`), never a substring of the whole line: the projected names include
three-character ones, and `dsh` sits inside `friendship`, `goose` inside `mongoose`. The
tokens allowed to answer are chosen by POSITION: `argv[0]`, and — only when `argv[0]`'s
basename is `node`, `nodejs` or `node.exe` — `argv[1]`, which is the script slot of a
Node-hosted adapter.

`argv[1]` exactly, never "the first token that does not look like a flag". Crew launches an
adapter as `[node, <script>]` and passes no interpreter options, so the script is always at
index 1 — while scanning past options hands an option VALUE to the name test. `--require`
and its kin take one, so `node app.js --require /any/path` would offer `/any/path` as the
script slot, and a path an unrelated process merely MENTIONS would authorize a SIGKILL of
it. Distinguishing a value-taking Node option from a boolean one needs a table of Node's
flags, which is an open set and a moving one; index 1 is neither. A leading `-` at index 1
opens no slot, because Crew never emits one. Node spellings only: every registered backend's bespoke adapter is a
Node entry script, and each name in that set widens the slot in which a harness name is
accepted, so one added for an interpreter nothing launches under is authority granted for
a shape that does not exist. An adapter shipping as a Python entry script adds its
interpreter there with its own review. The rest of argv is excluded because arguments are
chosen by whoever started the process and say nothing about what it is; accepting them let
`node build.js --agent goose` authorize a SIGKILL.

Both positions are taken on the WRAPPED argv when the command line is Crew's own Linux
sandbox launcher. Where the namespace backend is in use — `sandbox.detect_backend() ==
"namespace"`, which is what the shipped `auto` resolves to on any Linux host whose kernel
permits an unprivileged user namespace (stock Ubuntu 23.10+ is the notable exception; see
[security](security.md) on `kernel.apparmor_restrict_unprivileged_userns`) — the pid the
gateway tracks is not the harness at all. `sandbox.namespace_argv` wraps the spawn as
`<interpreter> -I -S <run dir>/kirocrew_sandbox_<pid>_<rand>.py <harness argv…>`, and the
launcher's PARENT never execs: it writes the child's uid/gid maps and then blocks in
`waitpid` for the life of the session (`sandbox_launcher_program.main`). So the gate's `argv[0]`
is the interpreter and the harness sits past the script, where the two positional rules
above were not looking, and every sandboxed agent root answered "not managed". The cost
was not a spared process: the settled-token arm RETAINS an entry the argv gate does not
recognise — never killed, never pruned, because dropping the record would make the process
unfindable by every sweep — and the scope reaper skips its scope too, since gate (i) of
[§Reaping abandoned agent scopes](#reaping-abandoned-agent-scopes) refuses any scope holding
a tracked pid. So an unrecognised root holds its whole `kiro-cli` runtime, several hundred
MB, for as long as the OWNING GATEWAY lives. `cleanup_orphaned_session_roots` applies the
same gate, so a restart does not clear it either; what ends it is the launcher REPARENTING
when its gateway dies, which moves it into the orphan-MCP sweep's population. Recognition,
not disposal, is therefore what had to change.

`_sandbox_launcher_wrapped_argv` names that ONE shape positively, and the conjunction is
what keeps an ordinary Python process off a kill path: `argv[0]`'s basename is a CPython
spelling, the launcher's interpreter flags occupy the next positions exactly and in order,
that token's basename carries both the prefix and the suffix `sandbox_argv.py` generates its
launcher tempfile with (named in `sandbox_run_dir.py`), its DIRECTORY is `sandbox.namespace_launcher_script_dir()`, and at
least one token follows. A plain `python foo.py kiro-cli` fails three of the five. The
suffix is carried because the `.sb` seatbelt profile is written beside the launcher under
the same prefix. The `<interpreter>` is `supervised_tree.running_interpreter_path()`: on
Linux the program the gateway runs, by the path the kernel gives for it (for CPython its
own file, `python3.<minor>`, never a virtual environment's `bin/python`; see
[security](security.md), "On Linux the interpreters a sandboxed spawn starts outside the
sandbox"), and `sys.executable` elsewhere. Both are CPython spellings, so the gate keeps
recognising the launcher; `test_the_reclaim_gate_recognises_the_launcher_it_builds` and
`test_the_argv_the_wrap_really_builds_is_recognised` run it on the argv the wrap builds.
Once that path names another file (the runtime was replaced while the gateway runs) the
`<interpreter>` is `/proc/<gateway pid>/exe`, whose basename `exe` is no CPython
spelling, so the first condition also accepts an `argv[0]` that is exactly that:
`/proc/`, decimal digits with no leading zero, `/exe`
(`session_pid._names_a_running_program_by_pid`). `/proc/self/exe`, `/proc/12a/exe`,
`/proc/1234/exe/x`, `/tmp/proc/1234/exe` and `/proc/1234/cwd` are refused, and the other
four conditions are unchanged. The orphan-MCP sweep (`_is_orphan_mcp`) reads that
`argv[0]` as the launcher's interpreter only beside the sandbox artifact prefix, so a
launcher left behind by its gateway is still reached. Under a dynamic loader start the
`<interpreter>` is that loader by `/proc/<gateway pid>/exe` with its options and the
program (`supervised_tree.running_interpreter_prefix`), which the gate reads past
(`session_pid._without_dynamic_loader`) before the first condition.

The directory comparison is EXACT and lexical in both directions, and the normalization
that makes that sound happens on the WRITER's side:
`sandbox.namespace_launcher_script_dir()` returns `normpath(abspath(<config_dir>/run))`
and `namespace_argv` hands that same value to `mkstemp`, so a data home spelled with `..`
or a trailing separator is already collapsed by the time the path reaches `/proc`.
Normalizing the token instead would widen what a kill path accepts — to `run/../run` and
to a relative spelling resolved against the SWEEPING gateway's cwd, which is a path the
target process never named. The directory is `os.fsencode`d, not `str.encode`d, so a data
home that is not valid UTF-8 still matches the bytes `/proc` holds.

ONLY the preferred run directory is accepted. `_ensure_run_dir` degrades to the system
tmpdir when the crew `run/` cannot be created or chmod'd, and that directory is shared with
every other user of the host: accepting it on a kill path would let a path anyone can write
decide which process trees are reclaimable. RESIDUAL, stated rather than closed: on such a
host a sandboxed root is not recognised and its entry is retained, exactly as before this
gate learned the shape. Closing it needs identity a shared path cannot supply.

Every one of those values is read from the `sandbox` module rather than spelled again:
`_LAUNCHER_INTERPRETER_FLAGS`, `_SANDBOX_ARTIFACT_PREFIX` and `_LAUNCHER_SCRIPT_SUFFIX`
through `session_pid._namespace_launcher_shape` (which reads them off the module object at
call time, so a test can repoint any of them), and the directory through
`sandbox.namespace_launcher_script_dir()`. `clone_setup._LAUNCHER_TRACEBACK_RE` reads the
same two name constants, and both `mkstemp` calls in `sandbox_argv.py` take their prefix and
suffix from them too — so adding a launcher flag, moving the run directory or renaming the
artifact moves the recogniser's idea of the script slot with the builder's instead of
silently handing it a flag token. Pinned end to end against a real `namespace_argv` result.

The directory is the one part that is a FUNCTION rather than a constant, and the gate asks
for it LAST, because `namespace_launcher_script_dir()` resolves `config_dir()`, which
creates the data home and can raise, and the gate runs once per tracked entry on every
sweep — so an ordinary unwrapped `kiro-cli` argv answers without reaching it at all. And
the gate NEVER raises: an unreadable shape returns "not the launcher", which costs one
missed reclaim, where propagating would abort the sweep for every remaining entry
(`cleanup_orphaned_session_roots`'s caller swallows the error with no per-entry guard, so
one unreadable home would silently stop reclaiming anything).

Exactly one unwrap, and the reason is the OS, not a convention: the launcher's own
seccomp-BPF filter denies `unshare` (with `mount`, `umount2`, `setns`, `pivot_root`) for
everything in the sandboxed tree, and refuses the spawn outright where that filter cannot
be installed, so a second launcher inside the first cannot reach a namespace at all. An
in-sandbox `wrap_argv` detecting the marker and passing through is the layer above that.
Accepting the nested shape would be authority granted for one the OS already makes
impossible. The inner positional rules are unchanged,
so a wrapped `/usr/bin/make` or a wrapped editor opened on a file called `kiro-cli` still
answers "not a harness" — the sandbox wraps MCP probes and app backends too, and the
launcher being Crew's proves only that Crew started the process, not that it is an agent
runtime.

`_is_untracked_managed_agent_orphan` deliberately does NOT use this gate, and keeps its
own argv0 test. It answers a different question — "is this a runtime no reaper can reach"
— and an orphaned launcher IS reached: its command line carries the sandbox artifact
prefix, so `_is_orphan_mcp` accepts it and the orphan-MCP sweep kills it on the same pass.
Teaching it the launcher shape would make that arm log "leaked agent runtime, not
terminated" about a pid that is already a kill candidate and inflate `leaked_untracked`
with it. The asymmetry is pinned by a test, so it is not quietly "fixed" later.

RESIDUAL — the zombie launcher. `_kill_pid_tree` signals the children and then re-checks
the root. A launcher that has already reaped its child and exited is a zombie whose
`/proc/<pid>/cmdline` is EMPTY, so the gate declines and the root kill is skipped for that
pass; the settled-token arm retains the entry (the pid still probes alive), the next pass
finds it DEAD and prunes it. One extra pass, not a lost process — and retaining rather than
pruning on an empty cmdline is what makes it self-healing.

Nothing equivalent is needed on macOS. The seatbelt wrap is `env … /usr/bin/sandbox-exec
-f <profile> <argv…>`, and both of those exec through, so the tracked pid ends up carrying
the harness's own argv.

The script slot accepts two spellings, because the resolver produces two, and they are
matched by two different KINDS of identity. The bin shim is `node /opt/n/bin/codex-acp`,
where the basename IS the name, matched exactly. The package entry is
`node <pkg>/dist/index.js`, where the basename is `index.js` and names nothing — so that
one is matched against the RESOLVED RELATIVE PATH, one of
`backends.node_adapter_entry_relpaths()`, segment for segment against the token's tail.
The install root above the package is free, because the resolver walks several roots; from
the package name down it is exact.

Matching a NAME found along the path is what this replaces, and the difference is which
axis stays open. A package directory's name is chosen by whoever installed it, so reading
the harness names out of it leaves "what a process may call itself" unbounded — and the
harness set includes single-binary harnesses Crew never hands to Node at all (`goose` runs
as `goose acp`, likewise `opencode` and `dsh`). A real unrelated npm application at
`node /srv/goose/dist/index.js` therefore answered for a harness and would be SIGKILLed by
the periodic reclaim. The three launch paths are a closed set this repository publishes, so
comparing them closes the axis instead of narrowing it: `ACP_BACKEND_NODE_ADAPTER_PACKAGES`
in `agent_sdk.backends` is the one table, the resolvers build their entry paths from it, and
the reclaim reads the same list — so a path the resolver can produce and the reclaim cannot
recognise, or a path the reclaim accepts and Crew never spawns, are both a failing test
rather than a leaked process or a wrong kill.

`_MANAGED_AGENT_MARKERS` is PROJECTED from the backend registry
(`agent_sdk.backends.agent_process_markers`, unioned with the legacy `claude` marker),
not written by hand. A hand-written list would miss a harness Crew spawns, and the
branch for an unrecognised PID both spares the process and drops its tracking entry,
the one file every sweep mechanism keys off to find it. A harness added later is one row in `ACP_BACKEND_PROCESS_NAMES`, and a
ratchet in `test_pid_lifecycle` fails when a registered backend has no row. The three
self-served harnesses read their own `ACP_BACKEND_LAUNCH` row so the two cannot
disagree, and the three bespoke adapters' own constants (`CLAUDE_ACP_BIN`,
`CODEX_ACP_BIN`, `PI_ACP_BIN`) INDEX `ACP_BACKEND_PROCESS_NAMES` rather than
repeating it, while `KIRO_CLI_BIN` is a literal that `test_pid_lifecycle` pins equal
to the table — `acp.client` and the
host adapters under `acp/harness/` may read `agent_sdk.backends`, a stdlib-only
leaf, even though `session_pid` may not read the
ACP layer, so the one-way dependency removes the duplicate spelling instead of only
policing it. A test asserts the equality, so a literal reintroduced in either place is
caught there rather than by a sweep failing to recognise the process the adapter spawns.

The recorded start token is SUBTRACTIVE EVIDENCE ONLY, the same rule `kiro_pids.txt`
follows. A live value that differs from the recorded one proves the PID was recycled
and prunes the entry without a signal; an unreadable live value is "unknown" and
retains the entry for the next pass; a value that MATCHES authorizes nothing alone (the
Windows arm of `kiro_pids.txt` holds it only as the exact identity of a process its
own conditions end, see "Orphaned MCP Server Cleanup"), because
the tracking file is same-uid-writable and the token is readable from `/proc` for any
introspectable PID, so the file's contents may not confer a capability. A settled
token does remove the weaker PPid recycle test in the session-root arm, which predates this
and is load-bearing: an orphan does not always reparent to init, since a child placed
in its own cgroup scope reparents to that user manager, a subreaper.

Because the token grants nothing, its Linux boot-relativity costs a missed prune
rather than a wrong kill. `platform_compat._own_identity_token` is the reboot-unique
form should a future change need one.

A row whose root reads DEAD is pruned, with one INFO line, except on Windows, where a
tree is reached through its root's `taskkill /T`, which an exited root cannot be handed,
or through the `kiro_pids.txt` lines that name its recorded descendants. There
`_DeadRootPruneLog.kept`, called by the startup sweep and `cleanup_orphaned_session_roots`
(not by the periodic sweep's dry-run arm, which reads only this gateway's own rows), keeps
a token-bearing row while a live process lists the root as its parent and is not provably
older than the recorded token, or while the process table cannot be read. It reads the
one snapshot that sweep already takes for the INFO line, signals nothing, and logs one
line: a WARNING in the startup sweep, a DEBUG line on the periodic tick. `kept` itself
ends nothing. What it meets is only what the record does not name: on Windows the
`AcpRuntime` recorder writes the tree's attributable descendants to `kiro_pids.txt`, and
`cleanup_orphaned_sessions` runs the Windows arm of `_cleanup_orphaned_mcp_servers` (see
"Orphaned MCP Server Cleanup") BEFORE this pass, so a recorded tree it ended is gone and
the row is pruned with its INFO line. The token still authorizes nothing alone: the
Windows kill needs a gone parent, the live parent link and the exact identity held on the
handle that terminates. Residuals: kept processes (an `AcpClient` tree, a descendant
created after the last recorded pass, a token-less row, a process the recorder's walk never
reached) are not
ended, so a person ends them;
a grandchild under an exited intermediate names that intermediate as its parent, so with
no live child left the row is pruned; an unrelated process whose own dead parent held the
root's pid can keep the row, which is why the line names only possible children; and a
kept row keeps its dead gateway in `retained_gateway_pids()`. Each lasts only as long as
that process does.

Two readers only read the ledger, under its lock, and change nothing:
`retained_gateway_pids()` (the gateway pids that have a row) and
`recorded_session_pids(gw_pid)` (the child pids of one gateway's rows, alive or not),
which the private desktop reads for this gateway's agent runtimes before each start and
each monitor tick ([computer-use](computer-use.md), "Private desktop"). Both raise
`OSError` for a ledger that cannot be read, never an empty answer: each caller decides
something on the answer and fails closed.

The periodic sweep's two phases do not pass a verdict between them. The kill phase
re-reads the entry and re-applies the subtractive check, since an event-loop hop
separates the phases and a PID can be reallocated across it. A candidate whose entry is
absent from that re-read is SKIPPED, not killed: nothing in the file then records what
the PID was, so the recycle guard has no input, and an absent entry is also one this
pass owes no write-back. The unreadable-file arm returns an empty index, which makes a
transient read failure cost zero kills for one pass rather than un-vouched kills for
every candidate. The phase also prunes by the entry's own TEXT: a rebuilt `<gw>:<pid>`
string never matches a token-bearing line, so a reaped process's entry survived in the
file and every later pass met a dead PID there.

RESIDUAL — Windows. Only an image name is readable cheaply there (a real command line
means a WMI query per PID, and these sweeps ask for every tracked entry), so an
interpreter-hosted adapter reads as `node.exe` whatever names the set holds, and its
orphans are not reclaimed by name on that platform. The image name is still compared
EXACTLY against the same basename set, so the gap can only ever spare a process, never kill
an unrelated one. Closing it needs a per-PID identity Windows can read cheaply, which is
its own change; it is stated here rather than narrowed, because a better name match cannot
reach it. The basename split handles `\` as well as `/` regardless, so a Windows-shaped
argv0 in a command line that DOES get read is not carried whole into an exact-name test.

The Windows synchronous provider fallback uses the same exact-tree cleanup admission as
ACP teardown; its bounds and recovery procedure are in
[platform-compat](../common/platform-compat.md#windows-session-tree-teardown).

All process liveness/kill/PID-file-lock operations in `session.py`, its `session_parts/` owners,
`session_pid.py` and its `session_pid_*.py` owners go through `kiro_crew.platform_compat` so Kiro Crew runs natively on
Windows as well as macOS/Linux. The critical correctness reason is that
**`os.kill(pid, 0)` is NOT a liveness probe on Windows — it terminates the process** —
so every liveness check uses `platform_compat.pid_exists(pid)` (or the tri-state
`pid_liveness`) instead, kills use `kill_pid` / `kill_process_tree`, the PID-reuse
guard reads the parent via `get_ppid`, the managed-agent check authorizes on argv
for every entry (`process_matches(pid, _MANAGED_AGENT_MARKERS)`, with the recorded
`get_process_start_id` token as subtractive evidence only — see "Reclaim identity"
above), and the PID-file locks use
`platform_compat.file_lock` / `acquire_lock` / `try_acquire_lock` (POSIX `flock`
vs Windows `msvcrt`). On POSIX the behavior is unchanged.

## Bytecode-Cache GC (periodic sweep hook)

The desktop app starts every gateway with an empty `PYTHONPYCACHEPREFIX`
(adjacent caches), and a packaged macOS build also sets
`PYTHONDONTWRITEBYTECODE=1` so nothing is written inside the signed bundle
(`website/electron/gateway-env.js`). `<data home>/cache/pycache` holds the PEP 3147
mirror of installs whose gateway kept its bytecode there. CPython only ever adds to
such a mirror, so the periodic sweep in `_cleanup_loop()` owns eviction: it calls
`pycache_gc.prune_pycache` (mtime TTL + oldest-first total-size cap; limits
owned by `pycache_gc.py`) on the maintenance executor, gated to at most once
per `PYCACHE_GC_INTERVAL_SECS` because the prune walks the whole cache tree —
far heavier than the sweep's ~5-minute tick. `_last_pycache_gc` starts `None`
so the first tick after the first session starts prunes pre-existing bloat
(`_cleanup_loop()` is launched by session registration, not gateway start),
and is stamped **before** the prune runs so a failing walk retries at GC
cadence, not every tick. The traversal is anchored to no-follow directory
handles (`O_NOFOLLOW | O_DIRECTORY` + `dir_fd`-relative unlink/rmdir), and
the root is opened component by component from the filesystem root, so a
symlink or junction substituted anywhere — under the cache root mid-walk, or
swapped into a writable ancestor such as `cache/` itself — fails the open
instead of redirecting deletion outside the cache (a legitimately symlinked
ancestor thus makes the prune a conservative no-op); on platforms without
`dir_fd` support (Windows) the prune is a fail-closed no-op. Deleting entries
is always safe: a `.pyc` regenerates on the next
import. The unbounded-growth *input* (foreign interpreters in the agent
subtree inheriting the prefix) is closed separately by the sandbox env scrub —
see [security](security.md) § Conditional Python-interpreter env strip.

## Recovery ladder (`recovery/policy.py`, `recovery/ladder.py`)

Every layer that retries reads ONE schedule. `RecoveryPolicy` is exponential
backoff (`base * 2**(attempt-1)`, base `agent.recovery_backoff_base_secs`=2s,
cap `agent.recovery_backoff_max_secs`=120s) with EQUAL jitter (a delay is drawn
from `[raw/2, raw]` -- full jitter can draw a near-zero delay and hot-loop a
layer whose failure is not transient yet); a server-stated `retry_after` is a
floor, never ignored, and still capped so a hostile hint cannot park a task.
Attempts are counted per unit (`RecoveryTracker`: a slot key, a backend key, a
runtime id, the daemon) and forgotten after a cooldown, so a unit that failed a
day ago starts at attempt 1. The ladder is tried bottom-up and each rung is
bounded; escalation happens only when the rung below exhausted its attempts:

| layer | unit | trigger | cleanup deadline | attempts before escalation | action |
|---|---|---|---|---|---|
| `L1_tool_call` | slot | JSON-RPC error classed `recoverable_infra`: the MCP stub's `-32001 capacity` (with `retry_after_secs`), spawn-queue timeout. Not `backend gone`: the server died while it ran the call, which may have taken effect, so the model gets that error and nothing repeats the call | -- | 3 | re-issue the call: one continuation on the same session (`chat_runner`, below); task stays running |
| `L2_backend` | backend key | `BackendGone`, initialize timeout, breaker OPEN | per-backend shutdown budget (`POOL_SHUTDOWN_SECS`) | 2 | `daemon/replacement.py::_respawn_backend_for_stub` under the spawn gate |
| `L3_acp_runtime` | runtime | `AcpRuntimeDead`, stall past the idle window, `session/new` abandoned | `TOTAL_SHUTDOWN_BUDGET_SECS` + process-tree kill | 2 | rebuild the runtime, `session/load` if continuable; task `recovering` |
| `L4_gatewayd` | daemon | liveness ping failed 3x (neither the fast nor the escalated probe answered) AND no backend progress | daemon drain | one respawn per 600s window (the second escalates) | `GatewayManager._run_watchdog` respawn; stubs reconnect within their 600s budget |
| `L5_gateway` | gateway | none automatic | -- | 0 | ONE notification per escalation; the user restarts. Never a `kirocrew restart`. |

**Where the rungs are recorded.** L1 for the main chat is `chat_runner`'s infra branch (below); for a sub-agent it is `subagent_manager/run_yields.py::_yield_for_infra_retry_impl`, which takes the ladder's delay and parks the run on the dependency coordinator's `mcp_gateway:<class>` scope ([subagent.md](subagent.md)). L2 is `daemon/replacement.py::_respawn_backend_for_stub`: a completed respawn is `record_restart(L2_backend)` + `observe_success(L2, server)`, a give-up is `observe_failure(L2, server)` (the breaker's OPEN cooldown is the wait between rungs; the ladder counts, it does not sleep there). L3 is counted by the sub-agent run when the parent's shared runtime is unavailable (`observe_failure(L3, runtime:<parent>)`; the dedicated process stays the per-run recovery, the runtime's rebuild belongs to its owning session). L4 is the gatewayd supervisor. Distinct from these per-rung attempt counts is `SESSION_RECOVERY_MAX_ATTEMPTS` (3), the IN-PLACE budget for continuing one ACP session on the same runtime — the main chat's tool-stall / stale_recover nudges and pipe-death re-queues and the sub-agent's stop recovery all read it (`acp.types.STOP_RECOVERY_MAX_RETRIES` is its re-export).

Overload never enters the ladder: pressure lowers caps and pauses admission
([adaptive-concurrency](adaptive-concurrency.md)); only a unit that stopped
making progress AND failed an independent probe is torn down. L4 is `pinned`:
its floor/cap (1s/60s) are what the stub's 600s reconnect budget is sized
from, so the `agent.recovery_*` knobs move every layer but that one.

**Where the configured schedule is installed.** `RecoveryPolicy` imports no
config (the MCP stub depends on it), so the two keys are pushed in from outside:
`GatewayOrchestrator._init_subagents` calls `recovery.ladder.configure_default_ladder(cfg)`
on the config the process already holds, and every `default_ladder()`
consumer — the chat runner's L1 branch, the runner adapter's `decide_recovery`,
`task_executor`'s L3 backoff, `kirocrew doctor`'s ladder rows — then reads that
one ladder. That step, not the module table, is what a configured install runs;
the table is the default. It sits in `_init_subagents` because that boot step is
unconditional and precedes the task runner, the dashboard and any chat slot, i.e.
every consumer above. The same step subscribes the `recovery.ladder` applier
(`kiro_crew/recovery_schedule.py::follow_recovery_schedule`), so a saved change of either key calls
`configure_default_ladder` again with the new config: each call swaps in the new
schedule and keeps the attempt counts already recorded, so the next retry of every
layer waits on it, and a ladder an earlier `default_ladder()` already built adopts
the configured schedule rather than depending on boot order. L4 is skipped, being
`pinned`. Two waits outside the ladder reach the same two keys from a config in
hand: a dependency wait through `taskq.dependency.coordinator_from_config`, which
`SubagentManager.apply_limits` moves on a change with
`DependencyCoordinator.set_backoff` (a wait already armed keeps its time), and a
failed store re-open through `taskq_bridge.taskq_arm_reopen(cfg)`, which reads the
config loaded for that attempt. That is why
`kirocrew doctor` prints one number for the knob and not two.

The layers read the schedule instead of holding literals:
`mcp_gateway/manager.py::_RESPAWN_BACKOFF_START_SECS/_MAX_SECS` are
`LADDER.layer(L4).base_secs/max_secs` — the pinned rung, so import time is the
right time to read it — and every doubling goes through
`GatewayManager._next_respawn_backoff` (doubled, capped, jittered). Two sites read
the STATIC defaults at import and therefore do NOT follow the knobs:
`acp/client_timeouts.py::_ACP_RESPAWN_BACKOFF_S` is L3's default base, spent on the single
permitted respawn delay, and `taskq/model.py`'s `recovery_backoff_secs` is the bare
default schedule (deterministic -- the dispatcher jitters when it wakes a row, and
the store orders rows by `next_run_at`, which wants a pure function).
`RecoveryLadder` emits
`kirocrew.recovery.{attempts,escalations,duration_secs,restarts}` and, given a
task id, one `task_events(kind="recover")` row per decision.

**L1 in the chat runner.** `AcpSessionHandle` classifies every tool result
once, at the protocol layer (`classify_infra_error` -> `handle.last_infra_error`,
cleared at turn start): the stub's `-32001` error object or its serialised
text, `class=capacity` + `retry_after_secs`, and a closed set of gateway
`recoverable_infra` markers; a result longer than 2000 chars is a document,
not an error, and never matches. A result whose status is `completed`,
`in_progress` or `pending` never matches either: the stub and the gateway answer
with a JSON-RPC error, which the harness reports as `failed`, so a search that
prints a marker is not a refusal. The verdict describes the LAST tool result, so
dispatching a new tool call clears it: an output-less completion emits no
`EVENT_TOOL_RESULT` at all, and without that clear the consumer would re-issue a
refusal an intervening call had already superseded. It reaches the consumer
through the provider chain, the same three-level shape as
`last_compaction_transient` and never a cached copy: a read-only pass-through
property on `AcpSessionProvider` (from `_handle`) and on `AcpProvider` (from
`_client`), over `LLMProvider`'s `None` default for a provider that does not
classify tool results. Read-only because the handle is the sole writer -- a
caller that could set a verdict could force a tool re-issue.

At end of turn, when the turn ended normally and the LAST tool result was such
an error, `chat_runner` asks the ladder; on
`retry` it shows a notice, waits the jittered delay (`_recovery_delay`, a
module seam), RE-READS the interrupt signals, and only then queues ONE
continuation (`build_infra_retry_prompt`, opening
with `REFUSAL_RECOVERY_PREFIX` -- a capacity refusal is a tool refusal carried
back to the model) that asks for the same call again -- never a verbatim
replay of the user's message, because earlier calls this turn may have taken
effect. The re-read is the throttle-exhaustion fallback's shape and exists for
its reason: the guards in the branch condition were read before a multi-second
wait, and a Stop, a steer or a user follow-up arriving during it resolves while
no prompt is active, so nothing downstream catches it -- the dispatch-point
purge covers the promise-only and post-compaction continuations only. It reads
the LIVE signals (`_should_suppress_requeue`, `_stop_pressed()`, a queued user
follow-up, `_pending_steers`), so it also sees a stop issued on a linked channel
surface, which the slot-scoped generation in the condition cannot. On an
interrupt the re-queue is dropped, the ladder attempt is handed back with
`forget` (a run charged for a retry that never ran shortens the next real ladder),
the slot's own `_infra_retries` bump is given back for symmetry with the one line
that made it -- the landing's settlement clears it either way -- the persisted
"retrying it in Ns" card is
corrected in one line on the dispatch-point purge's trigger split (only a user's
own message takes over; a Stop ran nothing), and the turn LANDS:
`_recovering_infra` stays clear so it settles, saves and resets its budgets like
any other landing. A turn that DID re-queue the continuation is un-landed
(`_recovering_infra`, like `_recovering_promise`).
The wait is counted on the slot's OWN `_infra_retries` (health cause
`infra_capacity`), never on `_transient_5xx_retries`: that one is a live budget
read by the re-prompt gate, the backoff seed and the throttle-exhaustion
model-fallback threshold, so spending it here shortens the next real 5xx ladder,
inflates its backoff seed and brings the swap onto `agent.fallback_model` that
many errors closer -- over a wait the model had no part in. Like the transient
budget it is cleared on a landed turn AND on every arm that ends the turn without
re-queuing.

On `escalate` the runner stops retrying and says so, and marks the run spent
(`_l1_escalated`) -- distinct from `_recovering_infra`, which also suppresses
turn settlement and consolidation, because an escalated turn does land. A landed
turn that RECOVERED calls `observe_success(L1, slot.key)`, which measures the
outage; a landed turn after `escalate`, or after an interrupt during the backoff
dropped the re-queue (`_l1_interrupted`), calls `forget(L1, slot.key)` instead,
so the next user turn gets a fresh budget and no recovery duration is recorded
for an outage that never closed -- an interrupted run never ran its retry, so
nothing observed the dependency come back.

**Every recovery wait of a dashboard turn re-reads its interrupt signals after the
sleep, and WHAT it re-reads depends on what it re-queues.** All three waits on the
exception/settlement path check their guards, sleep a multi-second floor, then
insert at queue index 0. A Stop, steer or follow-up arriving during that sleep
resolves while no prompt is active, and the dispatch-point purge in
`_start_next_queued_turn` covers only the promise-only and post-compaction
continuations -- so each arm re-reads for itself.

| Wait | Re-reads | Handed back on a drop |
|---|---|---|
| L1 gateway-capacity (CONTINUATION, `_turn_ending_chain`) | suppress, `_stop_pressed()`, queued user follow-up, `_pending_steers` | the counted `_infra_retries`; the ladder run is `forget`-ed, not recorded as recovered |
| same-model transient 5xx (VERBATIM REPLAY) | suppress, `_stop_pressed()` **only** | all four per-turn budgets (`_transient_5xx_retries`, `_infra_retries`, `_fallback_candidate_idx`, `_fallback_walked`), byte-identical to the throttle-exhaustion drop arm |
| post-token one-shot (CONTINUATION) | suppress, `_stop_pressed()`, queued user follow-up, `_pending_steers`; a work-ledger wake counts as neither (`person_took_over_cut_turn`) and is requeued behind the continue, as every unread automation steer is | nothing: `_posttoken_retry_used` is consumed BELOW the wait, so a dropped retry never spends the allowance (Kiro's per-user limit needs none while the request limit gate is on); when the continue was a fallback candidate's (the walk moved the session after the one continue hit a capacity or throttle error), the walk state (`_fallback_candidate_idx`, `_fallback_walked`, `_fallback_walk_refused`, `_fallback_walk_server_error`) is reset on the drop, and the sticky `_active_fallback_model` stays |

The replay arm's two exclusions are deliberate, not an omission. It runs on
`not _turn_emitted`: no token and no tool call landed, so a mid-turn correction has
nothing to contradict and the user's request is still entirely un-run -- dropping it
would erase that request with no output anywhere in the transcript. Ordering keeps
both intents instead: the replay goes in at the HEAD, so a follow-up typed during
the backoff runs after it, and an unconsumed steer is degraded to a head card by
`_requeue_unconsumed_steers` in the same `finally`, which dequeues BEFORE the
replay. The throttle-exhaustion arm, which replays the identical message, reads the
identical two signals. Three blocks and not one helper, for that reason: a helper
checking the union would force the replay arm to drop on a follow-up, which is the
wrong answer there.

Every drop APPENDS a correction rather than retracting the pending card. The
pre-wait row carries `TRANSIENT_NOTICE_RETRYING` / `_RESUMING`, which the dashboard
renders as "retrying..." indefinitely; the drop appends `TRANSIENT_GIVE_UP_TEXT`
with `TRANSIENT_NOTICE_GIVE_UP` so the ErrorCard's Continue affordance comes back.

Past the in-turn ladder, a session with no work-item binding whose turn ended on a
provider throttle or a non-connection 5xx is not left at the error card: the dead-turn
choke point hands it to `dashboard/transient_resume.py`, which appends one more pending
row (`meta.auto_resume`) and resumes the chat through `continue_slot_turn` on
`worker_recovery`'s schedule, up to `work_ledger.auto_resume_tries`; a person's message,
Resume press, Stop, close or Pause during that wait wins over it
([learn-cron-dashboard](learn-cron-dashboard.md), "An unbound chat resumes by itself").
The post-token arm's persisted partial is never retracted (append-only).
`_recovery_delay` is the module seam these waits sleep through, so a pin can deliver
an interrupt DURING the wait without a process-wide `asyncio.sleep` patch; the
throttle-exhaustion arm still calls `asyncio.sleep` directly, and needs no seam
because it already re-read after its wait.

## Structured session health (`dashboard/session_health.py`)

`GET /api/sessions/health` classifies every running slot from STRUCTURED state,
in this order of authority: task rows (`taskq.TaskStore`), slot state
(`_ChatSlot.running`, open `_approval_futures`, `_question_pending`,
`_wait_state`, the recovery retry counters, children running for the slot), and
ACP handle liveness (`awaiting_permission`, the in-flight tool and its dispatch
age, `parked_for_secs`, the `_ingress_seq` / text-chunk / thinking-chunk /
transcript progress markers). Each slot is exactly one of `running`, `queued`,
`waiting_children`, `waiting_permission`, `waiting_dependency`, `waiting_input`,
`recovering`, `stalled`, with evidence and age. Only `stalled` is a defect: a slot whose
progress markers have not moved for `STALL_AFTER_SECS` (600s) with no wait
reason and no liveness-oracle `WORKING` verdict (`AcpSessionHandle.last_liveness_verdict`:
the turn's watchdog held off within the last minute because the oracle saw the call work,
so a silent command whose process is alive is `running`). A permission wait is never a
stall however old; a queued task is queue wait, not execution; a long tool call
that keeps producing events is running. The snapshot (`snapshot_state`) is
taken on the loop because it walks live objects; the classification
(`SessionHealthMonitor.compute`), the store read and the log tail run off it.
The `gateway.log` regex scan (`scan_log_for_stalls`) is a SECONDARY source: it
adds evidence to a running slot and is the sole source only when no state
objects are reachable; it never overrides a structured wait. A signature that
follows the `ACP error frame in slot` label (`session_health.RAW_FRAME_LOG_LABEL`)
is provider text echoed into the raw-frame record, so it is not read as a stall.

A retry counter reads `recovering` only while the last progress is younger than
`STALL_AFTER_SECS`; after that the turn is judged like any other, so a retried
turn that goes silent is `stalled`. A scheduled retry wait (`slot_ladder.retry_wait`,
around the retry backoff sleeps, a throttle's included) is not silence: the window
starts when the wait ends. A row the gateway writes to say a turn is silent (the
first-event wait and stuck-turn notices) is not progress either.

The turn's own streamed thinking is progress on every client: each chunk raises
`AcpPromptStats.thinking_chunks`, a number in memory, with no write and no event.
A native child's thinking is not counted, as its text is not, nor is a chunk on a
shared engine that names no session: it may be another chat's.
Known limit: an engine told to show no thinking sends no chunk, so a turn that only
thinks for `STALL_AFTER_SECS` still reads `stalled`.

Payload: `{generated_at, stalled{slot: {reason, since_ts, evidence, age_secs}},
slots{slot: {classification, evidence, age_secs, since_ts, source, native_children?}},
waiting[{kind: slot|task, ..., reason}], recovering[...], queued{available,
count, oldest_wait_secs, by_state}, effective_caps{lane_kind: {effective, ...}},
uncharged{kind: count}, degrade_reason, counts{running, queued, waiting, recovering, stalled},
stall_after_secs, sources{slots, taskq, log}}`. `queued.count` sums
`session_health.TASK_QUEUED_STATES` — the states with nothing executing under
them that a dispatcher picks up on its own, `waiting_infra` included, since
infra capacity is exactly what that row waits for. `/api/tasks/summary`'s
`depth.queued` reads THAT constant rather than a second list, so the two panels
answer one number (`test_api_tasks.py::test_queued_set_is_one_constant_spelled_from_the_model`,
`::test_waiting_infra_is_queued_on_both_surfaces`). The task rows reported under
`waiting` are `taskq.model.WAITING` and nothing else: a live run yielded its
lane slot and its runtime is still resident. `effective_caps` and
`degrade_reason` come from sources the adaptive controller registers
(`default_monitor().register_cap_source(lane_kind, fn)` /
`register_pressure_source(fn)`); `subagents` is read from the manager directly.
Each computation samples `kirocrew.taskq.depth{state}`,
`kirocrew.taskq.oldest_wait_secs`, `kirocrew.taskq.effective_cap{lane_kind}` and
`kirocrew.taskq.pressure_reason{reason}` -- every attribute a closed-set value.

**Refresh signal.** The verdict is not only computed on request. Every
computation goes through `handlers/sessions_parts/health.py::refresh_session_health` (the
one owner of the payload cache and of the signal), which digests the verdict
with `health_verdict_fingerprint` and, when the digest differs from the one last
signalled, broadcasts the WS frame `session_health_changed` with the payload
`{"ts": <wall clock>}` and nothing else -- no slot, no session key, no count, no
classification. The frame says only THAT the verdict moved; a subscriber
entitled to `GET /api/sessions/health` re-reads it, and a frontend-only app whose
manifest does not list that path refreshes the surfaces it can already read
instead of polling an endpoint that answers it with a denial. Two rules decide
what the digest hashes. Every stable field is folded in BY IDENTITY, never only
by count: each slot's classification and `native_children` (written only when
non-zero, so absent and 0 digest alike), which slots are stalled, each waiting
and recovering row's identity and state, the queue's `by_state` tallies,
`effective_caps`, the `uncharged` per-kind tally and `degrade_reason` -- so one
row leaving a state as another enters it is a change even though every count
stands still. Every time-derived reading (`generated_at`, each `age_secs` /
`since_ts` / `oldest_wait_secs`, and the `evidence` strings, which embed ages)
and every detector-provenance field (`sources`, a slot's `source`, a stall's
`reason` label) is left out: a quiet resample is not a change, and which
detector fired is not a different verdict. `stall_after_secs` is a per-monitor
constant whose change surfaces through `stalled`.
`test_session_health_signal.py::TestFingerprintCoverage` records which side of
that line every top-level key and every slot-entry field falls on, pins those
keys to a payload the real `compute` produced, and checks each by mutation, so a
field added to the payload fails a test until someone places it rather than
silently falling outside the digest. The first
computation after process start seeds the baseline silently rather than firing
a refresh at every subscriber on
every gateway restart; a broadcast that fails leaves the digest uncommitted so
the change is retried on the next computation. The frame rides the pre-existing
`sessions` event declaration in `ws_event_scope._GLOBAL_EVENT_DECLARATIONS`
(`events` and `api` are independent manifest fields, which is why the frame must
stay data-free), and delivery is judged per frame by `ws_event_allowed` against
the live scope. Because the verdict also moves with the clock (a turn crossing
the stall threshold, a queue draining, a cap being cut), a WebSocket connection
whose declaration set includes `sessions` runs a per-connection timer driver
(`ws.py::_refresh_health_loop`) that calls `refresh_session_health` at connect
and then every `_HEALTH_REFRESH_SECS` -- the handler's own cache TTL, so the call
is TTL-gated and single-flighted and every declaring socket together costs at
most one computation per interval. The first tick is at connect rather than
after one interval because the first computation in a process is the silent
baseline: a driver that slept first would let a verdict that moved during that
sleep become the baseline and never signal it. A connection that declared
nothing, or something unrelated, runs no driver, and a dashboard user (not
declaration-gated, reads the endpoint directly) drives nothing either. The app SDK's event-declaration map
(`website/src/app-sdk/index.ts`) lists `session_health_changed` under `sessions`
so an app author sees which declaration the frame rides. Tests:
`test/test_session_health_signal.py`.

Tests: `test/test_session_health.py`, `test/test_sessions_health_cache.py`,
`test/test_recovery_policy.py`, `test/test_recovery_ladder.py`,
`test/test_recovery_l1_chat_runner.py`.

## Resource Budget (Gateway Mode)

| Session | Key Pattern | Lifetime | Process |
|---------|-------------|----------|---------|
| User chat | `slack:{thread_ts}` (legacy bare `{thread_ts}` folded) | Idle timeout (60 min) | Own kiro-cli |
| Dashboard tab | `dashboard:{slot_key}` | Idle timeout (60 min) | Own kiro-cli (from warm pool) |
| Cron job | `cron:{job_id}` | One-shot (reset after) | Own kiro-cli (from warm pool) |
| Background | `_bg` | Entire runtime (recycled at 70%) | Shared kiro-cli |
| History extraction | `_consolidate` | Lazy; idle timeout; context recycling | Own provider; replacement can briefly overlap |
| Heartbeat | `_hb` | Entire runtime | Own persistent session |
| Lesson extract | `_bg` | Shared | Shared kiro-cli |
| Subagent | `subagent:{uuid}` | Task duration | Own kiro-cli |
| TaskRunner step | `taskrunner:{task_id}:task{N}` | Step duration (reset after) | Own kiro-cli (concurrency bounded, see below) |
| TaskRunner decompose | `taskrunner:{task_id}:decompose` | Seconds | Own kiro-cli |
| TaskRunner review | `taskrunner:{task_id}:review` | Seconds | Own kiro-cli |
| Warm spare | _(in pool queue)_ | Until assigned | Pre-started kiro-cli |

**Cold-start admission**: `SessionManager._start_sem` bounds provider starts local
to one manager, at `agent.cold_start_concurrency` background permits. A saved change
of it, of `agent.runtime_spawn_concurrency` or of `agent.session_start_concurrency`
resizes both cold-start queues from the new settings (`_on_config_change`,
`PrioritySemaphore.resize`), after taking the host reading off the loop when none was
taken yet, so a change to `auto` is not sized to the floor: a narrower queue admits no
new start until fewer than its width hold a permit, and no start already in is
cancelled. The manager is built on the gateway boot path, so it sizes them
from the cached host reading without probing (the `auto` floor until the reading
exists); the gateway's post-bind sizing task then grows them with
`SessionManager.widen_cold_start_queues` (`PrioritySemaphore.widen_to`, which only
adds background permits and leaves the person reserve as it is). The same task then
re-reads the host's available memory every 60 s while memory, not the cores, sets the
`auto` width (`start_gate_widening`), and grows the queues again each time the width
rises, logging the widths then in force (`Cold-start concurrency widened: …`) whenever
they moved, so a gateway that boots while memory is short does not keep that moment's
widths. The cached reading's memory figure only rises
(`session_start_sizing.refresh_host_capacity`), so no host reading narrows a width and
no width passes what the cores give. `agent.spawn_min_memory_gb` gates sub-agent starts only: for any
other start (a chat, a channel turn, a cron job, the warm pool) these widths' memory
term is the only memory bound at the start gates, and a widened width is the one a
gateway that booted with the memory free already keeps for its whole life, never a
wider one. The memory checks that stand apart from the gates are not touched: while
host memory is critical `resource_status.admission_check` defers background work (an
`every` or `at` cron firing, except a reminder (`notify_only`), which starts no agent; a
task-runner step; a background helper turn), and
`resource_status.prewarm_allowance` lowers the number of sessions the dashboard
pre-warms as memory tightens. A pre-warm is admitted only when the allowance the host
would have once it is up (`prewarm_allowance(start_cost_gb=PREWARM_START_COST_GB)`,
0.5 GB) is at least one, so the re-probe after registration does not end the session
it just started. Between chat signals, `dashboard/prewarm_pressure.py` hands each
resource-pressure sample (every 5 s while tight or critical) to
`trim_prefetches_for_pressure`, which ends unclaimed pre-warms beyond that posture's
allowance, oldest first, through `remove_if_unclaimed` (a claimed session, a running
turn or one with children stays). After a trim that ended a session, or a re-probe that
ended the start it followed, the gateway's `PrewarmHold` (`state.prewarm_hold`) lets no
more pre-warms be live than that allowance until memory has read ample, without a break,
for `PREWARM_REARM_HOLD_SECS` (120 s); an `unknown` reading neither breaks nor extends
that run. The narrower common runtime chokepoint adds
a gateway-wide `AcpRuntime.spawn()` coordinator capped at
`agent.runtime_spawn_concurrency` concurrent spawn + `initialize` handshakes. Both
default to `"auto"`, which `cold_start_sizing` derives from the effective
`session_start_concurrency` width for spawns: half of it, floored at the old
fixed 2 and capped at the measured 8 (session start width 4 or less gives 2, 8
gives 4, 16 gives 8), and for `_start_sem` the start width itself, floored at 4
and capped at 16. On a backend whose chats share processes
(`limits_off.shares_processes`, positive identity) `auto` leaves `_start_sem` a
barrier only (`limits_off.UNLIMITED` permits, still drained by the identity
sweep); Kiro CLI, Claude and every process-per-session backend keep main's width,
and so does a cold start on such a backend on a sharing gateway, and any start once
sharing is turned off live (the gate never shrinks): it also holds a
permit of a second semaphore at main's width (`cold_start_sizing.unshared_permit`,
keyed on the provider's own backend, sized at its first such start and widened wherever
`widen_cold_start_queues` widens `_start_sem`). It takes that permit first, so a start
still queued on it holds nothing the identity sweep's `drain` waits for.
On the sharing backend every start
held it from before its spawn until its MCP servers reported, a join to a running
shared process included, so a burst of joins queued 8 at a time (64 chats: 31 s of
a 63 s first token). An explicit integer still bounds it. Authoring,
interactive, background, shared-runtime, and unpooled callers therefore share the
same expensive-start bound even when they bypass this manager or a worker pool.
Queued cancellation returns the permit, and runtime startup retains its existing
subprocess cleanup on cancellation or failure. Both queues are ordered by start
priority: `get_or_create(..., start_priority=)` names it and defaults to
BACKGROUND (rule: `kiro_crew.start_priority`). `_start_sem`
(`session_allocation.new_cold_start_semaphore`) carries a reserve on top of the
background width that only a FOREGROUND start may hold, and the identity sweep's
barrier is `_start_sem.drain()`. The claimers, the guarantee and its bounds:
[acp-client](acp-client.md) § Session-start gate.

**Agent budget (active work)**: the start gates bound how many sessions START at
once; the agent budget (`kiro_crew.agent_budget.AGENT_BUDGET`, one per gateway
process) bounds how much agent work RUNS at once. A slot belongs to a session key
and is held from the claim to its release: `get_or_create` and `open_task_session`
take it before anything else (`claims._budget_claim`), so a claim waiting in line
holds no session, no process and no MCP server, and `release` ends it.
`try_acquire` counts its lease without waiting. A Kiro Crew sub-agent run
(`run_lifecycle._run_impl`) holds `subagent:{id}` for its whole run. A background
one-liner (`run_bg_oneliner`: a title, a nav label) holds none: it is short,
tool-free and runs on the shared background runtime, and a turn that waits on one
must not wait for a slot. A lifecycle lease
(`mark_lifecycle_lease`) gives its own claim back (`give_back`), and its one later
release does nothing: an idle listening life is not active work, and another turn's
claim on the key keeps its count. A key owes at most one such release however often
it gives back, and only that holder's release uses it up (a failed claim of another task
ends its own count, `end_claim`), since a channel member re-claims and gives back after each clear or
reset but releases once. A lifecycle holder's active turns (`set_lifecycle_turn_active`) take no claim
either, so the budget does not count them: a channel agent's turns can run past
the memory the limit read. A won-race retry the same task makes inside one claim (`_BUDGET_CLAIM`)
counts nothing. The limit is not a setting: the slots held now plus the slots
free memory buys (`subagent._available_memory_gb`, cgroup-clamped, less
`RESERVE_MB`, over `SESSION_COST_MB`, the measured cost of one more active session
on KAS), fixed when read and re-read every 30 s. The gateway's budget never reads the host
on its event loop: a reading past its age has the next one taken on a thread, one at a time,
while the line goes on from the last (`AgentBudget._refresh`), and only a claim that finds
none, or one older than 60 s (`STALE_SECS`: the first claim, or the first after an idle
time), waits for it, at most 2 s (`READING_WAIT_SECS`; then the last reading serves, or the
floor with none). Free memory already excludes
what running sessions use, so their slots are added back rather than counted
twice. At or below main's danger line (`resource_status.resolve_memory_lines`'s critical
figure, read with the free memory by `fabric_engine_capacity.EngineCapacity.below_line`) agent work has
no floor: a claim that is neither a person's nor a conductor's own is not granted past
the slots held at the reading, until it has waited `LOW_HOLD_SECS` (1,200 s, the lease
table's own bound), after which it meets the ordinary limit. Above the line, and for a
person or a conductor always, it never falls below `MIN_SLOTS` (4) and has no fixed ceiling: it never
rises past `machine_slots`, what the whole machine buys at the same price
(physical memory, or the lowest cgroup limit agents run under when lower, never a cap on
the gateway alone, less `RESERVE_MB`),
so a slot held whose session has not yet taken its memory, and so is read again as
free, cannot admit more turns than the machine holds (256 GB: 2032 slots; 16 GB:
112). A held slot WEIGHS one session, except a lean one: a claim whose session's
record carries only Crew's minimum and the servers it was given (`worker_mcp_selection.record_price` is
`lean_price`, carried by the claim for its whole wait: template `kirocrew-worker`, no Bot, an
`mcp_selection` that names its servers or none, a grant's included, read through `selection_of`, which the
KAS start mounts from by `session_scope`; the start on KAS; and the placement's own
answer for that record, `chat_sharing_ineligible_reason` asked with its memory mode,
Bot (its scope known from that record, as the placement's `member_scope_of` reads
it), harness and session-environment choice, empty), while its engine
shares chats now (`engine_shares_now`, read by the budget from memory each time it
weighs the claim, at a direct grant and at every pass of the line: chat sharing on
in the live config, the last KAS start's own readiness answer for the default
pin, `chat_runtime_sharing_fabric.last_kas_ready`, True, and an engine key without the work
folder: on macOS, where the key holds it, a lean claim weighs whole) weighs
`LEAN_SESSION_COST_MB` (20, the most a dispatched worker took at any hold of three
32 GB host runs, 200 to 1000 workers: 19.5 MB PSS) over `SESSION_COST_MB`, plus `SERVER_COST_MB` (16) for each server the worker names
or was granted (`agent_budget_price.lean_weight`), never more than a session that keeps every
server. The 16 is a Bot worker's 198 MB peak less a lean session's 20 over the 11 servers it
mounted, so a grant never moves a worker to a whole slot by itself. A sub-agent run's claim (`subagent_manager/run_lifecycle.py`, at child priority) weighs lean
on the same terms only when `worker_mcp_selection.subagent_can_be_lean` reads all of: its
parent's runtime is KAS (positive identity), admission planned the run onto that runtime
(`_admitted_shared`, the manager's one sharing plan), its record keeps `()` with no grant,
and Kiro Crew's servers are the gateway's (`crew_servers_shared`, the test `record_price`
makes); asked once per run off the loop, from the live config snapshot (no config load).
A sub-agent measured 10.1 MiB at 1,000 live and 19.3 MiB at the highest sample at 100.
Anything else, or anything unreadable, weighs one slot. A sub-agent whose start turns
dedicated weighs its whole price before its process launches (`AgentBudget.weigh_whole`,
called from `_ensure_dedicated_start_priced_impl`): `ENGINE_COST_MB` (three slots) when
the backend it starts on is KAS, by positive identity (`start_backend.dedicated_on_own_engine`,
the run's `SubagentInfo.start_backend` that its claim is priced on), since a sub-agent's origin
is never pooled and its dedicated session holds a KAS engine alone; one slot on any other or
unreadable backend, where a backend outside the sharing one already carries main's price from
its claim. A lean slot and a whole one are raised to that price: the claim keeps its slot and
waits in line, in the child's own class under a key that borrows from nobody, for room for that price, at
most `_DEDICATED_TOPUP_WAIT_SECS`
with the start clock paused, and then takes it over the limit, so an admitted run is never
ended for room. The learned cap counts no turn as ended for it, and does not hold that wait:
the placeholder is no model turn, so only memory and a fresh throttle hold it. This wait runs
inside the run's execution deadline (`agent.subagent_timeout_secs`), as the dedicated top-up's
own memory wait already does, so it can take up to 60 s of the run's time. A first child that borrowed
a whole parent's slot and whose start turns dedicated stops borrowing the same way: it takes
a slot of its own at that price under that rule, and the parent's slot is the parent's to lend again.
A borrower that stays on its parent's shared engine keeps borrowing. A
claim that is not a conductor's own, whose KAS session the placement
keeps on an engine of its own, weighs `ENGINE_COST_MB`: a dispatched worker whose
record reads a refusal in `limits_off.OWN_ENGINE_REFUSALS`
(`worker_mcp_selection.record_price`, registry mode included: a refusal readiness can
never change, priced when the claim joins the line), and any claim
`turn_class.own_scope` keeps apart (KAS by positive identity, read for a session with a
Bot pin from the harness that pin runs on, `crewmate_harness.pinned_backend`, as its
start resolves it, and for a Bot's own session with no pin from its member route,
`mate_worker.crewmate_worker_backend`, both through `worker_mcp_selection.runs_on`, so a Bot pinned to another harness weighs one slot, and
`record_price` reads its refusal on that harness too; an origin in
`SHAREABLE_ORIGINS`; and a gateway whose KAS engine the placement refuses by structure,
`limits_off.refused_by_structure`, read on the engine of the session's own pin, such as
an engine below the sharing floor or an engine no KAS start has
read as sharing yet (for a Bot pin, `crewmate_harness.route_pin`, that pin's engine),
where the count limits stay lifted and every pooled-origin claim, a bound worker included, holds
an engine of its own; or a fact in memory keeps the session apart: a remote workspace, a working
directory of its own, Shared Crew's hard mode, an incognito or temporary chat; a step that borrows its
run's slot adds no charge). Whether a
pin's engine shares is read in that one place: `own_scope` is asked on the loop when the
claim is granted, not when it joins the line (`turn_class.engine_price`, which
`_budget_claim` and a workflow pool worker's turn in `workflows/agent_pool.py` hand the
budget; a price that raises weighs an engine). A record that is not lean carries no
readiness of its own, so before the first start notes the pin's engine, on an engine noted
not sharing, or when the price raises, it weighs an engine; once the note says the engine
shares, no claim on it weighs an engine, waiting or held: a claim that waited through the
note is weighed by what is known then, and a held claim granted an engine's weight on such
a price weighs its price's floor (one slot, never lean; two for a record that keeps every
server, below) from the next pass of the line
(`AgentBudget._reprice`), and its price is then dropped; a sub-agent keeps its parent's process and
its price. The harness a claim is priced on is the one the configuration names when
it is asked (the gateway's, or the Bot pin's), not the one a session's running process
started on: after a live edit of the gateway harness or a Bot pin, a session whose
process still runs KAS can weigh one slot, and one still on another harness can weigh
lean, until that process ends (`test_bot_pin_claim_price.py`, the live-edit cases). The cost
is 384 MB (three whole slots: a dedicated engine measured about 317 MB,
main's chat with no custom MCP server about 340) over `SESSION_COST_MB`, the price a
dedicated KAS sub-agent takes too (above). A bound
worker's KAS record that keeps every server of its spec (no `mcp_selection`: a
template no default narrows; a Bot's own worker takes the default, `takes_default`,
and is lean as a plain worker is, `LEAN_TEMPLATES`) reads `PRICE_EVERY_SERVER`, and its claim, while its engine
shares, weighs `EVERY_SERVER_WEIGHT` (2 slots, 256 MB) instead of one; a held engine
claim of that record re-weighed by `_reprice` drops to that weight, not to one slot
(`turn_class.engine_price` hands the budget the price as `_EveryServer`, whose `floor`
the budget reads). A non-person claim whose session runs outside the sharing backend
(a Bot pinned to Claude, `spawn_run backend=codex`, a crewmate pin; `chat_runtime_sharing_fabric.SHARING_ON_BY_DEFAULT`)
weighs main's `agent.subagent_cost_gb` in slots, 4 at the default 0.5 GB, a whole process
(`agent_budget.main_price`, from `turn_class.engine_price` and the sub-agent's own claim), but only
where the gateway's memory limits are lifted (`limits_off.gateway_lifted(HOST_MEMORY)`) and its chats
share: on a Claude or Codex gateway main's own guards stand and a claim keeps one slot, and a
claim whose backend is unknown (no config snapshot yet, a crewmate
pin that cannot start) keeps one slot too. A person's claim is charged the same prices (an engine of its own, a process outside the sharing
backend) but asks for one slot only (`AgentBudget._asks`), so a price never makes a person wait: the rest
stands over the limit if need be, and a person's overdraft carries its price into the next readings' warm
charge. Measured on a 32 GB host with default settings: a Bot's 300
workers each took up to 198 MB of the agents slice's working set while their first
turns ran (about 119 MB idle), 94 MB of it the 11 per-session server launchers its
engine starts for the home's servers; at one slot the budget admitted 194 and the
slice's `memory.max` killed an engine. At two slots the machine ceiling holds 115 such
claims (230 slots), 115 x 198 MB plus the slice's 1.5 GB base staying under that host's
25,245 MiB `memory.max`. A worker that names its servers keeps one launcher per name and pays
`SERVER_COST_MB` for each. **A Bot's engine is not priced (debt).** A Bot's own worker is priced as a plain
worker is. On a harness in `chat_runtime_sharing.BOT_SHARING_BACKENDS` Bots share the
pool's engines (`trust_scope_for` leaves the Bot and store out of the key), so
a Bot's worker fills shared engines and its engine is covered as a plain worker's is. On a
harness outside that set each Bot keeps engines of its own, and no claim prices them: the
budget sees one only at its next free reading (`agent_budget.LIMIT_TTL_SECS`). The sizes
below are the KAS engine's from the 32 GB records (about 315 MiB idle, about 9 MiB a
worker beyond it); an engine of a harness outside the set is not measured. One Bot whose
burst fills its engines is covered by its lean claims' margin, 20 MB charged against about
9 MiB used, about 11 MB a claim: 300 workers carry 3,289 MB against 1,260-1,890 MiB of
engines past the first, 1,000 workers 10,989 MB against 4,725 MiB. Many Bots each starting
a first worker inside one reading, on a harness outside the set, are not covered (one
reading, an empty budget; real = 315 MiB an engine plus 9 MiB a worker):

| host | Bots x workers | charged MB | real MiB | unpriced MiB |
|---|---|---|---|---|
| 32 GB | 1 x 1 | 20 | 324 | 304 |
| 32 GB | 10 x 1 | 200 | 3,240 | 3,040 |
| 32 GB | 30 x 1 | 600 | 9,720 | 9,120 |
| 8 GB | 1 x 1 | 20 | 324 | 304 |
| 8 GB | 10 x 1 | 200 | 3,240 | 3,040 |
| 8 GB | 30 x 1 | 600 | 9,720 | 9,120 |

`test_worker_lean_claim.py::test_debt_a_bots_engine_is_not_priced`
pins this. What would close it: price the engine where it is created, not where a worker
claims. With the
operator's switches off a session weighs one slot (a Bot pinned to KAS included); a
session on another harness weighs one slot, as before. `in_use`
is the sum of the weights; a claim is admitted while `in_use` plus its own weight
fits the limit read as above, so the free reading and the machine ceiling price a
lean holder at its own cost and a held-but-not-grown lean slot is still bounded by
the ceiling. With no lean holder every decision is the whole-slot one. A person's
claim and a conductor's own are never lean; a person overdraws when a person's slot
(weight 1) does not fit. Where no free reading stands behind the ceiling (the macOS
branch, an unread reading while `HOST_MEMORY` is lifted) a lean claim weighs 1: the
price was measured on Linux. The record read rides the claim's one thread hop
(`turn_class.classify_claim`), cold or with the class cached: a persistent session
has no in-memory carrier, so the record is read from its durable metadata line each
time. That hop runs on the default executor: alone a cached lean claim took 0.18 ms
median (0.30 ms p95), and a burst of 1000 at once took 369 ms of wall time on a
32-thread executor, about 0.4 ms a claim, while one other hop waited 225 ms behind
it (measured on a desktop with a one-off script; the same burst on a cold class without this change
takes 210-250 ms median a claim). Lean only for a session bound to a work item: the
binding the turn class reads. What rules lean out is decided on the loop first and takes no hop for it: a
conductor's own class, a key that is not a dashboard chat slot's (only the
`chat-N-T` slot key, bare or `dashboard:`/`dashboard_`-prefixed, can be lean: a
workflow step, a task, a sub-agent or any key form not recognised weighs one slot,
even when it carries a worker's record) and a backend override that is not KAS. A
kept class with no binding may predate the bind (a dispatch creates, then binds,
then seeds), so the hop reads the binding again and refreshes the kept entry, which
also hands the fair share the binding sooner. A worker-template session with no
item (a `session_create` worker no dispatch bound) weighs one slot, though its record
carries the same empty selection: any session's `kirocrew-worker` child that names no
server records one (`takes_default`), so the record alone does not tell the two
apart and the item binding does. On a 32 GB test host (default
settings) the whole-slot width stopped 1000 dispatched lean workers at 230; the lean
price admits them (model: lowest MemAvailable 10.4-13.2 GB). The person burst:
a lean claim takes the lean price only while it fits under `min(machine ceiling,
slots held at the reading + free - PERSON_BURST_SLOTS)` (34 slots, 4352 MB: the
largest measured person burst, a probe set of three new chats with every server, an
MCP call and a browser read that raised the working set 4312 MB in about 30 s);
past that line the same claim weighs 1 and is decided as a whole-slot claim, so it
is never refused what a 128 MB claim would be given, and a machine whose free
reading never holds the burst (8 GB) decides exactly as before. A claim that weighs
more than one slot (an engine of its own, or a sharing claim that keeps every server)
fits that same line, not the limit, while a free reading stands (`AgentBudget._line`,
read by `_fits`), floored at `MIN_SLOTS` and never above the limit: background claims
with an engine of their own or every server leave the person burst free in the
reading. Every claim of one slot or less, every person's claim and every conductor's
own claim (neither ever carries a heavy weight) decides against the limit as before.
With no free reading (macOS, an unread host while lifted) a heavy claim fits the limit,
the machine's size there; on a host whose reading never holds the burst it fits
half the limit, at least `MIN_SLOTS` (on an 8 GB host 3 engines of their own at once in
registry mode and 5 every-server claims where chats share, against 6 and 13 before this
line, model), so heavy claims still run beside other work. A heavy waiter held only by its line
(it fits the limit) never holds back a waiter of one slot or less behind it that fits, as a
throttled or capped waiter does not, and a waiter the walk leaves in line never ends it:
a child behind it whose parent has a slot to lend still starts (`AgentBudget._wake`, one walk that asks each waiter's
price once a wake, plus once more for a fairest pick that is not the head, which is judged by its own throttle and limit); claims heavier than a slot keep their order among themselves, and
waiters full at the limit keep theirs. A claim heavier than the limit itself (a 3 GB
process on a 4 GB host) runs alone: it is granted once nothing else is held
(`AgentBudget._fits`), and holds nobody back until then. So it
waits while lighter claims hold `in_use` above its line less its weight, with no bound:
lighter claims that keep arriving keep passing it. On the 32 GB host in registry mode
(`memory.high` 23,667 MiB, about 380 MB an engine) this holds 41 engines at once instead
of 52, and a person's claim then fits without an overdraft; with sharing (only
`memory.max` 25,245 MiB, 198 MB a Bot worker) 87 every-server claims instead of 109, and
107 instead of 115 after a reading 5 GB too low (model,
`test_agent_budget_heavy_line.py`). On a 16 GB host
(scaled from the 32 GB host, model) the line holds 382 lean workers with MemAvailable at
2.9 GB at the worst sample, where without it 677 took the host to -0.9 GB. A slot's
weight is fixed when it is granted and given back as granted. The `queued` line
keeps `(in use N of M, K waiting)` in whole numbers (`in_use` rounded up, the limit
rounded down) and appends `weight W, lean L` after it. Limits that remain: a person's burst larger than the measured
one, and non-lean memory that arrives after admission (a per-chat server copy a
gateway starts at its first call, 341 MB for puppeteer), are not covered; after a
grant is dropped the record reads lean again while the per-chat copy can live until
the session closes; the readiness answer is as old as the last KAS start, so claims
admitted between an engine going unshareable and the next start recording it are
charged 20 MB and land on engines of their own (about 257 MB each at rest); a start
whose engine turns out to queue chats (`runtime_spawn_entry.spawn`: the harness's
`spawn_engine_shares_chats` not True after a fallback) is placed after its claim and
keeps an engine of its own too. The 32 GB rows founded 3 worker engines for 1000
workers. After a gateway restart the readiness answer does not exist until the first
KAS start records it, and that start runs after its own claim: the first wave of
claims (up to the whole-slot width) is granted whole-slot and stays so until those
turns end, since a held slot is never re-priced; a claim still waiting when the
answer is recorded is weighed lean at the next pass of the line. No wake is added
for the answer: a claim waits only while a whole slot does not fit, and a lean slot
then fits under the lean line only once a slot ends or a reading raises the limit,
each of which already passes the line. Not lean by the record or the config: a non-persistent memory mode, a
Bot, chat sharing stored off, KAS machine mode (its readiness answer is False). The free reading sees each such session's memory at the next
reading. On macOS the available reading is not used on any backend, lifted
`limits_off.HOST_MEMORY` or not, since it read a Mac with memory to spare as nearly
full (a Claude or Codex gateway's background work was held near 4 at a time) and
counts a running session's pages as available; the width there is `machine_slots`
(per machine size, and what else bounds a batch there with no CPU class:
[resource-protection](../../architecture/resource-protection.md), row `macOS memory (none)`),
and main's own guards on such a gateway still read it. Linux and Windows readings size it on every backend. A reading that
could not be taken (`agent_budget.NOT_READ`: no probe on the platform, a failed
read, a reader that raised) is not a low one: while `HOST_MEMORY` is lifted the
width is then `machine_slots`, or no width limit when the machine cannot be read
either, and a cgroup level whose usage is unreadable is left out of the reading
(`measured_only`) instead of counted as zero headroom. Where chats do not share
(`HOST_MEMORY` not lifted) an unread host holds the line at `MIN_SLOTS`, as before.
A measured reading, however low, sizes it. The line is a person's work
(FOREGROUND) first, then a conductor's own turns, then a person's own sub-agents
(`PRIORITY_PERSON_CHILD`), then the sub-agents of any other parent that holds a slot when they join
the line (`PRIORITY_RUNNING_CHILD`: a lean worker lends no slot, and its turn may be waiting for that
child), then other children, then background work. A person's
own sub-agent is one a person's turn spawned, depth 1: `agent_budget.person_child`
reads, at the spawn's first entry, that the parent is no sub-agent, the budget is
on, and the turn holding the parent's permit (the one asking) made its own claim
as a person's turn (`session_parts.claims.person_turn_holds`: each claim records
its class on the claiming task, which is the permit's `turn_owner`). A key flag is
not read, so a wake that claimed while a person's turn ran reads its own class when
it runs, and a person's message that claimed while a wake held the chat reads a
person's. The answer is written once, by `SubagentInfo.person_child`'s default,
which reads the latch `agent_budget.admitting` holds on the admitting thread for
the synchronous `spawn_impl` call only; a task, callback or thread that call starts
reads False. Every re-entry (queue drain, the store's accept, a claim, a memory
read, a restart survivor, a Retry) carries it; the durable row carries the key
only when it is true, and a row without it reads False and is never read again
from the parent. A cron, reminder, monitor or report wake of the same chat, a
conductor's or a Bot's own turn, a spawn no turn holds the permit for, a
sub-agent's own sub-agent and a workflow step are not a person's. A person's sub-agent is
agent work like any child: the learned cap and a throttle hold it, it never
overdraws, and the first borrows its parent's slot. A person never waits on
a full budget: up to `PERSON_OVERDRAFT` (8) person turns run past the limit at
once on slots no running turn gives up, so nothing is interrupted, and an
overdraft slot that ends frees no room for the line. A message cron run's session is
not held by a full budget either, as on main: cron runs get their first `CRON_SEATS`
(8) slots, all runs together and in weight, whatever the line holds
(`cron_wake_fabric.take_seat`). Those slots count in `in_use`, so the line waits for
their room and no holder is ended; with a person's overdraft they are at most
`RESERVE_MB`. A run past them waits in the ordinary line, at or below the danger line
a run that came due waits `LOW_HOLD_SECS` like other background work, one someone asked for
now ("Run now", `kirocrew cron trigger`) starts at once, as on main, and a throttle holds
both; none of that wait counts against its wake deadline
([learn-cron-dashboard](learn-cron-dashboard.md), *Queue time and the wake deadline*).
Background work that has
waited `BACKGROUND_PROMOTE_SECS` (120 s) is served as a child's, so a stream of
children cannot starve it; it stays behind the sub-agents of parents that hold a slot. Who is a person is the start's own source
(`StartPriority`): a message the user sent in the dashboard or a channel, or an
approval the user answered; a worker a conductor seeded with `session_send` is
background, the conductor's own reply to its user is not. The same order reaches
the gateway's CPU (`kiro_crew/cpu_lane.py`): the turn-build admission
(`executors_fabric.PriorityAdmission`, `EMBED_ADMISSION_WIDTH` wide: 6, or fewer on a host whose embed pool is smaller) and the session-start projection lane
(`cpu_lane.to_thread`, 4 wide) serve a waiter whose work a person waits on first,
(in the turn-build admission a background build in line for `executors_fabric.BACKGROUND_TURN_SECS`,
5 s, takes the next slot, and the next late one only once everyone it passed is served, so
a person waits for one more build at most, `test_runtime_fabric_priority_admission.py`),
and a person's start projection does not wait in the start lane at all: the lane
only bounds how many background projections share the interpreter with it. While a person waits on a turn's claim and prompt build (a dashboard turn at FOREGROUND, counted from `_turn_admit` to the `prompt_built` mark in `_run_chat`, or a channel message a person sent, `cpu_lane.person_turn`, from its admission by the Shared Crew gate (`channel_fair_admission.run_admitted`; the wait there is not counted) until `cpu_lane.end_person_window` right after `build_message` in `messaging/dispatch.py`), no new background build on either of those paths, or on the memory and recall admissions, starts, nor does a new `work_dispatch` batch start (`BACKGROUND_WIDTH_UNDER_PERSON` is 0, `cpu_lane.background_place`). The window ends before the stream, so a person's own sub-agents and workflow steps, which start mid-stream, are not held. A second window, from the same admission of a FOREGROUND dashboard turn to its stream's first event (`cpu_lane.person_frame_open` / `person_frame_close`), holds only the sliced slot-list pass, at most `THREAD_HOLD_MAX_SECS` per list sent ([learn-cron-dashboard](learn-cron-dashboard.md), `state_parts/slots_push.py`). Beside 300 starting workers a person's new-chat claim took 0.59-1.47 s and its prompt build 0.27-0.54 s at width 2, and 0.20-0.47 s and 0.05-0.09 s at width 0 (alone 0.15 s and 0.05 s); a 64-step workflow and 64 sub-agents started beside a person sending a turn every 5 s finished within 1% of width 2, and 300 workers within 2%: every runnable thread takes an equal share of the interpreter lock, the event loop's included, so every background build beside the person's slows it. A background build takes its place BEFORE anything a person's build also takes: `executors._run_admitted` and `acquire_embed_admission` wait at the gate first and take the memory, recall or background admission slot after, and a task holding a reserved slot is not held at either gate until it hands the slot to its build (`cpu_lane.hold_unheld`). Taking the slot first made six worker builds hold all six memory slots while waiting for the person, whose build waited 60 s for a slot and failed `memory_unavailable` (1 conductor and 300 workers). The wait at this gate ends at `THREAD_HOLD_MAX_SECS` (2 s), as a held thread call's does. Builds already running finish; with the runtime fabric off there is no CPU lane. The loop's default executor applies the same width (`cpu_lane.ThreadGate`, `executors.configure_default_executor`): while that window is open for a person's or a conductor's turn (a conductor's opens once its claim raises it to FOREGROUND, `_turn_admit`, so it covers its prompt build), a call submitted from a task marked background (`cpu_lane.set_priority`: a background turn, a session open, a batch start) waits until the window ends or a place frees, in order, holding no pool thread, and never past `THREAD_HOLD_MAX_SECS` (2 s). One piece of background work (what one `set_priority` marks, its child tasks included) is held at both gates for `THREAD_HOLD_TOTAL_SECS` (5 s) in all: a start makes 30 to 70 such calls one after another, and with 64 busy chats some window is always open, so a cron's session took 180 s to open against 40 s on main. Each start of a `work_dispatch` batch is one such piece (`work_dispatch_batch.start_items` marks it as it begins), and its worker's session claims and first turn are pieces of their own: a start makes about 48 such calls, so one mark for a batch of 200 is used up within ten seconds of the batch's beginning, and the calls of every later start then run beside the person. While 200 workers started on four CPUs a person's first word took 1.7 s in an open chat and 4.1 s in a new one on average with a mark for each start, against 2.7 s and 8.8 s with one for the batch, and the last worker began 2% later; with ten conductors dispatching 20 workers each it began 6 to 9% later. A start is held while it has its board's lock and its turn among that board's reports too, and the reports behind it yield with it (18 s the longest seen, of the 30 s a worker waits for its answer): with one conductor's 200, starts that waited for the person before those two and then wrote unheld made a person's first word 21% slower in an open chat and 41% slower in a new one, for a last worker that began 2% sooner. A task nobody marked (an HTTP request from the person's own browser) is never held. Neither gate holds the start of a chat its owner just opened or cleared (`cpu_lane.PERSON_PLACEMENT`), nor a background start a person's message has joined (`_wait_for_joined_start` calls `cpu_lane.person_waits_on`): the turn that would hold it is the one waiting for it, and a start makes about thirty such calls in a row, so a message sent 2 s into its chat's own pre-warm waited 64 s against 3.4 s on main. Such a start keeps its BACKGROUND place in every queue. An engine's reader and its exit watch carry no class at all, nor does work on an engine that the first to ask starts and every chat there waits for, such as the watch that ends a stuck one ([acp-client](acp-client.md), `cpu_lane.outliving_task`). Nor does the cron timer's next tick, which a finished run's own task arms (`wake_timer._arm_timer`): a tick that waits starts its due jobs late. A session-control audit row a background turn writes is held at neither gate (`caller_access._sel_off_loop`, `cpu_lane.run_unheld`): it names the time it is written at. Other work nobody waits for keeps its turn's class: the audit row of a request an engine session refused, declined or let through by itself (`session_handle_permissions._audit_handle_reject`, `session_handle_elicitation._audit_elicitation_decision`, `kas_approve_for_me._spawn_audit`) and of a channel session unbound (`SessionMap._emit_unbind_audit`) is written up to `THREAD_HOLD_MAX_SECS` late, and an auto-nudge loop that a background turn armed (`autonudge_service.timers._arm_timer`) wakes its own slot late by what is left of that turn's 5 s. The account check before a claim keeps the class of the turn that began it (`account_identity._check_before_acquire`), so a person who joins one a background turn began can wait up to about 2 s for it. Neither gate holds a call made while its task holds a lock a person's claim also takes (`cpu_lane.ClaimPathLock`, the session registry lock `SessionRegistryState.lock`): a background start registers its session under that lock and awaits thread calls inside it (the scratch-tree record, the start crumb), so a held call there made the person's claim wait on the lock for up to the hold bound (300 workers: claims of 3.9-4.1 s against 0.15 s alone). Beside 300 dispatched workers (no model) the pool threads held 58% of the gateway's lock; with the gate a person's turn on an open chat took 0.38 s against 1.02 s.

**A person's build takes a free slot where it stands.** With the Runtime Fabric on it takes
no place at the background gate above, and when a slot is free and nobody waits for one it
takes that slot in the step it asks in, with no task and no return to the event loop
(`executors_fabric._free_slot`): each return costs it 10 to 30 ms while the gateway is busy.
One that has to wait is counted in line from that step, so a later one never passes it.

**A turn waits for a free descriptor.** With the Runtime Fabric on, `_turn_admit` looks whether
the gateway can open four more files before it reads anything for the turn
(`dashboard/fd_room_fabric.py`), and waits at most a minute while it cannot. One shared
engine that dies of a descriptor shortage sends all its chats back at once, and each of them
could fail on its first file with "send again" (7 to 20 turns in a one-minute shortage with 64
chats, 0 to 10 with the wait: a turn past the check can still meet it).

**Turns sent to one engine together are prepared one after another.** With the Runtime Fabric on,
`_turn_admit` lets a turn a person sent wait for its place in the order of its chat's engine
(`dashboard/turn_order_fabric.py`), because preparing it is work for the event loop's one thread: of
thirty turns prepared side by side even the first is ready late. The engine takes `BUSY_TURNS` (4)
side by side, as many as share one when chats are opened together, and those that come then go in
one by one, the chat with the least history first; one with a MiB of history or more yields only to
those that come within `YIELD_SECS` (10 s) of it. Preparation runs from the save of the message and
its in-flight mark until the prompt is built, before the person's hooks (`_person_wait_over`); a
turn that stands still holds the others up for `HOLD_SECS` (1 s) at most, a Stop ends its wait at
once, and the end of the engine ends it for all. A turn that still waits when a stopping gateway
closes memory ends as one whose claim comes too late (`SessionClosingError`): without an error row,
so the next start says that the restart interrupted it. No order begins while more than
`OTHER_TURNS` (25) turns run on the gateway's engines, and when a turn comes, every turn goes that
waits for an engine with less than two thirds (`MOST`) of those in preparation and in wait: then the event loop's thread is
what all of them wait for, and it gets through them sooner side by side. A background turn, one that
waited in its chat's own queue and one whose claim has to open its session take no part, and no
second queue stands in front of an engine, which keeps up with the prompts once it adds a history in
one pass. Measured with such an engine, the median and the slowest first word: 30 chats of 2,000
rounds 5.4 and 6.0 s side by side, 3.4 and 4.8 s in order; 30 chats of 20 rounds 3.9 and 4.5 s, then
2.5 and 4.3 s; a short chat that comes 2.5 s after 30 long ones 3.4 s, then 1.7 s.

**A turn's start reads in one trip.** With the Runtime Fabric on, `_turn_admit` asks what the start
of a turn has to know from disk in one hand-over to a worker thread (`turn_facts_fabric.prepare`):
the agent's bindings, the chat's execution record and saved sandbox floor, the default model, who is
signed in, and the hooks of the open session. Each later step takes its own answer through
`turn_facts_fabric.ask`. It takes one only for the same question with the same arguments, in the
turn's own task, while the session and the chat's memory mode stand as they were read, and until the
turn waits for anything; in every other case it reads for itself, as with the fabric off. So what a
person changes while a turn waits counts for that turn, and no answer is kept from one message to
the next. A turn that waited for its session, or claims another one, reads what it still asks in one
trip more (`look_again`); one that has to write the chat's record does so in the trip that reads what
comes after it (`record`). Only the store the turn's text is written from is the one it was admitted
on, however long it waited (`as_admitted`), for a switch of agents is refused while a turn runs.
After a quiet minute the claim waits for a reading of the host (`AGENT_BUDGET.fresh_reading`), so the
turn waits for that one before its trip.

The trips run on threads of their own (`mc-turn-facts`), because a project's disk can hang: twelve of
people's turns and four of background ones at once; the others wait in line and hold no thread. A
person's trip never stands behind a background one (`executors_fabric.run_admitted_on`). What several
questions of one trip need is read once for them (`turn_facts_fabric.once`): the decision about the
folder's hooks with its scan, the person's own hook files, and one walk of the agents folder. That
walk is made before the agent's file is read, so a file saved after it counts as changed and a hook
from it widens nothing (`hook_event_governance.hook_origin`).

**The steps of a turn's start that read no file stay on the loop.** With the Runtime Fabric on, a step
that reads no file and takes no lock is not handed to a worker thread, which would hold the
interpreter for as long and answer later: the judgement of the chat's name (up to 64 characters), the
reply language, the message as a linked channel is shown it (up to 4,000 characters), the prompt's
time limit, and the blocks of a prompt that names no picture and no stored upload
(`turn_facts_fabric.names_no_file`). The reply language and the time limit follow the config the
gateway runs on (`config.live.snapshot`). Pinned by `test_turn_facts_in_place_fabric.py`.

**What a message to an open chat still waits for.** Four hand-overs to a worker thread: the save of
the person's row with the mark that its turn runs (`turn_marker`), the trip, the text
(`_turn_build_prompt`), and what of the machine's memory the engines may take
(`batch_guard.refresh_feeding`). A private chat has five (its record is in memory alone and each turn
writes it) and a Bot's eight (its harness notice, and a memory of its own that is opened in two). A
turn after a quiet minute, or one that waited for its session, has one more. Pinned by
`test_turn_facts_trips_fabric.py`.

**The start projection.** A KAS session start's projection lives in `acp/harness/kas_projection.project`, a function of a `ProjectionRequest` and the data home. `KasHarness.session_extras` runs it in a worker thread through the start lane (`cpu_lane.to_thread`, above), inside one `build_reuse.in_one_build`.
Whose work it is travels in `cpu_lane.PRIORITY`, set by the turn from its
`StartPriority` and by a session open from its own; anything else is background.
Nested work cannot
deadlock: a key recorded under a parent (`note_parent`: a sub-agent under its
chat, a task step under its run) is that key's child (nothing else is: a task
holding one key that takes another takes a slot of its own), and a parent lends each slot it holds to one child at
a time, and a borrower lends on its borrowed slot to one child of its own, so every
waiting parent, at any depth, always has a child running. A slot that weighs lean (a
dispatched worker at `LEAN_SESSION_COST_MB`) lends nothing, because its price covers its
own session only: its children take claims of their own and wait in line ahead of other children and of aged
background work (`PRIORITY_RUNNING_CHILD`), so a lean parent that waits on a queued child holds its slot
until the next one frees. A borrower whose lender
ends first takes the borrowed slot as its own (over the limit if need be), so a turn
that spawns a sub-agent and ends cannot run sub-agents on no slot. A Crew workflow run
takes one slot at start (`WorkflowRunner.run`, key `wf-run:{run_id}`; see
[workflows](workflows.md)), as the child of the session that launched it. Its step
and worker keys are its children: one borrows its slot, the rest take their own. A key
recorded under a run stays the run's child when it opens on its chat's process
(`claims_fabric.open_task_session` notes the chat; `note_parent` keeps the run). A KAS
engine's own sub-agents and a KAS workflow's steps run inside their parent's turn
and slot.
A reading never hands out the same room twice: each slot granted and each engine founding in the last
`WARM_SECS` (120 s, the spawn gate's settle window `_SETTLE_AFTER_SECS`) is taken off the free memory a reading
shows, because until its memory is resident the reading counts it free again (width is rebuilt as in use plus
free; on an 8 GB host 20 restarts took 20 of 21 slots and then founded 10 engines on the same room). A grant's
charge goes with its release. The cost: a grant already resident is charged twice until its window ends (32 GB,
1,000 lean workers: about 1.7 GB against a lowest free of 8.6-10 GB, no start held; 8 GB: 20 whole claims take the
whole room for up to 120 s, so a ramp there is slower). The free figure the budget keeps, and so `report()`'s
`free_mb`, the resource-status budget line and the forecast, is the reading less this warm charge. Engine
foundings draw on the same room ([runtime-ownership](runtime-ownership.md), "A founding priced on the agent
budget's room"), and `report()`, `forecast()` and the grant path read the same net figure.
`agent_budget.hold(key, *, parent, priority, lean, own_engine)` holds a key's slot for a block:
parent link, lean price, acquire, and release on exit, a raise or a cancel. While the budget is
disabled it does nothing. The budget runs only with the runtime fabric on; it has no switch of
its own.

**When a chat's early start leaves the session to its turn**
(`claims_fabric.get_or_create`, fabric on only). An early start (`chat_turn.eager_spawn`) is let in wherever a
claim is let in at once, past whoever waits for a throttle, a cap or a heavy claim's own line. Where it would
wait in the line it raises `SpeculativeResumeRefused` (`AgentBudget.acquire`'s `or_raise`), which counts as no
failed start, and the chat's turn opens the session. Two kinds of `speculative` claim wait there all the same: a
start a person is about to wait on (FOREGROUND, or `focus_resume`), and one that is no early start (a
compaction's restart, a Run click), since no turn would open the session in its place. An early start that has
its place and finds the chat's turn claiming the session ends the same way (`_turn_claims`, asked right before
each allocation, also the second one after a shared engine's death). A turn that claims after that look joins
the early start, except a person's turn on a fresh BACKGROUND start: that turn opens a session of its own, as
with the fabric off. `waiting` in `state()`, `report()` and both log lines of the line counts sessions, each once
however many claims it has there.

**What a start waits for** (`kiro_crew/start_waits_fabric.py`, fabric on only). Each wait notes itself on
`AgentBudget.waits` for as long as it lasts: `slot`, `memory` or `rate_limit` in the budget's line
(`budget_wait`, asked at each read), `engine` in the lease table's `_park`, `seat` for a ledger dispatch at
its conductor's session cap (`work_dispatch_batch._wait_for_a_seat`). The chat's slot row carries it as
`start_wait`, absent while nothing waits and always with the fabric off; the sidebar row and the open chat
show a sentence for it where "Thinking" would stand. `seat` is the exception: the dispatched starts wait on
their own task while the conductor's turn may be working, so a wait of its own start wins the field, and the
dashboard says `seat` only on an idle chat's row, never over a running turn's status. For every other kind the
turn is in flight but has not started (`sessionLane.ownStartWait`), so no surface shows or counts it as running:
a conductor's worker says what it waits for (see [crew-mode](crew-mode.md)). It stays live work for the board
lane, the close gate and Pause all, as a turn in fair admission does. A waiting sub-agent has no row, so it counts in its
parent row's `subagents_queued` with main's own reasons. A wait that opens or ends pushes the slot list
(`dashboard/start_waits_push_fabric.py`). A `seat` wait ends on the close that frees the seat, not on a
timer: `_close_slot`, a returned seat and any slot list whose keys changed wake it, and
`SEAT_RECHECK_SECS` (30 s) covers only a cap raised in the settings.

The budget is also the one central memory report: `AgentBudget.report()` is `state()`
plus the last reading's `free_mb` (what agent starts may still use above `RESERVE_MB`,
in whole slots; not available memory), `read_age_s`, `lean_line`, `lean_room`,
`lean_priced` and `held_by`. `lean_room` is what the grant path itself admits at once
for new parentless lean background claims (`_fit_now`, the rule `reserve` grants by).
While a learned cap is on it gives no number (`lean_room`, and the forecast's `fit` and
`wait`, are `None`; `held_by` is `learned_cap`): each wake re-reads the cap, sweeping
parked turns and admitting waiters and resumers, which a read-only forecast cannot follow.
Otherwise none while any account's throttle holds (a forecast names no account, so one
account's hold forecasts none for all; the grant asks the claim's own) or anyone waits; else each at its price,
lean under the lean line and a whole slot above it, up to the limit.
`lean_priced` is false where a lean claim weighs a whole slot (no free reading, or no
lean claim has yet found an engine that shares chats); then the room is not called lean
starts. `held_by` is the first hold the rule meets past the room (`throttle`, `width`),
not the only one, and `None` while room is left; `learned_cap` says only that a cap is on. One `_fit_now` call builds a
report, and `forecast(n)` derives its figures from that report. No line names what a
waiting start waits for or what ends the wait: they run in turn. Not foreseen:
a reading older than `LIMIT_TTL_SECS` that the claim re-reads; the forecast says 0 while
a heavier start waits, though a lean claim may pass it (the line's fair share and aged
promotion reorder it too); a parent's lent slot (a sub-agent's first child); a
person's or conductor's claim; the sub-agent manager's count cap (`subagent_auto_max`,
or `max_subagents`), which queues starts past it whatever the budget's room; and the
batch start lane (`work_dispatch_batch.BATCH_START_WIDTH` starts at once, each begun once no
person's turn is being built). The forecast line says it is
the agent budget's room and that those two are separate and may queue some starts. It is built from what the last `limit()` left and reads
no host file, so any thread may build it; only loop code refreshes the reading (an
acquire, the re-check while the line waits, and `GET /api/spawn/adaptive`, which
returns the report as `budget`). The `[RESOURCES]` line reads it on every context
build, and the `resource_status` tool prints it with its age from that route's fetch,
beside every host line and guidance its own probe prints
([context-management](../../architecture/context-management.md)). `forecast(n)` answers
by the same rule how many of *n* lean starts asked for now fit and how many will wait
(the tool's line says heavier starts fit fewer); `POST /api/spawn` and
`POST /api/work-ledger/dispatch` add it to a reply only when the request sent
`forecast_n`, which a start tool does on a wave's first request only
([subagent](subagent.md), [session-control](session-control.md)).

**Parallel step throttling**: TaskRunner bounds concurrent step sessions with a
semaphore sized from `taskrunner.max_parallel_steps` (default `0` = automatic,
via `compute_max_subagents`; a positive value can only lower it). There is no
start stagger and no CPU-load guard. [taskrunner](taskrunner.md) owns these
facts.

## Compaction Race Handling

In-place compaction (both backends) keeps the `_sessions` entry healthy:
a concurrent `get_or_create()` reuses it, queueing on the session
semaphore behind the compact, then continues on the compacted session.

Only a recycle tears the entry down — the kiro-cli failure recycle inside
`_compact_in_place`, or the rotation method (`soft`) when it is configured —
and each runs under the turn semaphore that the attempt
already holds, never after releasing it. That is load-bearing: releasing
first and re-acquiring for the recycle leaves a gap a queued turn wins, and
that turn is then dispatched into a kiro-cli still finishing its compaction,
receives the late `completed` status instead of an `end_turn`, and hangs
holding the semaphore until the prompt timeout.

The recycle records the
exact session object under teardown in `_recycling` (distinct from
`_compacting`, which is just the trigger dedup gate): `get_or_create()`
skips reuse only when the map still holds that exact object, then
cold-starts fresh — a healthy replacement registered under the same key
during the teardown is reused normally, never overwritten. The recycle
pops by object identity — if a racing cold-start already replaced the
entry, only the old session object is shut down; the fresh replacement
and its session_map entry survive (the old provider is still reaped so
its process never leaks).

A failed `/compact` whose key holds no session at all is not a compaction
failure. A close (`remove`) popped the session and shut its provider down, so
the stream died with the process. That arm returns `"absent"`, next to the
user-Stop arm and checked after it, with no warning, no failure callback or
`CONTEXT_COMPACTIONS` count, and no recycle: the close owns the shutdown, and a
recycle here would shut the same process down a second time. A key that holds a
DIFFERENT session takes the ordinary failure arm, because that replacement did
not reap the held session and `_restart_held` still must; the claude arm
(`keeps_session_across_compaction`), which recycles nothing, returns `"absent"`
quietly for a closed OR replaced session (the key no longer holds the one it
compacted), with no cooldown and no reinjection mark either.
