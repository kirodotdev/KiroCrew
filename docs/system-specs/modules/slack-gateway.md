# Slack Gateway Module

## Overview

The Slack integration (`kiro_crew/slack/`) connects KiroCrew to Slack via Socket Mode. DMs are routed through ACP to kiro-cli with real-time streaming and interactive tool approval.

Independently scheduled agent runs admit their exact execution key as durable
work before provider allocation, publishing its privacy mode in the canonical
session execution record. Single and sequential-agent paths share that
admission, so first-turn child creation does not require a dashboard slot or a
previous transcript. A damaged committed mode refuses allocation; a key prefix
alone never grants a mode. Origin-chat injection keeps the chat's own policy.
Cron execution binding is published off the event loop before mode admission
and provider allocation, using the run's already captured execution context.

Startup wires memory objects behind one gateway-lifetime in-process barrier.
Both dashboard and API-only servers receive the orchestrator's existing context
builder. Post-bind workflow initialization uses that same object for essentials
and store-bound context; it does not construct a second memory stack or add
pre-bind memory reads.
After the dashboard binds, one tracked worker activates pending V1 and V2 restores before opening any memory database or
markdown/FTS store. It clears a previous gateway's cached handles, initializes the
already-wired Global store and rebuilds FTS before releasing memory access.
The gateway awaits that task before arming cron, heartbeat, automatic
memory work or channel transports. The cron timer waits for no app: only a run of an app's
own job waits, for that app (app-kit-platform.md §7.5).

**Ready, and the one barrier behind it.** `start_dashboard(restore_in_background=True)`
returns once the chats on screen are back (`dashboard/tab_restore.py`, `wait_for_screen`),
at most `SCREEN_WAIT_S` (2 s) after it began to wait, and the gateway emits
`KIROCREW_READY`. Every other chat comes back after that (history.md "What the restore
builds, and in which order"). Right behind the ready line the gateway announces itself
(`after_ready.py`): the dashboard's address on the terminal
and the browser's auto-open, which a person waits for. Then `run` waits at one barrier,
`_wait_for_saved_chats` (`saved_chats_barrier.py`), until every saved chat is back. All that
works without a person starts behind it: the MCP share pass, the install repair, the
sub-agent queue, cron, heartbeat, loops, Slack and the channels, the update checks, and the
server's own part (`server_runtime/start_around_tabs.py`, `_start_after_tabs`: the search
index and the other quiet jobs, the MCP probe, the healthy-boot mark, the resume of the
chats a restart cut). So none of it meets a chat that has no slot yet, and none of it takes
the CPU and the disk the chats need. The enabled apps and a few other jobs that need no chat
start earlier, behind the start's own passes (history.md "What the restore builds, and in
which order"). Two more things happen at the barrier: the garbage collector, off until then,
comes on, and the steps that only report or repair something beside the running gateway start
(`_start_after_ready`).

- A stop asked for during the wait ends it, and the shutdown stops the restore first
  (`tab_restore.stop`), before it records the running chats and saves the open ones. The
  in-app restart and Slack's `/kirocrew restart` do the same. The chats that were not back
  stay in the open-tab registry (session.md "Requests naming a tab the startup restore still
  owes").
- A restore that failed for good ends the gateway with exit status 1
  (`RESTORE_FAILED_EXIT_CODE`), so a service manager starts it again. A gateway that ran on
  without schedules and channels would look like one that works.

`test/test_tab_restore.py` and `test/test_ready_before_every_chat.py` pin this. What grows with the home and nobody waits for goes to the quiet queue instead
(`dashboard/quiet_queue.py`, below). In a home with saved open tabs the address and the
browser come before the ready line: `start_dashboard` calls `on_page_ready`
(`dashboard/page_open.py`) once a page can sign in and list those chats, while their
restore goes on. A staged start has said both by then, from the list it answers with
([The staged start](#the-staged-start)). A home with no saved tabs, and a headless gateway, open nothing early. Persisted
Crew work and restored legacy
channel agents resume after the same wait. Agent-backed dashboard turns shield-wait on
the same task at their central admission seam before identity, provider or
metadata work. A cancelled turn therefore cannot cancel preparation or record
the transient fence as a failed turn. The bound dashboard remains available for
status and recovery while preparation runs; its memory content operations
refuse access until the pass settles. A journal or
activation failure is recorded against that canonical store, and the worker
continues restoring later stores. Once the pass completes, healthy Global,
named V1 and private V2 stores become usable independently. A Global restore or
initialization failure fences only Global and skips its migration; private
repair and automatic backups of healthy member V2 stores still run. Structural configuration or worker
initialization failure can keep the whole preparing fence closed.
Failed-store context, HTTP, direct/cached store handles and backups refuse with
a named reason; HTTP returns `503` and `code: store_unavailable`.
Store status, backup listing and cancellation remain available for owner recovery.
Failure preserves the journal and prior data. Owner backup and cancellation
responses report `activation_failed`, `restore_error` and `restart_required`
for the affected store, even when its journal parses or has been cancelled.
Cancellation does not unlock that store in this gateway; a subsequent restart
retries recovery before access. Once the preparing pass completes, an owner can
stage a known-good backup for a failed store, including when its current database
is unreadable. Staging validates ownership and the backup without opening live
memory, and retains the existing pending-journal lock. It does not clear the
failure fence or activate that copy until the next restart. Preparing, stopped
and structurally failed gateways still refuse new staging.
The failure map is process-local and lasts only
for that gateway. V2 product store users hold a shared POSIX admission lock outside the replaceable directory; restore activation requires the exclusive lock. Windows relies on native open-handle replacement refusal. This does not claim coordination with arbitrary external writers that bypass the product protocol. A stopped worker
closes any late handle before its barrier is released and cannot release a
successor gateway's barrier.

**The quiet queue.** Five jobs of a start take CPU and disk the first page needs, so
`dashboard/quiet_queue.py` holds them (`run_when_quiet`) and runs them one at a time, in this
order: the session search index with its warm-up, the member event-log reconcile, the
knowledge orphan sweep, the owner-only mode sweep, and the browser auto-setup with its warm
connect. The queue starts when every saved chat is back (`quiet_queue.start`), in the API-only
server at ready. The first job starts `AFTER_CLIENT_SECS` (3 s) after the first dashboard user's
socket connected, counted from the queue's start when the page was open before that, or
`NO_CLIENT_SECS` (15 s) after its start when no page connects. `ALL_STARTED_SECS` (60 s) after
its start the queue is over and whatever it still holds starts at once, so a busy page, a job
that never ends and a headless gateway all leave every job started. A start whose chats
could not be brought back starts none of them: it ends, and the next start runs them. A job
asked for before the queue starts, also between ready and then (`quiet_queue.hold`), is held;
one asked for after the queue is over, or on a state that is not
starting, runs at once. A stop releases nothing. The MCP overlay apply, the MCP probe and
the engine install are not in it: resumed chats wait for the first, and the healthy-boot
marker for the second. `test/test_quiet_queue.py` pins the moments, the order and the cap.
Work with an order and a pace of its own runs beside the queue from the same moment
(`quiet_queue.when_idle`, `IDLE_NO_CLIENT_SECS` (5 s) when no page connects): the start of the
apps nobody has asked for ([app-kit-platform](app-kit-platform.md) §7.5).

**The MCP probe lets a person go first** (runtime fabric on,
`dashboard/cautious_boot_fabric.py`). The start's own round of the probe starts a process for
every local server, so it asks no further server while a person waits for a first word: their
dashboard turn until its first stream event, or a channel message until its prompt is built.
Then it goes on where it was. A chat made less than `NEW_CHAT_SECS` (3 s) ago counts as a
message on its way, also one the page makes by itself, so a new chat in which nobody writes
holds the round for that long. A start with neither a message nor a new chat holds nothing.
The hold also ends for whoever needs the answers (`GET /api/mcp`, a caller that joins the
round), at a stop or a restart, which asks no server it still held, and `HELD_MAX_SECS`
(10 s) after the first server was held. A server with no stored tool names
(`mcp_tool_names_store`) is never held, nor is a probe somebody asked for.
`run` does not wait for this round when the gateway serves the page: Slack connects beside
it, and the background session and the warm pool start once the share pass is applied
(`sessions_may_start`). The healthy-boot marker waits for the whole round, the hold included.

A start holds nothing, and Slack connects behind the round, where a chat begun too early could
lack something for its life (`agent_sdk/start_answers_fabric.chats_need_the_answers`):

- A configured role runs on a harness other than Kiro Agent
  (`kas_bundle.kas_selected_for_every_role`). Such a harness may mount a server by what its last
  check since this start said (`acp/mcp_relay_launch.py`): on Antigravity one broken server that
  no check has found ends every turn of the chat. A harness picked for one chat is not seen.
- A PreToolUse hook is on one MCP tool. Until that tool's server has listed it, such a hook asks
  on the whole server, or on every tool when it gives the tool's bare name, and a chat keeps the
  rules it began with. In a dashboard chat the owner's grants still answer that ask
  ([security](security.md), "Batch-guard grant"); a channel chat would show a card for each call.
- A `hooks.auto_deny_tools` rule is on one tool of a server that an agent file grants whole. The
  server's other tools keep a grant of their own only once it has listed them
  (`operator_deny_grants.sibling_tool_grants`, [governance](governance.md)), so a chat would show
  a card for each call to them.

`acp/fabric_kas_hook_coverage.a_rule_reads_tool_lists` decides the last two over the hooks of the
Hooks page, of the user's hook files and of the project folders whose own hooks run (the folders
Crew recorded as on, and the Bots' workspaces), and over every agent file at the user level. It
does not see a hook on a server no start has heard from. A folder on a network drive that does
not answer costs the start `CHECK_MAX_SECS` (5 s), and it then waits for the round as well
(`chats_can_do_without`). The grants a hook holds back and the tools a chat keeps loaded need no
wait: until a server has answered, they come from its stored names (`known_tool_names`).
`test_cautious_boot_person_first_fabric.py`, `test_gateway_start_mcp_round_fabric.py` and
`test_kas_tool_names_before_probe_fabric.py` pin this.

**Agent specs at start.** The rebuild re-derives every generated spec's grants under
this start's governance ceiling, so no reader may see a spec before it is done. It begins
by taking each app's approved set and its owner's disable out of the app's own folder
(app-kit-platform.md, "Import and backfill"), whichever services this start brings up.
`_init_services` hands it to a worker thread (`_begin_agent_specs`) and builds the
services that read none beside it. The steps that need its result run after it, in this
order, on one tracked task (`_settle_agent_specs`): the rebuild's report with the
launch decision, first-run setup and the check that the required specs are on disk; last
run's MCP overlays set aside, once the rebuild has read which servers they route; the
app crons reconciled, once first-run setup has seeded the admission policy; and the
session manager's provider factory, whose fallback model is the rebuilt spec's.
`_agent_specs_ready` is the one wait for all of it. `start_dashboard` makes it before
the Kiro readiness warm-up and built-in adoption, the first child and the first other
writer of the same files; the API-only start makes it before its server is built. Both
are ahead of the first answer of the whole application, so no request, session, MCP probe,
app or worker sees a half-written spec (a staged start answers a few requests earlier, and
none of them reads one). Until the last step the session manager has no provider factory and
refuses every session start (`SessionManager.install_provider_factory`). The built-in
skill sync waits for the rebuild and first-run setup, which read and prune the folders
it rewrites, and then for the end of the server's start (`_server_start_over`, set also when
that start failed, and not when a stop ended it): it walks every skill folder on worker
threads, and beside the steps before the first page it took 0.08 s from that page with 20
chats and 0.11 s with 2,500 (M2 Mac). Neither READY nor the page waits for that sync, which on
a version's first start still copies every skill then. A whole-install export and a Replace
import shield-wait on the same gateway-owned task after authentication, owner authorization,
and archive validation, so cancelling the request cannot cancel the sync. A memory-only
export, Merge import and preview do not wait. A session does: an agent process reads the
skill folders once, as it starts, and a session's first prompt lists them once. So
`_init_services` hands the sync to `SessionManager.hold_starts_for`, and `get_or_create`,
`get_subagent_runtime` and `start_pool` let nothing start before it is done, for 20 s at most
(`_START_HOLD_SECS`); a sync that takes longer costs one such wait, and a warning.

A failed rebuild is reported and the start goes on; any other step that
raises stops the start at the wait. Two kinds of rebuild do not overlap, and
`_begin_agent_specs` waits for them in place. The first of an install creates the first
crewmate, whose private memory store the barrier above refuses. The other loads whole
packages, and two threads that enter the same packages at once can each hold a module the
other waits for, which fails one of the imports: `spec_rebuild_imports.enters_packages`
names the homes it happens on (a `hooks.auto_deny_tools` pattern, registry mode, a ceiling
from central distribution). On every other home that module loads what the rebuild needs on
the loop first, and the rebuild's thread imports at most single modules of loaded packages
that wait for no other import, such as the OAuth client of a connected server.

After successful memory readiness, one gateway-owned repair loop visits the
active Global store and cached named V1/V2 stores in round-robin order every 30
seconds on the background memory executor. Each visit revalidates readiness and the
named store's declaration and ownership, uses only an already-ready backend and
repairs at most 16 missing vectors per memory kind using existing bulk pacing.
Bounded cursor pages move past failed rows and wrap for retries. Later seeds,
queued writes and model reconciliation therefore receive repair without a
restart. Successful pages append to the resident native index instead of rebuilding and writing the entire index on every page. Shutdown stops new visits and fences late embedding commits. The loop
waits for Global's boot migration and full repair sweep before visiting that
store, never opens a store and adds no per-member task or model load. V1
retrieval, admission, decay, consolidation and capacity behavior remain
unchanged.

The first heartbeat after memory becomes ready schedules a tracked background
backup pass for every active memory store: the default store first, then declared
named V1 stores and active member V2 stores.
Existing per-store backup freshness prevents duplicate copies across
restarts; later checks retain the daily cadence at tick 30 modulo 1440. A large
store does not delay subsequent heartbeat ticks or idle-session checks.
Only one backup pass belongs to a heartbeat service at a time. Shutdown signals
its worker to finish at most the current atomic copy, then skip pruning and all
remaining stores. Stopping the async waiter never resets that worker's stop flag.
Automatic backup enumeration excludes archived, unbound private stores.
Manual all-store backups visit the same set. Archived files
and backup listings remain available for owner inspection; restore requires an
active exclusive binding and there is no archive reattachment UI.

Explicit member deletion and committed package-agent pruning release that store's
SQLite handle, FAISS/scoring arrays and markdown/lesson caches off the event loop.
An in-flight construction cannot republish a handle across the cache's eviction
generation. Existing files and rollback copies remain intact; recreating a member
receives a fresh store identity. Superseded restore trees remain outside automatic
`backup_keep` retention and require explicit owner cleanup. Their UUID names and
file timestamps do not establish completed recovery or safe deletion order.

During operation, member cron jobs, linked DMs, nudges and completion injections validate
their own recorded memory identity before acquiring a provider. Completion
injections use the parent conversation's memory; delegates keep their target's
member-scoped memory for the delegated run and retries.

Memory-operation refusals retain their named recovery reason in channel replies,
but pass through the shared credential/exfiltration and local-path redactors
before truncation. Both native Slack and its transport dispatcher apply the same
protection as Discord and Telegram. Native Slack sanitizes the accumulated reply
before final rendering and conversation persistence; an operating-system error
must not expose its data-home path to channel readers.

Native Slack uses the dispatcher's `_is_control_message` predicate before
Shared Crew capacity admission. Bang commands, including owner-only `!yolo off`,
and modifier-only messages keep their sender checks without waiting for model
capacity. An OPTIONS answer (`interpret_commands=False`) is never a control here
and waits for capacity. A privacy-modified prompt still needs capacity; model messages enter
the full handler after admission, including its channel-policy checks.

Native and transport Slack dispatch resolve persisted agent/project overrides
off-loop. Only the event loop updates the live override maps, retaining a newer
command or completed hydration that arrived during the read. Both dispatch paths
recheck thread ownership after hydration and store admission before provider
allocation. Unlinking returns to the canonical Slack conversation; pinned answers
retain their asker. Transport also retains its privacy-boundary owner check.
Cached overrides keep the existing synchronous no-I/O fast path.

**Thread parent for a new Slack-born session.** A reply can open a Slack-born
session (`slack:<ts>`) in a thread it did not start: the owner answering an
agent's `send_message(session="slack")` DM, a reply in someone else's channel
thread. When that session is fresh and its transcript
has no user or assistant row yet, both dispatch paths read the thread's first
message once (`slack/thread_parent.py`, via `SlackClientOps.fetch_message_detail`;
the native path asks through `slack/handler_runtime/turn_context.py`):

- The model gets it only as `thread_parent_text`, inside the fenced,
  injection-screened `[SLACK THREAD CONTEXT — UNTRUSTED DATA]` block. A parent
  matching an injection pattern stays withheld there.
- The transcript gets one `notice` row above the reply, attributed to its author
  (the posting app's name, else the user's real name), which the dashboard draws
  as a notice card with its line breaks kept. A `notice` is display-only
  (`history_projection.DISPLAY_ONLY_ROLES`): it is outside `RECALL_ROLES`, and
  `recent_with_provenance`, memory consolidation and auto-skill detection skip it,
  so no replay, recall, compression or memory pass hands it to a model.
  Consolidation still moves its offset past the row. An injection-matching
  parent's text is withheld from the row too, and the row's text goes through the
  prompt block's marker neutralizers. Incognito and temporary sessions get no row.

A cron claims the thread it posts, so a reply under a cron post runs in the
cron's own session (`cron:<id>` or `cron:<id>:<run>`), not a Slack-born one. That
session is reset after every run, so on a fresh one the transport path reads the
parent for the same fenced block whatever the transcript holds, and records no
`notice` row (`thread_parent.is_cron_owned`).

On these dispatch paths, a reply in a dashboard-linked thread and a Slack-born
session with prior turns fetch and record nothing.

A reply typed in a dashboard-linked thread still names that thread on every
turn, as a Slack-born turn does (`slack/handler_runtime/turn.py`):
`dashboard/chat_turn/prompt_assembly.py` hands `build_message` the slot's
`channel_id` and `thread_ts` with `include_channel_history=False` and no
`thread_parent_text`, so the prompt's `[SLACK THREAD CONTEXT]` block names the
thread and the agent can read it with the Slack tools. An engine that holds the block
is not sent it again ([context-management](../../architecture/context-management.md),
`THREAD_SLOT`). Only a turn whose words
came from that linked channel gets the ids; a turn typed in the dashboard, or in
another channel, gets none. A first turn that still holds a pending thread
parent keeps the parent block instead.

A NEW dashboard session can also join a thread it did not start: the challenge
link's re-open flow posts `slack-link` with the thread's `thread_ts` and the
challenge token's `msg_ts` (the reply that hit the challenge). When `msg_ts`
differs from `thread_ts` and the session holds no conversation yet,
`dashboard/chat_slack.py` (`_seed_thread_parent`) reads the thread's first message
from Slack with the same `fetch_thread_parent`; the request carries only the
timestamp, never the parent text. The read happens only in a channel the bot
already reads for its owner: the `channels` policy admits Slack inbound and the
channel (`channel_refusal`), and the channel is tracked or is the owner's own DM.
Any other channel is not read. The read runs after the link lock is released,
within a few seconds, and each decision writes one SEL row
(`chat.slack_link_thread_parent`). The session's turns hand the parent to
`build_message` as `thread_parent_text` in the same fenced block, with
`include_channel_history=False` so the channel's buffered messages are not added,
until the session holds a reply, and only while it is still linked to that
thread. The `notice` row is the same `transcript_notice` text, appended through
the slot (`append_and_surface`) so the open tab draws it; incognito and temporary
sessions get no row. Without `msg_ts` the link reads nothing.
The transport path persists the user's row at receipt, so it builds the prompt
with `exclude_last_n=1`; otherwise the history fallback replays the reply as the
thread's history.

**Thread replies since the last turn.** Every turn that arrives as a reply in a thread, on either dispatch path (natively through `slack/handler_runtime/turn_context.py`), reads the thread's replies with one `conversations.replies` call (`slack/thread_replies.py`, via `SlackClientOps.fetch_thread_replies` with `oldest`/`latest` bounds) and hands them to the model as `thread_replies_text`, inside a fenced `[SLACK THREAD REPLIES — UNTRUSTED DATA]` block. A session with no turn in the thread yet sees every reply before the one it answers, its own app's included. A later turn sees only replies after the message its last turn answered (remembered in process), or after this app's newest reply in the thread when that is not known, and leaves out this app's own replies. It also leaves out each message a person steered into a turn that landed (`slack/midturn.py` calls `thread_replies.note_steer`): the agent read it in that turn. The thread's first message and the current message are never in the block. Of the replies that one 200-message page returns, it keeps the newest 20, 1,500 characters each and 8,000 bytes together, with a count of what was left out of that page. A reply's text is Slack's plain `text` copy, except when that copy is marked incomplete (empty, a generic Block Kit placeholder, or ending with the `, with interactive elements` tail Slack appends when block content was left out, as it is for a streamed reply with a table) and the reply carries `blocks`: then the blocks are rendered in order by `_extract_blocks_text` (`slack/events_block_text.py`), so the table keeps its rows, in place, as `Fruit | Color` lines, and the copy minus its tail is the fallback when the blocks render nothing. A complete `text` copy is never replaced: the renderer knows no `header` block and skips section fields, so another app's card keeps its full text. Each reply is redacted, a reply whose text or author name matches an injection pattern is withheld whole and audited, and the block's markers are neutralized. The watermark moves only after a turn whose read succeeded has landed, so a failed read is asked for again next turn. This is context only: which messages the bot answers is decided before it runs.

**The contract's thread rules.** `config/prompt.md` tells the agent that every
thread reply reaches it as a separate message, so it never claims it cannot see
thread content. That bullet sits in a `{{SLACK_BEGIN}}` span, dropped only for a
session no person reads (`sections.no_person_reads`: a sub-agent's or a workflow
run's own, while no dashboard tab shows its key), because almost any other
session can be bound to a thread after it starts. The Resume button on the Home
Tab, `/sessions` and the DM `sessions` keyword links whichever listed session it
names, a task run's, the CLI's or another channel's included
(`interactions._handle_resume_choice` → `set_slack_link`), and the thread's
replies then run in that session (`transport_dispatch._resolve_thread_owner`).
A dashboard key is fed by a linked thread, a Channel Conductor thread or a Bot
chat, and a reply under a cron's own post runs in the cron's session
(`thread_parent.is_cron_owned`). The bullet after it, that thread messages from
other people are untrusted data and only the person addressing the agent gives
it instructions, is outside the span and reaches every session
([context management](../../architecture/context-management.md), §2 item 5).

## Architecture

The gateway runs no kiro-cli probe at boot. Every KAS spawn runs Kiro Crew's own
engine (`acp/kas_route.py`), and a stored `"kiro"` reads as KAS at config load
(`agent_sdk.backends.backend_from_stored`), so nothing kiro-cli could answer
decides a backend (the Kiro CLI harness is removed,
[decision 2026-12-17](../../decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md)).
No spawn waits for a kiro-cli verdict: session allocation, background starts,
pooled starts and task-run bootstrap have no such gate. No bell note announces
the removal: the one announcement is the dashboard dialog
(`kiro_cli_removed_notice`, once per install).

Channel startup diagnostics receive setting names and boolean presence checks,
never credential values. Each channel keeps its existing enablement predicate;
missing settings are named once, and configured or disabled channels stay silent.

```
Slack Socket Mode → events.py (dispatch) → handler.py → SessionManager → AcpRuntime → KAS engine
                  ↘ interactive payloads → interactions.py (dispatch) → approve/reject/ack
                  ↘ member_joined_channel → allowlist.py (prompt_allowlist) → owner DM
```

## Files

| File | Purpose |
|------|---------|
| `slack/__init__.py` | Package (no eager imports to avoid aiohttp at import time) |
| `slack/client.py` | `SlackClientOps` ABC + `RealSlackClient` (slack-sdk wrapper) |
| `slack/sent_log.py` | The local record of every post the app makes (channel, ts, thread, sender; no text) and `kirocrew slack-posts` |
| `slack/agent_sessions/` | Slack agent sessions behind `slack.agent_sessions`: `status.py` drives `agents.sessions.setStatus` / `rename` from the existing status calls, `session_events.py` handles the native Stop (`agent_session_stopped`) and user renames (`agent_session_title_changed`), `fence.py` keeps a natively stopped turn from posting. See [Agent sessions](#agent-sessions-slackagent_sessions) |
| `slack/files.py` | Slack adapter over shared attachment ingestion — authenticated downloads, inlineable images/text/documents, and byte-identical opaque files with local path + metadata; caller-owned cleanup and SEL audit. A reply's extracted images go to `upload_file` as the validated bytes, never a path, so the SDK opens no file on the event loop |
| `slack/format.py` | Markdown → Slack mrkdwn conversion (headings, links, strike, tables, mermaid, ANSI strip, truncation). `render_for_slack` is the one way text reaches Slack: `strip_ansi` → redact → pre-split → convert → redact → display-settle → redact → split, with each converted block, split piece and truncation settled under the Slack mrkdwn reading. `markdown_table_parts` is the Markdown form of a reply that holds a table, for a caller that posts `markdown` blocks: the display pass, then `chunk_for_transport`, and no parts at all for a reply the redactor changes in the text render, the display pass or the cut (`slack/no_stream_reply.py::post_reply_text` posts them). Nothing forces a sender to use `render_for_slack` yet: `test/test_slack_post_message_call_sites.py` pins each module's count of direct `.post_message(` calls to a baseline with a reason per module, so a new direct send path fails the build. Also the one untrusted-content fence for forwarded Slack content, used by native forwards (`events._route_message`) and the Forward to Agent shortcut: `assemble_forward_message` redacts every third-party value of a `ForwardedMessage` (body, provenance, file names and permalinks), fences it with one metadata line per file, and keeps the owner's note before and the shortcut comment after the fence; `_neutralize_fence_markers` is the fence-marker neutralizer both use. Files are described by name, type, size and permalink only, never content: at most 20 per fence, each field cut to 300 characters, the rest counted in one omitted line |
| `slack/no_stream_reply.py` | How a reply goes out with no stream to ride. `post_markdown` posts one `markdown` block and `seal_placeholder` edits `SlackRenderer`'s placeholder into one, posting it instead when Slack refuses the edit, or when Slack refused the placeholder too; that post waits out Slack's 429s (`slack/retry.py::post_answer`). `post_continuation` posts each later part of that reply: a 429 waits Slack's `Retry-After` (1 s when absent, at most `_MAX_RETRY_AFTER_SECS`) and posts the part once more; a part that still fails, or failed any other way, is logged at WARNING with the channel and part index and leaves `LOST_PART_NOTICE` in its place, so a reply with a hole does not read as complete; the notice is posted by the same 429 rule, after the part's own 429 `Retry-After` when there was one, and a notice that still fails is logged at WARNING. `post_reply_text` posts a whole reply as new messages: in `markdown` blocks when `markdown_table_parts` gives parts, a block Slack refuses as text, any other reply as `render_for_slack` text. The mirrored and backfilled dashboard replies, an auto-nudge cycle's reply, a sub-agent completion's parent reply and a cron's follow-up response post through it; a cron result, reminder or heartbeat keeps a table as bullets, because its mrkdwn caption leads the post. `edit_into_markdown` edits a message into those parts for the native turn's `chat.update` edits (`handler_runtime/stream.py::_final_update_landed`: the placeholder of a stream that never started, a stream demoted at the seal, the overwrite after a redaction or a refused model's text); a reply the per-chunk redaction or the reply decorator changed, one `markdown_table_parts` gives no parts for, and one whose block edit fails are edited in as text |
| `slack/mrkdwn_markdown.py` | The opposite direction, for one reader: `mrkdwn_to_markdown` — the Markdown reading of a Slack-mrkdwn text, for the dashboard bell's copy of a Slack-bound `send_message` (the bell renders Markdown, so `<url|label>` links and the emphasis sigils arrive broken without it). Conservative by design: emphasis converts only at Slack's own word-edge boundaries (already-Markdown bodies and snake_case pass through) but PAIRS across protected spans (bold enclosing a link or code span stays bold — tokens reduce to inert sentinels for the emphasis pass), only `<scheme:...>` angle forms convert (mentions and `<!here>` stay literal), and code spans (any backtick-run length, earliest-start-wins against links) are kept verbatim. Consumed by `dashboard/messaging_api/proactive_send.py::_deliver_send_message_fallback`, gated on `send_to_slack`; see [messaging](messaging.md) |
| `slack/handler.py` | The native turn path's composition facade: `handle_message()` — admits a message and runs its turn through the phase owners, `handle_interaction()` — button clicks (with None provider guard, in `handler_runtime/permission_ladder.py`), and every name the module exported. See [Native handler composition](#native-handler-composition) |
| `slack/handler_runtime/` | Private owners the handler facade composes, one responsibility each (see [Native handler composition](#native-handler-composition)); nothing else imports them |
| `slack/gateway.py` | `GatewayOrchestrator` — the composition facade: the class declares the orchestrator's fields and binds the methods its owners define. Entry point: `run_gateway()`, defined in `gateway_runtime/process_entry.py` and importable from here. See [Composition](#composition) |
| `slack/gateway_runtime/` | Private owners the facade composes, one responsibility each (see [Composition](#composition)); nothing else imports them |
| `slack/events.py` | Socket Mode event routing — dedup (`SeenCache`), slash commands, `member_joined_channel` tracking, message dispatch. The import path and patch surface of the `events_*` owners beside it; see [Event and interaction owners](#event-and-interaction-owners) |
| `slack/socket_mode_proxy.py` | The Socket Mode client `init_socket_mode` builds (`events.WSSocketModeClient`): slack_sdk's websockets client with an explicit proxy choice. See "Socket Mode proxy choice". Importing it sets the `slack_sdk.socket_mode.websockets` logger to WARNING and adds a filter that lowers the one ERROR the SDK recovers from by itself, the idle connection drop its receive loop reports (`Failed to receive or enqueue a message: ConnectionClosed...`, a missed keepalive pong included), to WARNING; a recv failure of another kind, a failed reconnect, a failed WSS URL request and a listener exception keep ERROR. The filter matches the SDK's preformatted text; `test_slack_sdk_idle_drop_log_level.py` drives the real receive loop so a reworded line fails there |
| `slack/interactions.py` | Block Kit button routing — tool approval, OPTIONS choices, cron/subagent ack, session resume, track channel approve/deny. The import path and patch surface of the `interactions_*` owners beside it; see [Event and interaction owners](#event-and-interaction-owners) |
| `slack/change_card_actions.py` | A change card in the thread of the owner's own message, or in the plain DM or unlinked thread it was typed in, drawn as Slack blocks (Apply with Slack's `confirm` dialog on a card that widens trust) and sent with Slack's calls: `post_for_turn` posts it (after `permission_cards.card_turn` proves the owner opened the turn and no text was steered in, checked again just before the post) and `handle_press` answers a `kc_card_<op>_r<revision>_<card id>` button press; both post and redraw only while the session's thread is connected (`slack_mirror_is_paused`). `dispatch` routes those action ids here after the channels governance check. What Slack and Discord share is `dashboard/change_card_channel_posts.py`: the posted message, the revision it shows and the ops its buttons press (in memory only, at most 64), the redraw on each card change, coalesced per card (an edit counts only when `update_message` ran on an unmuted thread), and the press, which runs only on a message this gateway drew, from the owner, for a button that message and the card's state draw, at the revision its button names, which must be the one that message shows, through `dashboard/change_card_channel_press.py` to the card's own decision route. See [messaging § Change cards in a channel](messaging.md#change-cards-in-a-channel) |
| `slack/blocks.py` | Reusable Block Kit dict builders for slash command UIs (session list). Action IDs: `mc_<command>_<action>[_<id>]`. The Stop and working cards (`build_stopping_blocks`, `build_stopped_blocks`, `build_stop_failed_blocks`, `build_working_blocks`) are card specs rendered by `messaging/cards` (see messaging.md, "Channel cards"); goldens hold them to their hand-built payloads |
| `slack/allowlist.py` | Tracking-channel allowlist prompts (`prompt_allowlist`, `prompt_track_channel`) + config persistence (`persist_allowed_user`, `persist_tracking_channel`) |
| `slack/reconnect.py` | `reconnect_slack` — `POST /api/slack/reconnect`'s in-place Slack handshake from the saved credentials, the workspace pin that keeps it from switching workspaces, and the hold on Slack work while it runs (see messaging.md, Slack settings API). It clears `orch.slack`, then publishes a new client or, when refused, none, so a handler in `slack/interactions*.py` that waits before a send asks `client_after_reconnect` right before it, and for the turn it starts: that waits for a running reconnect, confirms a shared user again when given one (a reconnect forgets them), and reads `orch.slack`. It sends nothing when that is `None`; an answer already taken for a thread linked to a dashboard chat still reaches the chat. A handler that checks the client right before its one send may read it directly, and the Forward to Agent shortcut and its form keep the client they started with |
| `slack/scope_probe.py` | Tracked-channel history-readability probe (`warn_unreadable_tracked_channels`) — warns when the installed token cannot read a tracked channel (e.g. a private channel on an install predating `groups:history`) |
| `slack/enterprise.py` | Enterprise Grid workspace validation — `validate_enterprise()` (startup auth.test + cache) + `check_message_origin()` (per-message team_id check). SEL audit on all outcomes |
| `slack/message_gate.py` | `turn_admitted` — asks the edition's message gate (`SlackEnterpriseGate.intercept_message`, which `_route_message` asks for a message) before five other entry points start a turn: `/kirocrew conductor <goal>`, an `action::` button (on a card or the Home tab), an OPTIONS answer, a review-mode revision and the Forward to Agent shortcut; and before a code channel's `/summarize`, `/wrap-up` and `/create-pr` (the Create PR button included) and its plan-canvas comments start one; and before a Slack channel server's event starts one (`channel_host/message_gate.py`, [channel-host](channel-host.md), Inbound). Asked after each one's sender and channel checks and before its first side effect, with no prompt and no message timestamp. Only `PROCESS` starts the turn; any other answer (a gate that raises fails closed to `DROPPED`) returns with nothing posted, edited, claimed or consumed (a refused plan-canvas comment is marked read and a channel server's event is taken off its queue, so neither is asked about again), and one `slack.message.intercept` denied row. Stop, tool approvals, resume and the other slash subcommands never ask |
| `slack/team_ids.py` | Channel → Slack workspace (`T…`/`E…`) for the agent child env (`KIROCREW_SLACK_TEAM_ID`, see acp-client "Conversation identity on the child env"). Reads `RealSlackClient._channel_team`, the store that routes outbound calls, which the client registers with `use_channel_team_store` when built; no second copy and no fallback. Imports nothing Slack-specific so the ACP spawn path can read it |
| `slack/channel_resolver.py` | Channel ID → human-readable name resolution (in-memory + on-disk cache), because `ChannelConfig` stores no name field |
| `slack/bot_chat.py` | `join_bot_chat` / `leave_bot_chat` / `joined_bot_chat`: `!bot <name>` links the thread to the Bot's open dashboard chat (see the `!bot` row) |
| `slack/channel_handler.py` | Channel Bot and Channel Conductor: `channel_bot` / `channel_conductor` (who answers a channel), `may_claim` / `claim` (point the channel's one chat at the message's thread before `route_linked_thread` routes it), `set_bot` / `set_conductor` (`!channel bot`, `!channel conductor`), `status_line` (see "Channel handler") |
| `slack/channel_crew.py` | `crew_bots` / `resolve_bot_name` / `bots_text` / `bot_label` (the Bots `!bot` and `/kirocrew bot` list and match, and the name a reply gives one Bot, labelled by `agent_files.member_label` as the dashboard labels them), `resolve_channel_crew`: a per-channel agent name that is a Kiro Crew agent record → its `kiro_agent`, crew identity and workspace `cwd` for the chat turn's `get_or_create` (see "Per-channel agent override"). `ChannelCrew`, `resolve_channel_crew` and `chat_runs_bot` are defined in the channel-neutral `session_agent_selection.py`, which `messaging/session_resume.resumed_bot_allocation` also reads, and imported here, so every existing `slack.channel_crew` name still resolves |
| `slack/outbound.py` | Lifecycle of a posted OPTIONS control. Holds no rendering of its own — `slack/format.py` owns that, so the redaction pipeline exists once |
| `slack/retry.py` | `open_dm_with_retry` — one bounded DM-open retry with a single retryability classification and backoff. The backoff is linear (1s, then 2s); a 429 whose `Retry-After` names a longer wait sleeps that long instead, capped at 30s (`_MAX_RETRY_AFTER_SECS`). Reached through `GatewayOrchestrator._open_dm_with_retry`; other DM-open sites still call `SlackClientOps.open_dm` directly, so coverage is the orchestrator paths, not every sender. A post is sent again only after a 429, which posted nothing; any other failure may have landed and is raised at once. `post_after_rate_limit` waits that 429's `Retry-After` (1 s when absent, at most 30 s) and sends once more. `post_answer` is for the one message whose refusal leaves the reader without the reply: it keeps sending, at least a second apart, until `ANSWER_PATIENCE_SECS` (60 s) have passed (no new wait starts past it), because several threads of a channel that finish together share one `chat.postMessage` limit. Through `post_answer` go the first part of a reply that has no stream (`seal_placeholder`, and the native turn's direct post and placeholder edit), a footer that holds the `[OPTIONS]` choices, and a cron result or reminder with its overflow parts (`gateway_runtime/cron_delivery.py`); through `post_after_rate_limit` the later parts, the plain-text choices, the "Something went wrong" text and a cron failure alert. Inside a cron run neither starts a wait that would reach the run's deadline (`_RunClaim.deadline_awake`, less 10 s): the refused post is reported and the finished run keeps its result, where the deadline would record a timeout. A turn a job's end started (`slack/wake_turns.py`) is asked for a Stop after each wait of its answer (`stopped=`), and then ends as a wake stopped before its send. `post_card` sends an approval card by `post_answer`'s rule, for the transport turn (`_post_approval_card`), the native turn (`_request_approval`) and a linked dashboard chat (`post_linked_approval`): only a 429 is followed by another send, so a prompt never shows two cards, and a card that still fails refuses the call as any failed post does. During the wait it looks every second (`_CARD_LOOK_SECS`) whether the card is still wanted: a Stop (`turn_stopped`, the native turn's `stopped`, or the cancelled turn task) refuses the call, an answer in the dashboard stands, a yes for the session on another card answers this one too, and a thread disconnected meanwhile, or whose Slack client was taken down or replaced, gets no card while the dashboard's stays (`dashboard/approval_card_wait.py`). A background turn's card (`turn_approvals.py`) and a worker's relayed card (`worker_approvals.py`) are not waited for: a refused one leaves the prompt in the dashboard at once. A footer with no choices and every other `post_message` stay single-shot |
| `slack/renderer.py` | `SlackRenderer` — maps the neutral `messaging.TurnDriver` `OutputEvent` stream onto Slack streaming + Block Kit |
| `slack/approval_blocks.py` | `build_approval_blocks`: the transport approval card's blocks and buttons, re-exported from `slack/renderer.py` |
| `slack/approval_reason.py` | Deny with reason on the transport card: its modal and the reason kept for the reject (see "Deny with reason (transport card)") |
| `slack/renderer_steer_note.py` | `SteerNote`, composed into `SlackRenderer`: where a message a person steered into the running turn landed, the next reply text opens under a blank line and `↪ _Your new message came in here._`; `delivered_text` leaves the note out |
| `slack/renderer_tool_outcomes.py` | `ToolOutcomes`, composed into `SlackRenderer`: a tool call's terminal outcome on its card (`on_tool_result`; `_outcome` holds it while the step's narration is pending, `_flush_outcomes` sends what no narration came for) and the plan header count sent before a message's stream stops (`_title_plan`, see "Plan header count") |
| `slack/renderer_typing_status.py` | `TypingStatus`, composed into `SlackRenderer`: the `is_typing` thread status a run of reasoning chunks sends, once per `_TYPING_REFRESH_S` after Slack accepted it (see "Reasoning status") |
| `slack/transport.py` | `SlackTransport` — Slack as a concrete `MessagingTransport` with a deny-by-default `authorize`. Constructed pass-locally by `channel_lifecycle._replay_spooled_inbound` for refused-turn spool replay, and deliberately not registered in `channel_transports` |
| `slack/transport_dispatch.py` | The new-path dispatch `events.py` routes to when `messaging.use_transport` is on: `handle_message_transport` builds a `TurnDriver` and `SlackRenderer` over the existing Slack client. It does not go through `SlackTransport.receive` or `authorize` |
| `slack/transport_voice.py` | `speak_finished_turn`: the voice reply `handle_message_transport` runs after a finished turn. It hands `SlackRenderer.delivered_text` to `_reply_by_voice`, skips an unfinished or cancelled turn, and logs a failure without raising it |
| `slack/sessions_view.py` | Slack half of the recent-sessions list shared by the slash command, the DM keyword and the App Home tab; collection lives in `messaging/sessions_view.py` |
| `slack/wake_turns.py` | The turn Kiro Agent starts in a native Slack thread (`slack:<thread ts>`) when a background job ends. Both typed paths (`transport_dispatch.py` and `handler_runtime/turn.py`) register the watch once they hold the session; the runner takes the session's permit (a message sent meanwhile waits behind it), reads the turn with `stream_unsolicited` and posts it through the native handler's Working status, `_AnswerStream`, permission ladder and `_deliver_answer`. Its tools run as the owner's own message in the thread would run them: the hook verdict, the thread's Trust and a live YOLO answer its asks (decision [2026-12-21](../../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)). No message opened the turn, so it never shows a card: an ask none of these answers is denied, with a notice in the reply (`_AnswerStream.on_notice`) and a host reason to the model. Every ask is denied, before any rung, while a job may be left from a turn someone other than the owner opened or steered (a shared user, a trusted bot), a shared user's mark is on the session, or a dashboard tab on it withholds its grants from a wake (`follows_thread_settings`; `BackgroundTaskStore.note_opener`, in memory, noted as each typed prompt opens, as a message enters the running turn and as a linked tab is marked, so it outlives the tab; a linked tab's turn notes it as its prompt goes out on the session the tab runs, whichever thread the tab is connected to now, from who wrote the text it runs (`turn_requester.note_dashboard_opener`); the owner's typed message, in the thread, through a linked tab or in the dashboard, ends it once no job and no unread job notice is left, except in a tab that withholds its grants from a wake, and the owner's press on an agent-posted button leaves it as it is). `agent.approval_mode: auto` does not reach this turn. The reply is written as one assistant row whose `meta.origin` names the job, and wake turns count on the dashboard's wake caps (checked at admission by `dashboard/background_tasks.thread_wake_past_cap`, counted by `count_thread_wake` once the turn's stream opens): at most 60 per thread an hour, and toward the 240 an hour the gateway allows across every chat; past either the thread is told once. The count does not check again, so a wake admitted just before another chat filled the gateway cap still runs and counts: the gateway can pass 240 by one for each thread whose wake was between its check and its first event at that moment. An unfinished or compaction-failed wake books one failure and resets the session unless the breaker just did. The permit is held until the reply's row is written and released with the Slack queue woken (`wake_queue`). Admission is checked once, under the permit, as a typed turn checks at dispatch: the channels governance gate, the channel policy, review mode or off, the thread's owner and a gateway shutdown. A dashboard disconnect of the thread, or a reconnect that left no Slack connection, holds it too. A typed prompt that holds the session first reads a pending job-end turn before its own sender is noted (`read_before_prompt`), under these rules; a held one stays for that prompt (in review its reply is a draft), unless a Stop since cancels it unposted; each ask a job-end turn raises is remembered on the Kiro Agent session handle as it is queued (`AcpSessionHandle.wake_request_ids`, from its `turn_start` to its `turn_end`), so both Slack ladders give it these rules even when a prompt's drain took that turn over (on the transport path `TurnDriver`'s `nobody_to_ask` denies what no rung approved, before any card), and the prompt's own asks run the normal ladder. While the engine runs a job's wake turn (its `turn_start` to its `turn_end`), the owner-data gate refuses the session (`BackgroundTaskStore.unattended_wake_keys`, read by `dashboard/shared_turn.py`). A thread bound to a Bot or Crew agent record gets no jobs. A pinned answer for another conversation registers no watch; every other channel namespace starts its sessions with jobs off. A job Kiro Crew stops itself (its 2-hour limit, memory, the end of a Trust grant) is told in the thread, its description Slack-escaped, and so is a stop that failed, unless the dashboard disconnected the thread or its channel holds a wake reply, checked as the post goes out, after the reconnect wait and the egress check (`dashboard/background_thread_stop.py`) |
| `slack/thread_parent.py` | The first message of a thread a new Slack-born session was opened in: fetched once for the fenced prompt block and recorded once as a display-only `notice` transcript row (see "Thread parent for a new Slack-born session") |
| `slack/thread_opener.py` | The thread-opener rule: a top-level message that ends with the thread icon starts no turn, its thread is followed, and a dashboard chat gets it as context with its author's first reply (see "Thread opener") |
| `slack/failed_wake.py` | What goes on from a job-end turn that failed in a native Slack thread, or that ended well with an earlier failed one's notice still owed. `events` wraps the turn's stream: 2 seconds after the end it sends `background_settle.FAILED_WAKE_PROMPT` in the same session, under the same permit and into the same reply. Transient failures are retried on the curve and within the bounds of a dashboard turn's, never sooner than the provider's shared cooldown; a retry after a tool ran goes on once instead of starting over (again, up to `TRANSIENT_RETRIES`, for Kiro's per-user limit while the request limit gate is on), and a prompt the session may still hold is not sent again. Each send passes the wake's admission again (channel, policy, thread owner, disconnect, shutdown), and a gate under the transport's write lock refuses it after a Stop or on another session: nothing is sent and nothing more is posted. A turn another job started meanwhile is read first, as in a dashboard chat, and its end decides. The job's end counts once on the wake caps, and the reply carries the usage of both turns. The prompt's turn is as unattended as the wake: its asks go through the same ladder, and its session stays in `unattended_wake_keys`. A turn read just before a typed prompt is left to that prompt, which carries the news. When the retries are spent the reply ends with a line that the turn could not finish |
| `slack/thread_replies.py` | Thread replies a turn has not seen yet, bounded, redacted and injection-screened, for the fenced `[SLACK THREAD REPLIES — UNTRUSTED DATA]` prompt block (see "Thread replies since the last turn") |
| `slack/code_channels/workspace/` | A code channel's workspace: per-channel git worktree, the Code-tab diff (`setView type=diff`), the context bar (repo/branch/PR/CI). See [Code-channel workspace](#code-channel-workspace) |
| `slack/code_channels/board/` | A conductor-led code channel's work board: the pinned, edited-in-place board message, its needs-you replies and the context bar's Workers item. See [Conductor work board](#conductor-work-board) |
| `slack/code_channels/tabs.py` | The channel's own view tabs: native `pull_request` tabs for its newest open PRs and the interactive Workers `block_kit` tab, inside the view budget of `views.py` |
| `slack/code_channels/worker_stop.py` | The Workers tab's Stop: one helper's turn and its sub-agents (through `stop_helpers.stop_one_helper`), after the channel-button gates, a check that the click came from this channel's own Workers tab, and the channel Stop's authorization |

## Composition

`slack/gateway.py` is the gateway's composition facade. `GatewayOrchestrator`,
`run_gateway` and every name the module exported stay importable and patchable
there; the responsibilities below live in private owners under
`slack/gateway_runtime/`, and nothing but the facade imports an owner.

| Owner | Responsibility |
|---|---|
| `slack/gateway_runtime/tool_policy.py` | Which tool calls an unattended turn may run: the `--approval reads` verb test (`hooks.py` imports it through the facade), the heartbeat allowlist (`_HEARTBEAT_SAFE_CORE_MCP_TOOLS`) and the identity-based `_is_heartbeat_safe_tool`, the heartbeat-scoped hooks, `_BACKGROUND_APPROVAL_SOURCES`, tool-title normalisation |
| `slack/gateway_runtime/cron_dispatch.py` | What a cron run clears before and while it dispatches: the bounded fire-time gate and its retention marker, the reserved-env screen, the first-run tab, the claim-time re-vet with its handoff, the post-token resume (one continue per model, moving to `agent.fallback_model` on a throttle; Kiro's per-user limit continues on the same model while the request limit gate is on), the retry and deferral rules both agent arms ask when a turn fails, the record of a session a backoff released for its re-run, and the reset that ends a run's hold on a key whose session it claimed or released (`_cron_end_run_session`), which both arms call |
| `slack/gateway_runtime/cron_verdict.py` | What a cron run's tool-gate outcomes and result add up to: the per-run tally and its refusal summary, the banner on a partially blocked result, the dedup hash and reminder windows |
| `slack/gateway_runtime/delivery.py` | Where an unattended result is routed: the origin key, the channel conversation behind it, the channel leg that hands a result to that conversation, the dedup anchor a confirmed delivery advances, OPTIONS bookkeeping, the bounded DM open, whether a job is silent |
| `slack/gateway_runtime/channel_lifecycle.py` | The connect-time `channels` governance gate, the governed Slack connect, the live-config appliers and one-channel restart, boot-time re-hoisting from the watcher, readiness badges, inbound spool replay |
| `slack/gateway_runtime/mcp_broker.py` | The MCP broker's lifecycle: launch approvals, the agent-overlay rewrite, start/stop, the npm pre-resolve prefetch, the dashboard enable/stub callbacks |
| `slack/gateway_runtime/memory_lifecycle.py` | Memory preparation behind `MemoryStartup`, the paced member-store repair, embeddings and the model download, the legacy migration and re-embed sweep |
| `slack/gateway_runtime/admission.py` | Opening subagent dispatch and the dashboard workers after the memory fence, child liveness, the adaptive controller and its overload-health sources, the dependency coordinator, runner task admission |
| `slack/gateway_runtime/install_repair.py` | Repairing the install at boot: missing pip dependencies, the console script, the kiro-cli version check, the bounded kill and reap of those children, the pinned kiro-cli path an unattended spawn execs |
| `slack/gateway_runtime/update_schedule.py` | What the scheduler does with an available update (announce it, or stage a managed-venv build): the scheduled provider and legacy checks, the update's effect, the in-flight-work census, and the callback drain and pause release a user-clicked restart takes. It has no restart code |
| `slack/gateway_runtime/update_apply.py` | Staging an update unattended: the managed-venv wheel built beside the running install. Nothing here rewrites the running tree or restarts |
| `slack/gateway_runtime/nudge_wiring.py` | Building and starting AutoNudge: the fire and monitor dispatchers, the observer that persists and publishes loop transitions, the wake judge's evidence readers, the held and expired notices |
| `slack/gateway_runtime/nudge_dashboard_fire.py` | One nudge or monitor wake into a dashboard slot: the slot turn, the work-ledger wake steer, the fire-time mode and crew-boundary refusals |
| `slack/gateway_runtime/nudge_channel_fire.py` | One unattended nudge turn into a channel session: a Slack thread, or a DM channel through the shared DM adapter, with the monitor completion accounting (`_delivery_result` and `_monitor_completion_hook`, which the dashboard fire path uses too). Both Slack branches apply the turn's session directives as the loop's own wake (`build_directive_consumer(wake_loop_id=loop.id)`): the structured wake through its `TurnDriver`, the plain prompt-loop wake by handing a `messaging.directive_tracker.DirectiveTracker` to `stream_and_collect(on_event=...)`, so `autonudge_stop`, `monitor_update` and `nothing_to_do` take effect inside the wake turn instead of being reported as requested and dropped. A plain wake has no human-steer path: an applied terminal directive suppresses its collected reply, including text streamed after the directive; nothing is posted to Slack and replay records an empty assistant response while retaining the wake and turn accounting. Refused or nonterminal directives do not suppress replies. The plain wake's collected reply loses each line that only quotes a directive marker (`session_directive.strip_quoted_markers`) before it is posted or logged. When the plain wake's turn wrote text and then ended on an `error:` terminal other than `compaction failed`, and no terminal directive emptied it, the reply gets the channel driver's after-text error sentence (`EMPTY_TURN_NOTICE_ERROR_AFTER_WORK`, named through `empty_turn_notice`) appended before it is posted and logged (`_error_after_text_notice`), because `stream_and_collect` returns such text as it returns a finished reply. The plain wake asks the spec PreToolUse hooks of the agent the thread's live session runs first on each permission request (`channel_spec_hooks.SessionSpecGate`). The structured wake's `TurnDriver` fires the spec hooks of that same agent (`read_effective_agent`; on KAS the projected agent), and those of the thread's configured agent only when the session records none |
| `slack/gateway_runtime/turn_approvals.py` | The tool-approval callbacks unattended and channel turns ask: the interactive approval that races the dashboard prompt against the Slack owner DM, the attached-client check, and the heartbeat's read-only gate |
| `slack/gateway_runtime/after_ready.py` | What the start says and does and nothing waits for. Right behind the ready line, the announcement: `dashboard/start_announcement.py` prints the dashboard's link (whole to a terminal only) and opens the browser, before that line in a home with saved tabs (`_announce_open_page`); in a headless gateway `dashboard/headless.py` prints the client lines instead. Once every saved chat is back, every step registered in `_after_ready_steps` (the kiro-cli version warning, the log line naming the configured MCP servers, and the command line's own `run_gateway(after_ready=...)` steps). Each is a tracked task; a step still running when the process exits or restarts in place is cancelled and waited for through `pre_exec_stops`. `run` waits for the announcement only before its "Probing MCP servers" line |
| `slack/gateway_runtime/saved_chats_barrier.py` | The one barrier between a gateway that answers and the work it does without a person: the wait for the last saved chat, the release of the orphan notices with the tabs, and what starts right behind the barrier |
| `slack/gateway_runtime/service_boot.py` | Constructing the long-lived services and running the gateway: the memory, skills, hooks, context, history and session stack, the task runner, the dashboard or API-only server, `run` from boot to shutdown, and the post-bind session-start sizing log |
| `slack/gateway_runtime/spec_boot.py` | The start's agent specs: handing the rebuild to a worker thread, its report and first-run setup, the start steps that need the settled specs, and the one wait both server starts make for them (see Agent specs at start) |
| `slack/gateway_runtime/heartbeat_turns.py` | Building and starting the heartbeat service and each heartbeat turn, with `_persist_turn_row`, the per-turn usage row the background surfaces record |
| `slack/gateway_runtime/result_egress.py` | The delivery legs that render and redact an unattended result before egress: a cron session's response to its own channel, a channel reply, a heartbeat or background result to the dashboard slot or Slack, and the slot title it leaves |
| `slack/gateway_runtime/exit_path.py` | The process exit path: the run marker's writer and self-clear, the signal handlers, the bounded cleanup of every service, and the final exit |
| `slack/gateway_runtime/start_stop.py` | A stop that comes while the gateway still starts: `run_until_stopped` cuts `run` and goes on to the exit path with the server the cut start did not return |
| `slack/gateway_runtime/process_entry.py` | The process entry point: `run_gateway` and the background sweeps it starts (predecessor session work directories, orphaned read-only specs), plus the remote session environments' retention sweeper (`_start_coder_retention`, started by `run` after READY and by the `session_environments.coder_url` applier) and its bounded shutdown stop (`_stop_session_environments`, run by the exit path beside the sign-in drain) |
| `slack/gateway_runtime/cron_fire.py` | Taking the jobs of disabled and execution-denied apps off before a timer is armed (`_reconcile_app_crons`), building the cron service and the one callback it fires for every job (`_init_cron`, whose `_cron_callback` runs the goal reminder, the overlap-guard check, the message job's fire-time gate, the wait for an expired host sign-in (`_awaits_host_sign_in`) and the first-run tab, then dispatches, with the run's task in `_cron_runs_holding` from before its first acquire to its end), and what a fire needs before its turn runs: the capture (`_cron_capture`), resolving a crew alias to the agent it dispatches, acquiring that agent's session; arming the scheduler once memory is ready, and the notice that startup moved an unreadable cron store aside |
| `slack/gateway_runtime/cron_exec.py` | Running a command or script job while holding the overlap guard, and delivering what a script returns; the live dashboard secret a script's `notify()` authenticates with |
| `slack/gateway_runtime/cron_turn.py` | A message job's single-agent turn: its dispatch, ACP-death and transient retries and cleanup, whose flags stay locals of one method |
| `slack/gateway_runtime/cron_turn_sequence.py` | A message job's agent sequence: each step's turn on its agent's key with its per-step retries, and the run's failure path, whose flags stay locals of one method |
| `slack/gateway_runtime/cron_delivery.py` | Delivering an agent cron result (a single agent's, or a sequence's last agent's): the duplicate and silent paths, the dashboard tab and bell, the channel the job came from, the Slack post and its uploads |
| `slack/gateway_runtime/cron_failure.py` | Telling the user a cron run failed, once per distinct failure: the alert threshold and the four one-spelling helpers and their two failure callers, the command/script/denial alert and the agent turn's failure path that both agent arms take; and the notice for a run the cron service's stop cut short (`_alert_cron_interrupted`, wired by `set_interrupt_alert`), which rings the bell and then takes the same one-surface delivery but is not a failure: it counts nothing and leaves the dedup anchor alone |
| `slack/gateway_runtime/orchestrator_init.py` | Constructing the orchestrator: `__init__` rejects `headless=True` with `no_dashboard=True` before initialization, so every caller either uses the full headless route table or is refused; it records the run's options and credentials, runs each channel's hoist, registers the config appliers and gives every service, task and update field its not-yet-started value |
| `slack/gateway_runtime/channel_boot.py` | Each channel's boot state, the live config appliers and the channel transports: the per-channel `_hoist_*` (`restart_channel` re-runs exactly one), `_register_config_appliers` with `_SLACK_APPLIER_PREFIXES`, `_start_channel_transports` |
| `slack/gateway_runtime/subagent_wiring.py` | Building the sub-agent manager and the callbacks it reports through (`_init_subagents`): the status and event frames, spawn approval, the orphan notices, and `_subagent_done`, the one consumer every terminal report goes through, which resolves the parent's tab, composes the report, peeks at the wave, then hands the completion to the digest and its delivery route; the manager reads made off the loop, the scale coalescer, the slot a workflow step's spawn answers to |
| `slack/gateway_runtime/subagent_report.py` | What a sub-agent completion says: `_compose_subagent_completion` (status, detail, announce and card facts, pure apart from redaction) and the wave digest `_subagent_wave_digest`, synchronous from reading the wave's record to the hold-or-flush decision |
| `slack/gateway_runtime/subagent_injection.py` | Delivering a sub-agent completion into its parent: the tab that shows it (a turn, a queued card, the bell once the tab closed), a channel or session parent with no tab, a cron parent, and the bell; the inline-collected verdict every route asks (`_inline_verdict`), its park and settle at the parent turn's release (`_park_inline`, `_settle_inline`, `_finish_parked`), and the routing a fresh and a parked completion share (`_parent_tab`, `_route_completion`); the cron parent's idle cleanup after its last sub-agent (`_reset_cron_parent_when_idle`), which leaves a session whose permit a cron run's own task holds (`_cron_runs_holding`) to that run's finalizer; the delivery marks a queued or dispatched hand-off owes |
| `slack/gateway_runtime/runtime_charge.py` | Charging a runtime death only to whoever caused it: the cron gate verdict (`_apply_gate_verdict`) and the success a run records after its delivery returns (`_record_delivered_success`), the cron failure attribution and substitute-streak hand-over (`_cron_failure_attribution`), the indivisible hand-over and charge (`_charge_failure`), and the completion injection's retry (`_inject_with_retry`), whose death arms reset the parent only for its own runtime, and whose every attempt, for a channel, session or `cron:` parent, asks the parent agent's own spec PreToolUse hooks first on each permission request (`channel_spec_hooks.SessionSpecGate`), and hands the tool gate the parent's session key and the agent a cron parent's child recorded when it registered |

**One namespace.** `kiro_crew._facade_compose.compose`, called once after the class
body with `GatewayOrchestrator` as its `host`, rebinds every function an owner defines -- its module functions, the orchestrator
methods it holds (bound as the `GatewayOrchestrator` attribute of the same name)
and the methods of the classes it defines -- onto the facade's module globals. A
patch of `kiro_crew.slack.gateway.<name>` therefore reaches owner code exactly as
it reached the one-module file, and `__module__` / `__qualname__` still read
`kiro_crew.slack.gateway` / `GatewayOrchestrator.<name>`. The orchestrator is the
only holder of state: an owner keeps none, so a `GatewayOrchestrator.__new__`
fixture or an unbound `GatewayOrchestrator.<method>(stub, ...)` call reaches an
owner method unchanged. An owner imports the facade only under `TYPE_CHECKING`,
so the facade is the one import edge; `test/test_slack_gateway_composition_contract.py`
sweeps every owner function's bytecode for globals the facade does not bind. Under
`TYPE_CHECKING` an owner names a standard-library module by its own `import`
(`import time`, `import os`), not through the facade, because
`scripts/check_sync_io_in_async.py` resolves a blocking call only from an import in the
same file; `test/test_gateway_runtime_bindings.py` plants a blocking call in each such
owner and checks the gate reports it.

**Split by binding.** The class body binds an owner's methods under a
`# gateway_runtime/<owner>.py` header, and a class constant an owner defines is bound
the same way, so `patch.object(GatewayOrchestrator, …)` and an unbound
`GatewayOrchestrator.<method>(stub, …)` call reach the owner's function. An owner's
docstring names the orchestrator fields its members read and write. Because owners
read the facade's imports as their globals, `setup.cfg` turns flake8's F401 off for
`slack/gateway.py`; `test/test_gateway_runtime_bindings.py` asserts what it stood for
-- every facade import is read by a facade or owner function, or is part of the
module's frozen public surface -- plus that no bound function needs a class body
(zero-argument `super()`, `__class__`, a mangled name), that every bound member has a
`_BASE_SURFACE` row, and that every name a test patches on the facade is read by some
function at call time.

**What stays in the facade, and why.** These constructs stay in `slack/gateway.py`:

- the orchestrator's field declarations: the constructor and the channel hoists
  assign through an annotated `self: GatewayOrchestrator`, where an inline annotation
  is a type error, so the class declares every field they assign, without a value
  (`test/test_gateway_orchestrator_init.py` pins the set and each annotation, and that
  a `__new__` fixture still gets `AttributeError`);
- `_REQUIRED_DEPS` and `_is_brazil_install`, which the install repair reads through
  the class: the internal content scan judges every line a change adds, and a line
  of `_is_brazil_install` matches one of its rules, so the method stays where it was
  written rather than being re-added in an owner;
- the ACP/provider import lines the agent-SDK boundary baseline counts, and the
  module task globals that `run_gateway` writes through `global`.

The dependency repair, the update path and AutoNudge moved to their owners together
with their guards, and so did the approval callbacks, service boot, the heartbeat, the
result egress legs, the exit path, the process entry point, the cron callback with
its arms, turn, delivery and failure alerts, the constructor and channel boot, the
sub-agent completion consumer with its report, digest and delivery routes, and the
runtime-death charge (its guards read the one-file co-location of the ownership
predicate, the shared-death streak and its clear in `runtime_charge.py`): the spawn and isolator
audits (`test_spawn_audit`, `test_internal_python_isolation`), the respawn and
restart-fence pins, the composer, turn-ceiling, event-log, wake-judge, transcript and
memory-store tables, the hard-exit drain ratchets (SEL, `gateway.log`, crew log, member
event log), the boot-order, readiness and sweep pins, and the usage-row census read the
owners as well. The contract test maps each construct those guards enumerate to the exact
files that hold it (`_GUARDED_TOKEN_HOMES`) and fails when a holder gains or loses
one. A guard whose rule spans code by path rather than naming constructs covers the
owners with the facade: `test_no_config_dir_in_async.py`
scans every module in the package, and the `AUTOSDE.yaml` rule
`no-new-work-on-gateway-boot-path` matches `slack/gateway_runtime/` because the
boot path reaches `_start_embeddings` and the runner admission there (the MCP
broker start, `_init_mcp_gateway`, runs from the post-bind auto-share task).

`compose` is not `subagent_manager._component.bind_component_globals`, which
rebinds the `*_impl` methods of coordinator objects a manager holds: here the
owner functions ARE the orchestrator's methods and module functions, so there is
no object a `__new__` fixture could miss. Nor is it the write fan-out facade of
`apps/backend.py`, which copies a patched name into every module holding it; one
rebound namespace leaves one binding to patch.

## Native handler composition

`slack/handler.py` is the native Slack turn path's composition facade.
`handle_message`, `handle_interaction` and every name the module exported stay
importable and patchable there, and `handle_message` stays DEFINED there: it counts the
message, derives its thread keys, runs the channels-governance gate, the override
hydration and inbound admission, then builds the turn and runs its phases. The
responsibilities below live in private owners under `slack/handler_runtime/`; nothing but
the facade imports an owner.

| Owner | Responsibility |
|---|---|
| `slack/handler_runtime/access.py` | Who may drive the bot and the live references the handler reads: the owner, allowlist and tracked-channel predicates and their setters (the tracked-channel predicate refuses an id whose remove is still saving), per-session Trust and YOLO (kept by `messaging.session_trust` and `safety_override`), the orchestrator config and dashboard state the gateway installs after import, the background-task set shutdown cancels |
| `slack/handler_runtime/inbound.py` | What an inbound message resolves to before a turn: the `!temporary` / `!incognito` modifiers, the thread agent and project overrides and their off-loop hydration, the default agent and the channel-config writes, the hand-off of a linked thread's message to its dashboard slot |
| `slack/handler_runtime/agent_names.py` | Which kiro agent a thread can name: the project agents a working tree defines, the resolution of a typed name against those, the user-level specs, kiro-cli's built-in agents and the companion-plugin agents (whose walk, `_iter_cc_agent_names`, is the facade's), and the list `!agent` / `!ta` print |
| `slack/handler_runtime/dispatch.py` | What a message does before a turn opens (`_dispatch_before_turn`): the linked-thread hand-off, a hook's canned reply, the `status` and `sessions` keywords, the privacy modifiers, the `!` commands and the keyword commands, then the first OPTIONS expiry; `maybe_handle_keyword_command` (shared with the transport path) and `_handle_sessions_command` |
| `slack/handler_runtime/commands.py` | The command surface: `_handle_slash_command`'s deprecation notice and dispatch, one coroutine per `!` command (`_bang_<name>`), the sender gate and `!compact` routing (`_route_bang_command`) that both the native dispatch and the transport path (`handle_message_transport`) call, `_handle_compact_command`, the `sessions` keyword predicate, the `spawn` / `run` / `cron` keyword wrappers |
| `slack/handler_runtime/turn.py` | One turn: `_SlackTurn`, the state its phases share, which also owns the session permit and the turn's single verdict (`release_permit`, `book_success`, `book_failure`); and `_run_turn`, the turn body -- the Working block and answer stream, the route to the thread's owner and the session claim, the prompt and its context, the gates before the prompt opens (cancelled message, a Stop since the claim, turn ceiling, shutdown), the stream loop (through `continue_timed_out_calls`, so a call whose own silence timer ended the prompt is handed back to the model inside the turn, as `TurnDriver.run` does), the stop reasons, the compaction and lost-session replays, the except arms and the `finally` |
| `slack/handler_runtime/turn_context.py` | The Slack thread context a turn's prompt carries: the thread parent for a fresh Slack-born session, the replies since the last turn, the `conversations.replies` fallback line |
| `slack/handler_runtime/permission_ladder.py` | How a tool call and a permission request are answered: the informational hook screen of a running tool call (`_screen_tool_call`), the enforcing ladder (`_answer_permission_request`: the hook verdict's deny, then the agent spec's own PreToolUse hooks where Crew runs them (`channel_spec_hooks`, for the agent the session runs, which for a session started under a Crew Bot's own name with no spec of that name the read finds is the Bot's template, else the turn's template agent), the hook verdict's auto-approve, spawn rung, approval mode, Trust and YOLO, the interactive prompt), `_request_approval` and the click that answers it (`handle_interaction`'s claimed region), and every `approve_tool` / `reject_tool` site with its steer (`_steer_host_deny`) and the fallback reject (`_reject_orphaned_tool`) |
| `slack/handler_runtime/stream.py` | The answer's Slack wire: `_AnswerStream` (the stream message and its rotation, the rolling credential redactor, delivery debt, task cards and their elapsed-time timer, the text / reasoning / tool-call projections, the approval pause, the final flush and seal) and the bounded edits it uses |
| `slack/handler_runtime/stream_holds.py` | The holds `_AnswerStream` filters each streamed chunk through, so an `[OPTIONS: ...]` footer or a control tag never reaches the append-only stream: `_filter_options_brackets`, the settle of a held marker line and the end-of-message resolvers. Inside a code fence the finished reply may still pair (`option_marker_scan.FencePairing`, the pairing `closed_fence_spans` reads, one per message, new at a wait's seal), `_filter_streamed` holds the text as written from the first line these holds drop until the fence's fate is known: a fence that closes sends it as written, so a sample of the footer streams as code; one the pairing stops at, or the message ends inside, sends what the holds leave, as the finished reply reads that marker as its footer. A tool card or an approval prompt sends what is held first, as the holds read it; other code streams as outside a fence |
| `slack/handler_runtime/delivery.py` | How the turn delivers its answer and books its verdict (`_deliver_answer`): the render and redaction passes, the reply decorator and its re-redaction, the review-mode draft, the answer-carrying sends and the one verdict they decide, then the reasoning post, the redaction notice, the persisted turn row, the timing footer and its OPTIONS control (whose delivery books a deferred verdict), the voice reply, consolidation, the dashboard mirror and the auto-title task |
| `slack/handler_runtime/approvals.py` | Approval prompts and what a click means: the Block Kit prompt, the pending and linked registry entry classes, the linked-slot Trust proof and grant, a shared user's own-turns Trust grant (`grant_own_trust`, which calls `thread_trust.grant_from_card`, the grant `!trust` makes), the mirrored dashboard prompt, and `handle_interaction`'s linked-click and late-Trust branches |
| `slack/handler_runtime/reactions.py` | Status reactions: `StatusReactionController`, the tool-to-phase mapping, the live phase-table accessors, the one-shot reactions the commands add |
| `slack/handler_runtime/voice.py` | Voice replies: loading `voice_reply` into the live voice state, and the reply a finished turn starts |
| `slack/handler_runtime/finalize.py` | The pieces a finished turn leaves in the thread: the timing footer and its OPTIONS / Link-to-Dashboard controls, the review-mode draft post and store, the dashboard mirror and the answer a mid-turn link's slot is owed, the auto-title task |

**One namespace.** `kiro_crew._facade_compose.compose` (the one helper every
composition facade shares), called once at the foot of `slack/handler.py`, rebinds every
function an owner defines -- its module functions and the methods of its classes --
onto the facade's module globals. A patch of `kiro_crew.slack.handler.<name>`
therefore reaches owner code exactly as it reached the one-module file, and an owner
function's `__module__` still reads `kiro_crew.slack.handler`; an owner's classes keep
their own module. The facade is the only holder of module state: the approval
registries, the per-thread maps, the voice state, the phase table and the privacy, trust
and auto-title tracker aliases are facade globals, and no owner keeps one. An owner
imports the facade only under `TYPE_CHECKING`, and the standard-library modules its
moved code uses by their own `import`, so `scripts/check_sync_io_in_async.py` still reads
its coroutines. `test/test_slack_handler_composition_contract.py` pins the base surface
and sweeps every owner function's bytecode for globals the facade does not bind;
`test/test_slack_handler_composition_contract_golden.py` replays recorded Slack / SEL /
session-manager transcripts captured from the one-module file.
Because owners read the facade's imports as their globals, `setup.cfg` turns flake8's
F401 off for `slack/handler.py`; `test/test_handler_turn.py` asserts what it stood for --
every facade import is read by the facade or an owner, or is an owner name the facade
re-exports, and a function-local import is read in its own function.

**One turn, three phases.** `handle_message` builds one `_SlackTurn` per call and runs
`_dispatch_before_turn`, then `_run_turn`, then `_deliver_answer`; each returns whether
the next runs. The turn carries the call's inputs and the values one phase hands the
next, declared on the class, so reading one before it is set raises
`UnboundLocalError` as reading the unbound local did. Each phase body is the turn's
code as written: it opens with read-only aliases of the turn values it reads and ends
by copying onto the turn what the next phase reads, and `_run_turn` copies the routed
key, agent, status controller, answer stream and task onto the turn before the prompt
opens, which is where the stream loop hands each tool call and permission request to
`permission_ladder.py`. `test/test_handler_turn.py` checks every such read follows its
write and every copy has a reader, and pins the permit and verdict methods' order.

**What stays in the facade, and why.**

- `handle_message`'s signature, docstring and entry: inbound admission is checked there
  by `test_update_check_install_aware_background_work`, which reads the dispatcher's
  `handle_message`;
- `_build_phase_emojis` and the import-time phase table, because the facade's body runs
  before `compose`; `_VoiceConfig`, `MessageContext` and `_condense_thinking`, whose
  defaults read facade constants; `_display_redactor`, the canonical-order redactor the
  delivery's fallback egress passes to `redact_for_display` (so `security_posture` lists
  the facade as non-egress); `_CompactionReplay`, the type of `handle_message`'s
  own `_compaction_replay` parameter; `_iter_cc_agent_names`, the companion-plugin agent
  walk, below the `_CC_AGENT_NAME_RE` matcher it reads: the plugin home path it names is
  a line the internal content scan judges whenever a change adds it;
- the module state, and the ACP and provider import lines the agent-SDK boundary
  baseline counts, which the owners read as facade globals.

**Guards that read the turn's code by path.** Repository guards read these constructs
by path, AST, text or `inspect.getsource`, and each points at the file that holds them;
the contract test maps each construct to the exact files that hold it
(`_GUARDED_TOKEN_HOMES`) and fails when a holder gains or loses one:

- `turn.py`: the turn-ceiling gate and the Working block it deletes (`test_turn_ceiling`),
  the session claim (`test_options_click_validation`), the memory-store resolution
  (`test_memory_v2_isolation`), the re-injection consume / rearm beside
  `check_context_usage` (`test_reinjection_gate`), and the except arms with the success
  clear of the shared-death streak (`test_runtime_death_is_a_process_event`);
- `permission_ladder.py`: both hook consultations (`test_hooks`), the four ladder approve
  sites and the click's (`test_transport_permission_floor`), and every `reject_tool` site
  with its steer window in one file (`test_messaging_deny_notice`);
- `delivery.py`: the registered "Slack messages" sink (`security_posture`), the verdict
  and permit region, the decorator re-redaction and the two
  credential log lines (`test_security_posture`'s log census, the SAST baseline), the
  OPTIONS token and footer record (`test_options_click_validation`,
  `test_slack_options_lifecycle`), and the auto-title pin and claim in textual order
  (`test_messaging_auto_title`);
- `agent_names.py`: the labelled agent-spec reads (`test_agent_spec_hardened_reads`'s
  call-site tables);
- the persistence sites in `dispatch.py` and `delivery.py` (`test_persist_off_loop`), and
  the sessions keyword's collector-failure audit in `dispatch.py` beside the delivery's
  two decorator log lines (`test_security_posture`'s log census, keyed by path).

Guards whose rule spans code by path read the facade and every owner:
`test_run_config_write` (the `!agent` / `!channel` config writes), `test_safety_override`
(the `!yolo` grant-lifetime copy), `test_name_grant_surfaces`, `test_slack_status_keyword`
and the guards above that read `handle_message`'s source read it with its phases as one
text. `stall_attribution` names `slack/handler_runtime/` beside `slack/handler.py` for the
Slack surface. `security_posture` registers `slack/handler_runtime/delivery.py`, which
runs the final redaction pass on the posted answer and reasoning, as the "Slack messages"
sink, and `NON_EGRESS_REDACTION_MODULES` lists the facade and the other redacting owners.

**Where new code goes.** A new `!` command is a `_bang_<name>` coroutine in
`commands.py` plus its entry in `_handle_slash_command`'s table. A new short-circuit that
answers a message without a turn goes in `_dispatch_before_turn`, above the OPTIONS
expiry. A new turn decision goes in `_run_turn`, a new permission rung in
`_answer_permission_request`, and what a finished turn posts after its answer in
`_deliver_answer` (building blocks in `finalize.py`); a value one phase hands the next is
declared on `_SlackTurn`. New per-turn Slack presentation of the answer is an
`_AnswerStream` method; new prompt context gathered from Slack goes in `turn_context.py`;
an access predicate or grant in `access.py`; the approval prompt's shape and click
handling in `approvals.py`; reactions in `reactions.py`; voice in `voice.py`. A construct
a repository guard reads by path moves only together with that guard.

## Event and interaction owners

`slack/events.py` and `slack/interactions.py` are the import paths and the patch surfaces of
Socket Mode event routing and of Block Kit interactive payloads. `events.py` keeps
`init_socket_mode` (the Socket Mode client and its listener) and `_route_message` (the
message router); everything else lives in the sibling owner modules below, one
responsibility each. Each facade keeps the import header it had and installs a mirror
(`kiro_crew._facade_mirror`): a read of
`kiro_crew.slack.events.<name>` is served by the owner that binds the name, and a write
through the facade -- `monkeypatch.setattr`, `mock.patch` -- reaches every owner holding it.
An owner imports only the owners listed before it, never its facade, and logs as its facade
(`kiro_crew.slack.events`, `kiro_crew.slack.interactions`). The slash-command and
view-callback registrations run at import, beside their handlers, except the Forward to
Agent submission, which `init()` registers.

| Owner | Responsibility |
|---|---|
| `slack/events_block_text.py` | Text recovered from a message's Block Kit blocks and attachments: rich text, sections, tables, forwarded messages, a trusted bot's attachments |
| `slack/events_queue.py` | The session queue around a running turn: queue tags, `!stop` holds (`slack_stop_in_flight`), the drain and `_dispatch_queued`, a `!jobs` answered ahead of the queue (`answer_jobs_now`), and the hold across a reconnect (`hold_if_slack_down`, `resume_held_slack_drains`, `give_up_held_slack_work`) |
| `slack/events_slash.py` | `/kirocrew` and its sub-commands: `SLASH_REGISTRY`, the handlers, `_handle_slash` |
| `slack/restart_in_place.py` | `/kirocrew restart` on a gateway no generated service definition launched: starts the in-place restart and reports a late refusal (outside the facade family; `_handle_restart` imports it when it runs) |
| `slack/events_home_tab.py` | The App Home tab (`_publish_home_tab`) |
| `slack/events_voice.py` | Voice memo download, transcription and the no-words note |
| `slack/events_inbound.py` | The inbound-event checks the listener and the router share: `SeenCache`, the trusted-bot turn ledger, thread-follow admission, the single-session DM check and the key a Stop there addresses, `message_deleted` handling, the capability re-read on each socket connect |
| `slack/interactions_context.py` | What every handler shares: `_orch`, `VIEW_REGISTRY`, `ack_button` and the cron/subagent acks, the tracked-channel scope probe, and `_start_interaction_turn`, which starts the turn an interaction opens as the thread's router task (once the key is free) so the queue drains when it ends |
| `slack/interactions_modals.py` | View submissions, the Forward to Agent shortcut, the config-panel and voice-config modals |
| `slack/interactions_settings.py` | Channels modal, user and channel pickers, default-agent selector, allowlist and track-channel approvals |
| `slack/interactions_options.py` | OPTIONS controls, `action::` buttons, the thread-to-dashboard import |
| `slack/interactions_sessions.py` | Stop, resume, end and new-session buttons |
| `slack/interactions_approvals.py` | Native tool-approval buttons, review-mode drafts, and the bridged-action press (`bridge_action_*`, the Approve and Deny on a bridged pending approval, behind the `bridge_approvals` preview; see app-notifications) |

`interactions.py` keeps `init`, `dispatch` and `_handle_resume_choice` (with its lock table
and closed-tab notice): the choice's session-file lookup is a stat inside an `async def`
that the sync-io gate's fs baseline records against `interactions.py`, and `dispatch`, the
route from an interactive payload to its handler, is its caller. `init()` writes `_orch`
through the facade, so the facade and every owner that reads `_orch` hold the same
orchestrator. New work goes to the owner of its responsibility;
a construct a repository guard reads by path moves only together with that guard.

## APIs

### Slack App OAuth Contract

The bundled `slack-manifest.yaml` is the setup source of truth. Its bot scopes
are `app_mentions:read`, `channels:history`, `channels:read`, `chat:write`,
`commands`, `files:read`, `files:write`, `groups:read`,
`im:history`, `im:read`, `im:write`, `reactions:write`, `users:read`, and
`users:read.email` (Share Slack access adds a person by email with
`users.lookupByEmail`). That one is in `slack_manifest.OPTIONAL_BOT_SCOPES`: the
manifest drift check (`manifest_status`) neither reports an install without it as
needing an update nor offers it as a leftover to remove, since only the
add-by-email needs it and its refusal names it.
The Slack Code switches add gated scopes: `assistant:write` with agent
sessions; `canvases:write`, `channels:write.invites`, `chat:write.customize`,
`code_channels:manage`, `groups:history`, `groups:write.invites` and
`pins:write` with code channels. Without code channels the manifest carries `canvases:write` on a
commented line (`slack_manifest.CONDUCTOR_CANVAS_SCOPE`): a Conductor thread's
canvas of its channel's work uses it when the owner adds it, an install without it
is not out of date, and `manifest_status` does not offer it as a leftover while
`slack.thread_conductor` is on.
`groups:history` and `message.groups` come with code channels, which can be
private and answer every message. Without that switch the manifest offers both
on commented lines (`slack_manifest.PRIVATE_HISTORY_SCOPE`): an @mention in a
private channel arrives as `app_mention` without them, but a thread reply with
no @mention, history reads and a tracked private channel need them. An install
that holds the scope is not offered it as a leftover. What the install holds
does not change the manifest (`GET /api/slack/manifest` and `kirocrew manifest`
render the same text; the deep link is it without comments): an existing app that holds both keeps them
only if the owner uncomments both lines before saving the manifest, which the
commented lines say, as does a line under **Copy manifest YAML** in Settings →
Messaging Channels → Slack while code channels are off. A commented entry is written
`#- <name>`, so the manifest stays valid when only the `#` goes. The base events are
`message.im`, `message.channels`, `app_mention` and `app_home_opened`;
`file_change` and `member_joined_channel` are not subscribed (no handler acts
on them).

The gateway constructs every Slack client with `SLACK_BOT_TOKEN` and holds no
user token, so without the Slack MCP switch the manifest asks for no user
scope.

The Slack MCP switch (`slack.slack_mcp`) is in `slack_manifest.FEATURES` but has
no bot scope, so it is not in `FEATURE_SCOPES` and the capability probe, latches
and runtime gate never see it. With it on, the manifest adds
`settings.is_mcp_enabled`, `oauth_config.pkce_enabled` and the redirect URL
`http://localhost:48106/callback`, and its user scopes become exactly the
read-only set the Slack MCP server needs (the Slack Connections card's
`recommended_scopes`). With it off, the rendered manifest is byte-identical to
the one without the switch.

The manifest's one slash command is `/{{COMMAND}}`, rendered by `slack_manifest.slash_command(alias)` as `kirocrew-<alias>` (lowercase, cut to Slack's 32-character limit), because Slack resolves command names across a whole Enterprise Grid org and two installs registering the same `/kirocrew` collide. The dashboard's default alias `kirocrew` keeps `/kirocrew`. Slack delivers only commands the app registered, so `_handle_slash` and the code-channel router (both through `slack_manifest.is_app_command`) answer the live `/{slack.command}`, the shown `/{orch.slack_command}`, and every name `slack_manifest.MANIFEST_COMMAND_RE` matches (`/kirocrew` and `/kirocrew-<alias>`), whichever manifest created the app; no restart is needed. `kirocrew manifest` still prints the `kirocrew config set slack.command kirocrew-<alias>` line (applied live): `GET /api/slack/manifest` with no alias renders from the saved `slack.command`, so saving it is what keeps a later manifest update on the alias name. Once the owner gate passes, the typed name becomes `orch.slack_command`, so usage replies, the fallback help, the Home tab and the code-channel pickers name a command this app registered even while `slack.command` is the default; a `slack.command` change sets it again. Owner gating and the deny audit are the same for every answered name. Any other name is dropped.

### `run_gateway(cfg: KiroCrewConfig, *, no_dashboard=False, no_crons=False, no_tunnel=False, no_open=False, port_override=None, json_ready=False, approval_mode=None, test_mode=False) -> None`

The keyword arguments mirror the `gateway` flags; [cli](cli.md) owns the flag table.

Starts the Socket Mode listener. Blocks until SIGINT/SIGTERM. When `no_crons=True`, the `CronService` is instantiated but not started — cron jobs are visible in the dashboard but not executed. Use for multi-instance setups where a single primary instance handles cron execution. On shutdown, `_shutdown` first calls `dashboard_state.close_ws_for_shutdown()`, before its first slow step: every dashboard socket closes with 1001 (going away), together and bounded by `gateway_shutdown_budget.SHUTDOWN_WS_CLOSE_SECS` (1 s), so the page marks itself offline within about a second of the stop instead of reading "online" through the teardown while its reads fail. From the moment `shutdown_event` is set `ws.api_ws` answers an upgrade 503 (`gateway_stopping`) and opens no socket, and an upgrade that passed that check before the stop closes with 1001 instead of registering, so a tab's reconnect cannot reach the stopping gateway. Nothing a person needs rides those sockets after the early close: a cut turn saves its text as it unwinds and a notification is persisted before it is pushed. The teardown still calls `dashboard_state.close_all_ws()` before `AppRunner.cleanup()`, which also stops the turn heartbeat and the flush loop, to prevent 30s hang from blocked WebSocket `async for msg` loops. Pinned by `test/test_shutdown_closes_dashboard_sockets_first.py`, `test/test_dashboard_state_close_characterization.py` and `test/test_dashboard_ws_close_log.py`. Its `👻` status lines are plain `print()` calls; the `gateway` entrypoint line-buffers a non-terminal stdout once before this runs, so they reach a service manager's log as they are printed — the contract is in [cli](cli.md#gateway-and-doctor-stdout-is-line-buffered-off-a-terminal).

Right after naming the default executor, a step running off the event loop drops every inherited scratch export naming a directory under the managed scratch root from the gateway's own environment (`agent_scratch.drop_own_inherited_scratch_env`, the rule the agent launch tail applies to a child, [acp-client](acp-client.md)), clears `tempfile`'s cached default and re-points each dropped `TMPDIR`/`TMP`/`TEMP` at the default it resolves next, so a native Windows child does not fall back to the user's profile directory. A gateway started from inside an agent session of the same data home otherwise keeps that session's `TMPDIR` as its own temp: a directory another pid owns, which the hourly sweep reclaims once that owner is dead, after which every `tempfile` write in the gateway (the state-import upload spool, knowledge staging, the STT upload) raises `ENOENT` until a restart.

A temp directory deleted later, while the gateway runs (a `TEMP` on a drive that went away, a folder deleted by hand), is caught only where a request makes its temp file or folder: attachment ingest (`messaging.attachments`), the registry pipeline's scratch and git-home dirs, theme install, deploy staging and every script cron run call `live_temp_dir.live_temp_dir()` first. When the cached directory is gone it clears `tempfile`'s cache, re-resolves through `tempfile`'s own candidate chain (never recreating the directory), logs one warning, and re-points every present `TMPDIR`/`TMP`/`TEMP` key of the gateway's environment at the result, so later children get the same directory; absent keys stay absent. The move is process-wide until a restart. Any other `tempfile` caller that passes no directory still raises until one of those entry points has run ([#58595](https://github.com/kirodotdev/KiroCrew/issues/58595)).

At the top of `GatewayOrchestrator.run()` a task starts `workspace_boot_wait.wait_for_saved_workspace()`, and `run()` awaits it right before `_init_task_runner()`, the first boot step that resolves the workspace root (it fixes the task runner's folder before the dashboard binds). The wait overlaps every step before that point and costs a healthy boot one read of `workspace_dir` and one existence check, off the event loop. Only when the saved workspace root is not there yet (a volume that mounts a few seconds after login) does it re-check about once a second, one check at a time, for at most 15 s, logging one warning when it starts and one when the 15 s pass with the root still not there; then the root resolves as it always does ([config](config.md#workspace-root)).

### Automatic apply on a managed-venv install

**One unattended path restarts a running gateway for an update: the overnight
update** ([decision](../../decisions/2026-12-08-updates-install-overnight-and-never-pop-up.md),
superseding in part the
[2026-11-10 decision](../../decisions/2026-11-10-updates-never-restart-a-running-gateway.md)).
Two other restarts exist, each once idle: a policy refresh that refuses the bound
address ([decision](../../decisions/2026-11-25-a-refused-bind-address-restarts-the-gateway-once-idle.md),
[governance](governance.md)), and the desktop app restarting the gateway it started
when its window shows the fallback page (below, "The stale-asset watchdog reports").

The update coordinator (`update_schedule._run_update_checks`) checks at boot,
every 12 hours and once a night: `update_overnight.sleep_until_next` wakes it at
the interval or at the next local 00:00 plus a per-host jitter (up to 20 minutes,
seeded from the install id, else from the host name and data home when no id was
minted), whichever comes first. The night follows the configured zone, else the
host's (read afresh at each wait), else the process's current UTC offset (`local`).
A night whose window closed before the wait woke, because the host slept or its
clock or zone moved, is skipped. While the gateway runs its own night
(`overnight_update` on and no desktop app hosting it, which runs its own), one
INFO line names the first skipped night and the next night to run (also the first
night whose time came after the update check before the wait began, when its
window ended before the check did: the coordinator passes the check's start as
`since`), and each wait
that follows `local` says so; both pass the log's default WARNING gate
(`log_gate.info_past_default_gate`). With `overnight_update` on, it
builds a new version BESIDE the running install and leaves it staged. That is only
possible on a `cli.sh` managed-venv install; a git checkout (`git reset`) and a
policy `apply_command` rewrite the tree the process serves from, so
`update_capability.auto_update_effect()` derives `notify` for them (`manual_only`,
the route kept so a person's Update works), and the coordinator only publishes the
verdict and lights the badge (`push_refresh("update_available")`). Its
"Update overnight is on, but ...; notifying instead" line is logged only where
`update_overnight.applies()` is False: where the night restarts onto the update (an
edition's `overnight_target()`, a headless Windows desktop install), no line says a
person applies it. A policy
`min_version` floor stages the same way on a managed venv, and notifies elsewhere.
The removed update prompts' `dashboard.update_nudge` record is not read.

A night's wake runs `update_overnight.run_night` after the check, in the same
task, so the check, a staging build and the restart never overlap:

- what it restarts for (`waiting_version`): a staged managed-venv build
  (`update_restart_ready` `staged`) that the re-exec reaches
  (`wheel_apply.restart_reaches`) while the last check still offers that version
  with no channel move pending (`_offered_now`) and the install's effect, derived
  fresh, still installs on the wheel route (`_wheel_installs`: `install`, or
  `mandatory` below a policy floor while `unattended_apply_allowed()`; a policy
  that turned unattended applies off stops it), or a version the edition's
  `GatewayLifecycleProvider.overnight_target()` names. A gateway a service or the
  launcher started through `crew-venv-current` never builds beside itself
  (`wheel_apply.relaunch_before_apply`), so when the check offers an update its
  night arms it (`update_next_start.arm_if_unarmed`, `relaunch_first`) and restarts once:
  the next start applies it before it serves or resumes anything
  (`update_boot_apply`, the path an approved update takes there) and execs the
  new tree, so the night cuts running work once. A build whose promotion would
  detach the sandbox's userns AppArmor profile
  (`wheel_apply.userns_reattach_needed`) is not armed: it waits for the
  operator, as the scheduler's own apply does. Before its last count of work
  nothing resumes, the night takes the restart's admission (`_restart_admission`,
  forced: pause, drain and fence, no busy judgement), so no workflow run or
  script cron can start between that count and the restart; work found then
  releases it and the night ends. The night never stamps or drops an arm a
  person made: with one already standing it arms nothing, restarts onto that arm
  when it names the same version, and otherwise leaves the night to the person
  (`armed`). A restart that did not get past its point of no return
  (`update_ownership.restart_commit_count()` unchanged: `_restart_gateway` bumps it with `restart_closing_sessions()` right before it records the cut chats and closes the sessions, after the cron stop) takes back the night's
  own arm (`disarm` by its stamp) and rewrites its attempt as a spent night with
  no `to`, so the next start neither installs an update nobody restarted for nor
  marks its version as failed; that holds for a refusal, a record write that
  raises, and a cancel at any await, because the arm and record writes run to
  their end on their thread before the cancel goes on (`_to_end`). A record an older build wrote for a
  same-version relaunch (`relaunched`) leaves the night open. Apart from that
  arm it never runs an installer, so the host step-up, a channel move, a source
  override and a policy-managed host keep the badge only.
  A gateway the desktop app hosts is skipped (the app runs its own cycle; a
  version the app's restart did not bring in reaches the next gateway it starts in
  `KIROCREW_OVERNIGHT_NOT_INSTALLED`, and that gateway's `settle_last_night`
  posts the bell entry for it). A
  headless Windows desktop install (`_desktop_installs`: `headless_desktop_install`,
  no policy provider, no `KIROCREW_CDN_BASE` override, `unattended_apply_allowed()`,
  and `desktop_installer_update.local_checks`, the refusals `prepare` makes before
  it reads the feed, so an all-users install under an account that is not an
  administrator is never restarted for an update it cannot install; and the
  Windows PowerShell the next start's signature check runs (`_powershell`) found
  and in FullLanguage (`powershell_language_mode.full_language`, one probe per
  process, shared with voice resolution), so a host without it or in Constrained
  Language Mode, where that check refuses, is not either)
  takes the same arm and one restart for the version the check offers, unless the
  desktop app runs from the install then (`desktop_app_running`): its next start
  hands the signed installer to the silent helper (the boot hand-off below), which
  installs it and starts the gateway again, and that start resumes the cut chats.
  Before the arm, while the gateway still serves, that night runs
  `desktop_installer_update.prepare` for the version (the feed read, the download
  and the digest and signature checks the start would run), so the start reuses
  the verified file. A refusal there arms nothing and restarts nothing: the night
  logs the reason, keeps it as `pending_apply_error` unless an update is armed
  (`keep_error_unless_armed`), and returns `refused`.
  `overnight_update_applies` answers true there (decision entry of 2026-12-13).
- guards: a version other than the running one; at most one restart a night
  (`overnight_update.json` in the data home; `settle_last_night` at the
  coordinator's first cycle marks a restart that came back on the old version and
  posts the one bell entry, and the next night tries that version again), read
  before what waits, so a spent night returns `done_tonight`, or `restarted onto
  <version> tonight` when the record's `to` is the running version (the first run
  after the night's restart), and does not look again; a
  `restart_refusal()` or a `_resolve_restart_target` refusal ends the night, and so
  does a headless desktop install's staging refusal (above).
- settling: when `note_boot` finds the running version is the record's `to`, it
  logs `Overnight update: now on <to> (from <from>, night <date>)` at INFO; the
  record keeps `settled_at` and `result` (`installed`, or `not_installed` for a
  restart that came back on the old version), which `status_fields` serves as
  `overnight_update_last` (`null` with no result).
- looking again: a night whose `run_night` found nothing to restart onto
  (`nothing`, or `changed`: `update_overnight.look_again_tonight`) runs it again
  every `RECHECK_SECS` (15 minutes) until the window ends
  (`_look_again_tonight`, through `retry_in_window`), so a version an install
  manager installs after the night's first look (a Builder Toolbox sweep at 01:46,
  say) still comes in that night. A look runs no update check, so it adds no
  network call: `run_night` reads what is installed (the edition's
  `overnight_target()`) or staged; only a headless desktop install's look that finds
  a version to restart onto reads the feed and stages its installer first. A restart, a refusal, the switch off or a
  closed window ends the looks; the once-a-night guard is unchanged. A look that
  finds the same nothing logs below the default level, so a night still logs one
  line. A night whose staging build was put off keeps its short retry instead.
- the line: `Overnight update: <text>` at WARNING, where
  `update_overnight.said` reads the returned word as a sentence (the words stay
  the return values `look_again_tonight` reads). A `nothing` night names why: the
  last reason a route read gave (`relaunch_first`'s for the offer, with the last
  check's status, and on its own route; otherwise `waiting_version`'s, such as
  no update build staged). `test_update_overnight_line.py` pins both.
- the restart waits for nothing (decision entry
  `2026-12-13-the-overnight-restart-waits-for-nothing-and-resumes-every-chat.md`,
  superseding the grace and the waits of 2026-12-08): it reads why the gateway is busy for the
  log (the quiescence census and `overnight_busy()`), then
  `_restart_gateway(state, force=True)`. Work the next start is not proven to
  resume (`_unresumable_work`, an allowlist: every holder of the in-flight census,
  every cron fire, message cron run and claimed cron run, less the turns of the
  dashboard chats the restart record resumes, `restart_resume.cut_slots`, and
  sub-agent work as `SubagentManager.restart_unresumable_count` names it) is
  counted once admission is closed and logged as cut; it is never waited on.
  Before the restart it re-reads the target (`waiting_version` or
  `relaunch_first`) and stops when it moved (`changed`), and re-reads the zone: it
  restarts only while it is between midnight and the window's end in the zone in
  force then (`window_closed`). The pause, the bounded callback drain and the
  fence still run; `restart_resume.record_running_slots` records every chat with
  a running turn in the order its run started, then every chat whose last turn
  ended on the "install removed" card (`restart_resume.cut_by_removed_install`:
  an update deleted the folder the gateway runs from, so no agent could start
  until this restart; only a card stamped after this process started counts, so
  a card an earlier process wrote is left to the person), and the next start
  resumes them in that order. A desktop
  app's stop records the same set in the last-stop record.

`test_update_overnight.py` pins the zone, the trigger, the guards and the route
table. A person's click on Update only ARMS the update, which applies at the next
start (see "Update arms, the start applies" below).

When the coordinator stages an update on a `cli.sh` managed-venv install
(`overnight_update` on, or a policy `min_version` floor that outranks it; the check's
snapshot carries an installer command, `running_from_managed_venv()` is true,
and `update_capability.auto_update_effect()` yields `route=wheel`; see
[cli](cli.md), which owns that effect), `_auto_apply_wheel_update` runs
`wheel_apply.run_wheel_apply`. `POST /api/update/approve` runs the same helper,
and `kirocrew update` drives the same engine (`wheel_engine.apply_wheel_update`);
the engine itself is described in
[rfc-update-architecture](../../request-for-change/rfc-update-architecture.md).
Nothing on this path re-runs `cli.sh`, which moves the live venv aside and
rebuilds it in place.
The staged tree carries the running install's optional extras; the packages
it did not carry are named in a `Note:` line that goes to the gateway log
(`release_apply._apply_wheel`), since an automatic update has no viewer.

The gateway takes its running tree's liveness hold immediately after the
optional `KIROCREW_READY` print, through
`asyncio.to_thread`, fail-open with a debug log. Neither the import nor the
filesystem work runs on the pre-readiness boot path. The update coordinator
starts only later, after channel transports, so its first check-and-apply cycle
runs after the hold completes. Other CLI commands, including MCP servers,
take the hold in `cli.main` after argument parsing.

- **One preflight, one order** (`wheel_apply.preflight_bases`, shared by all
  three callers): the policy source pin on the feed base and then the artifact
  base, then the shape of `KIROCREW_CDN_BASE`. A refusal relights the badge and
  fetches nothing. A release version outside the engine's grammar
  (`wheel_engine.check_release_version`; the unsigned feed is read before the
  signed manifest, and the feed check admits a wider grammar) is refused before
  anything names its tree: the coordinator logs it and relights the badge, the
  CLI exits on its failure path, and the approve route answers `approve_refused`
  and releases the update lock.
- **Operator-only promotions wait.** When the host restricts unprivileged user
  namespaces, the `kirocrew-userns` AppArmor profile applies to the launcher
  today (`apparmor.service_profile_attachment`, the predicate `kirocrew doctor`
  reports), and its attachment does not cover the promoted tree's launcher
  (`apparmor.attachment_covers`), promotion would move that launcher out of the
  attachment and the next fresh service start would run unconfined
  (`wheel_apply.userns_reattach_needed`). The `crew-venv-*/bin/kirocrew` (or,
  with the installer's venv, `crew-venv{,-*}/bin/kirocrew`) attachment
  `service install` renders for a managed install covers every version's tree,
  so only a profile naming one tree's exact path waits
  ([security](security.md), "The service attachment follows updates").
  The unattended apply stops before it builds and sends one notice per version
  naming the two commands (`kirocrew update`, then `kirocrew service install`).
  A policy floor in that state is retried on the short cadence rather than left
  for the check interval. The approve route and the CLI proceed, and after
  promotion name only `kirocrew service install`
  (`wheel_apply.userns_reattach_after_apply`), since the update itself is done.
- **Off the stable link before the build.** A gateway an earlier version
  restarted as `crew-venv-current/bin/python3` keeps that spelling in
  `sys.prefix`, so every module it imports later resolves through the link, and
  a promotion under it would load the new version's code into the running one.
  When `wheel_apply.relaunch_before_apply` reports that shape, the coordinator
  builds nothing and restarts nothing: it relights the badge, and the update is
  a person's to apply (the approve route does not promote under it either: it
  arms the update for the next start, and the boot-time apply promotes).
  Once the gateway has been restarted onto its resolved tree, the next cycle
  builds.
- **Built beside the served tree, with admission open.** The apply runs on the
  single-worker `mc-update` executor; a second apply in the same process
  answers `busy` before it is submitted, unless its caller already holds the
  update lock (the approve route takes it before it spends the nonce), since
  every other apply then loses on that lock. The approve route also refuses
  (`approve_restarting`, before the lock and the nonce) while a gateway restart
  is under way or a committed `restart --when-idle` hold promises one, whose
  exec would stop the apply before its outcome is audited, and again
  (`restart_pending`, after the grant, recording `denied` and releasing the
  lock) when either begins during the approval's awaits, read with no await
  between the check and the launch; the install task reads both once more at
  its start, before it is counted in flight, and refuses the same way with a
  terminal `failed` frame, since the approval has already answered; while a
  dashboard restart is under way it pushes no frame, because that restart has
  already pushed `restarting` and a failure after it reads as the restart
  refused.
  Turns, crons and spawns keep running for the whole build; nothing pauses until
  the restart. A caller-held update lock is released exactly once by the
  `mc-update` worker's `finally`, after the engine finishes, including when a
  cancelled caller's grace expires first; loop cleanup and completion callbacks
  never unlock or close it. If executor submission fails, the caller releases
  it through `asyncio.to_thread`. Approve refusals also release through
  `asyncio.to_thread`; those cleanup jobs are shielded from caller cancellation.
- **Staged, not restarted.** On promotion the coordinator records "update ready,
  restart to use it" (`kiro_crew.update_restart_ready.mark(REASON_STAGED, version,
  mandatory)`) and pushes `update_available`. The note is in memory and
  process-wide, because a restart replaces the process and with it the reason for
  the note. The status frame carries it as `update_restart_ready`,
  `update_restart_ready_version` and `update_restart_ready_reason`
  (`status_update_fields`, `status_snapshot`). Every writer of the note records
  the version that was on offer: the coordinator and the approved in-app wheel
  mark the version they installed, and `note_installed_beside` marks the offered
  version only when the restart tree holds exactly it, leaving a tree with any
  other version unnoted until a check offers that version. So within a lane the
  staged version is never newer than the offer, and a staged version newer than
  the offer was staged from another lane (an insider `0.14.1rc2` staged, then
  Stable picked with its feed at `0.14.0rc5`), where a restart would start it
  and skip the switch. The update pill reads "Update ready", and the About
  page's update card offers Restart only for the offer itself
  (`useInstalledAndWaiting`, `staged === offered`); any other staged version,
  older or newer, keeps the offer's install action.
  A diagnostics bundle the dashboard collects compares the running version with
  the staged one while no live-target pointer is set and
  `wheel_apply.restart_reaches` still holds for it ([cli](cli.md),
  `kirocrew doctor --bundle`). A cycle that finds the same version already
  staged builds nothing. No restart is scheduled, queued or retried; the new version starts at the next restart or
  stop a person chooses, or at a fresh start. The same note carries three other
  causes: the approved in-app wheel (`updates_step_up`
  stages it and marks `REASON_STAGED`; it never restarts), an offered version
  another process installed (`kirocrew update` in a terminal, a re-run of the
  install script: `updates_check.note_installed_beside` marks `REASON_STAGED`
  when the tree a restart would exec (`wheel_engine.respawn_executable`, a
  versioned `crew-venv-<version>` or the fixed `crew-venv` the install script
  rebuilds in place; a tree outside the managed layout, such as a pipx venv,
  never counts) holds the offered version in its `kirocrew` (or LTS
  `kirocrew-lts`) dist-info, the
  same read still holds under the layout's update lock taken without waiting (a
  writer still holding it, such as an install script run that may yet roll back,
  means "ask again on a later frame"), and no live-target pointer is set, from the update check and from every status frame
  while that version is offered and not yet noted, so an open tab learns it
  within one frame), and the stale-asset watchdog's vanished bundle
  (`REASON_ASSETS_GONE`). The interpreter a restart would exec is
  `respawn_executable()`: the stable link's RESOLVED tree. No tree is called
  ready when that would not exec the promoted one (`wheel_apply.restart_reaches`;
  `respawn_executable` falls back to the running interpreter when the link
  cannot carry a restart): the successor would run the old version. The
  coordinator sends one notice naming the installer re-run instead; the approve
  route pushes it as its `failed` step. 
- **The restart idle check is a read, until its last ask.** `kirocrew restart --when-idle` asks the
  host-only `POST /api/restart/when-idle` (`dashboard/handlers/restart_gate.py`)
  whether a restart now would cut work. A plain ask reads the one quiescence census
  (`DashboardState._quiescence_probe`, `quiescence.assess`) and answers `{idle,
  turns, background, service_managed}`, where queued messages and approval cards
  fold into `background`, plus `held_off` (`removal_in_progress` or
  `cutover_in_progress`, from `restart_pending.refusal(committed=False)`) while a
  worktree removal or a cutover's writes are in progress, which `kirocrew stop` and
  the CLI's stop and spawn read before they end the gateway ([cli](cli.md) → Stop
  Command). It pauses nothing and holds nothing, so an `idle` answer is
  only a snapshot. The CLI asks an `idle` answer a second time at once, and that ask
  sets `commit`: the handler then runs `restart_admission.admit_restart(force=False)`,
  the same pause, drain, census and fence as the dashboard restart below, so a turn
  that starts after the answer is spooled instead of cut. A refused commit answers
  `idle: false` (with the counts, or the refusal `reason`). A claimed cron run,
  from its claim to its end (its jitter wait and a reminder's delivery
  included), is in no census count unless it runs a script, and a stop cancels
  it with nothing to rerun it. So both asks count each claimed run that is not a
  running script once as background work (`CronService.claimed_job_ids` less
  `_running_script_ids`, read by `restart_admission.gate_cron_claims`, wired as
  `DashboardState._restart_cron_claims`, folded in by
  `restart_admission.with_cron_claims`; the commit's `admit_restart` refuses
  `work_in_flight` over it), as do `POST /api/restart {"force": false}`,
  `GET /api/restart` and the bind-refresh restart (`updates_apply._restart_census`).
  All of them count a chat's live background job (running, or Claude's `launched`) the same way
  (`restart_admission.background_jobs`, joined to the cron claims by
  `gate_uncounted_work`, holder kind `background_job`, named by its chat): its turn
  ended, so the census has nothing for it, but the restart stops its engine and the job
  with it. A cron run's or a sub-agent's job is not counted again beside its run. Every commit answer also carries `cron_claims`
  (`restart_admission.cron_claims`, wired as `DashboardState._cron_claims`):
  every claimed run plus unfinished cron fires. The desktop app stops an idle
  older gateway with no dialog only when it is 0. The CLI's `--when-idle` restart
  reads an idle commit answer with `cron_claims` above 0 as busy and releases its
  hold, and the desktop fallback-page restart stops only on a commit answer whose
  `cron_claims` is 0. A granted commit arms a
  `COMMIT_HOLD_SECS` (120s) timer that reopens admission if the caller never restarts
  or releases. While that hold stands the cron service claims no new run
  (`CronService.hold_claims`, wired as `DashboardState._hold_cron_claims`, set
  before `cron_claims` is counted): the timer claims nothing and keeps its last
  tick time, a manual run (the Run button, "Allow once and rerun now", an app's
  `run_job_async`, which returns `False`) is refused, the two routes with 409
  `code: restarting`, and a due job stays due until
  the release or the expiry ends the hold. A hand-over to an in-place restart
  (`restart_gate._hand_over_commit_hold`) ends the timer but keeps claims held
  until that restart's task ends: one that execs stops cron first, and one
  that stops short lets claims through again. The CLI sends `{"release": true}` when its restart fails, which reopens
  only a hold this route armed. The Remote Crew Update and Restart
  actions run that command on the remote ([instances](instances.md)).
- **The idle check route also restarts in place, for the CLI.** `kirocrew restart`
  on a foreground POSIX gateway sends `{"restart": true}` to the same route
  (`cli_restart_in_place.py`, see [cli](cli.md) → Restart Command), so a
  supervised gateway runs the exec the dashboard Restart button ends in
  (`updates_apply._start_gateway_restart`, shared with `POST /api/restart`, then
  `_restart_gateway`) and keeps its pid: a supervisor that started it keeps its
  child. The CLI cannot use `POST /api/restart`, whose owner gate needs an empty
  `app` claim a secret-authenticated caller never carries, and widening that gate
  would let every agent tool call, which holds the same secret, restart the
  gateway. `restart` must be the only true flag (with `commit`, `release` or
  `service_managed_only` it is `400 invalid_body`). On top of the route's own
  `internal_auth` and loopback checks (`403 restart_gate_not_local`), restart
  mode checks two things, both required (`restart_gate._restart_in_place`), on
  POSIX only.
  First the caller's shape, the same predicate that decides who reads names
  (`restart_gate._is_host_cli_caller`: no `X-Session-Key`, no `app` claim, and
  `is_dashboard_user` not `False`), else `403 restart_caller_not_cli`. Off POSIX
  restart mode then refuses with `403 restart_in_place_unsupported` before any
  provenance lookup: an exec there starts a new process, and the host-owner
  check below admits every peer unverified there (`win32-unverified`); the CLI
  never asks it there. The caller's
  shape is only headers and claims, and the local secret is readable inside the
  agent sandbox, so second the kernel-identified peer: the check
  `/api/token/local` mints an owner token on
  (`member_memory_auth.local_owner_bootstrap_provenance`, run on
  `executors.local_auth_executor()`) must return a provenance with no `app`,
  meaning an ordinary host process of the owner and not an app backend, else
  `403 restart_caller_not_host_owner`. The peer pid comes from the socket, never
  from a header. Only then, for a verified caller, the gateway itself: only a
  supervised gateway restarts in place, else
  `403 restart_in_place_unsupervised`, read before the orchestrator check, the
  commit hold and the join (`restart_gate._unsupervised_reason`). Supervised
  means no generated unit or plist launched it (`launched_as_managed_service()`
  false, else `why=service`), stdin is not its controlling terminal
  (`os.tcgetpgrp(0)` raises, else `why=terminal`), and it does not lead its
  process group while its parent is in that group (else `why=own_group`;
  `platform_compat.supervision_shape_failure`). A gateway in a terminal, a
  detached one, a job-control job, a service's main process and an orphan
  fail; a shell-script loop and a runit-style supervisor pass. The refusal
  touches neither the commit hold nor a running restart, which is not joined.
  The rule, its known misses and its false positive are in [cli](cli.md) →
  Restart Command. A CLI this refuses (another user, another namespace, an
  unsupervised gateway) falls back to its stop-and-spawn, as it does on any
  403. Every restart-mode
  decision writes one SEL record (`operation=gateway_restart_in_place`): each
  refusal with `reason=<code>` (an app backend adds `app=<name>`, an
  unsupervised gateway `why=service`, `why=terminal` or `why=own_group`), an accepted
  restart with `status=started` or `status=joined` and the provenance `basis`.
  No record carries the secret, and none carries the session header's text: a
  refused caller is named by the middleware's `app` claim, else as `session` or
  `unknown`. The records are best-effort (not `critical=True`), as
  `POST /api/shutdown`'s are: refusing the restart over a record that could not be
  written would not stop it, because the CLI answers every refusal but a removal's or
  a cutover's with the stop and spawn through `/api/shutdown`; it would only cost the
  supervisor. A committed
  hold (`_restart_commit_hold`, from `--when-idle`) is taken over: the restart
  calls `_restart_gateway(admission_held=True)`, which does not ask
  `admit_restart` again (that would refuse `pause_held_elsewhere`), is not
  forced, and reopens the admission if the restart stops before it commits; the
  preflight's `pause_held_elsewhere` is that very pause and does not refuse it,
  while `shutting_down` still does. The hold is read after the last await, and its timer is
  cancelled only once the restart task exists, so a refused ask leaves the hold
  and its timer as they were. Without a hold the restart is forced, like the
  dashboard Restart button's default. Refusals that need no side effect answer
  before the 200 as `409 {"ok": false, "error", "code"}`: the restart target
  (`restart_policy_unusable`, `restart_launcher_invalid`,
  `restart_interpreter_missing`), a removal lease or a
  cutover the restart must not cut (`removal_in_progress`, `cutover_in_progress`, read
  after the last await with no await before the task's hold; the CLI reports these two
  and `restart_policy_unusable` and stops nothing, see [cli](cli.md) → Restart Command) and, without a
  hold, the preflight (`shutting_down`, `pause_held_elsewhere`; with a hold,
  `shutting_down` only). Accepted:
  `200 {"ok": true, "status": "restarting"}`. A restart already running (its
  task is live, or any route holds `_gateway_restart_in_progress`, the update
  apply included) is joined with `"already_in_progress": true` right after the
  target check and BEFORE the preflight: that restart took the pause the
  preflight reads as `pause_held_elsewhere`, and a CLI told 409 there would fall
  back to stop-and-spawn beside a gateway about to exec. A joined ask leaves a
  committed hold and its timer as they were. `POST /api/restart` does not join
  first: it keeps its order (target, preflight, then its own task latch). A
  gateway with no orchestrator answers `503 restart_gate_unavailable` as the
  other asks do.
- **One quiescence predicate.** `kiro_crew.quiescence.is_quiescent(orchestrator)`
  (`assess` returns the counts) is the single answer to "may an update restart
  this gateway now?", and the edition imports it rather than keep a second
  census. Quiescent means: `_in_flight_work_counts` is empty, no message waits
  in a channel session queue (the allocation service session table) or a
  dashboard slot queue, no approval card waits (a dashboard slot's, or a typed
  reply prompt, `messaging.approval.pending_count`), nobody typed into a chat
  for `QUIET_WINDOW_SECS` (15 min), and a census last seen busy has stayed
  clear for `SETTLE_SECS` (60s, the hysteresis). A slot queue the restart hands
  back as it was is left out of that count: the slot is not `running`, nothing
  it holds is unsaved (`queue_persist_pending`), and every entry the queue
  writer persists (`durable_source`: held peer steers, then the queue) is a
  restored card nobody chose (`is_held_queue_entry`) that the durable bounds
  keep (`durable_queue_entries`). Any other slot queue still counts, since a
  restart would drop part of it or bring it back changed: one past those
  bounds, or one holding a live entry (a paused crew's send, a held peer steer,
  a cron or subagent message) or a chosen card. An open interactive session
  between turns reads as idle to the census alone, which is why the typing
  window exists. Typing is recorded where it enters, never at a turn: the
  dashboard chat send (`chat_send._api_chat_send`, person sends only) and the
  channel inbound admission (`dispatch_admission.admit_inbound_callback` and
  `hold_inbound_callback`, before admission can refuse). Only a person's message counts:
  Slack's socket listener admits every raw envelope (reactions, bot traffic, an
  unauthorized sender) before it knows the sender, so it passes `human_input=False`,
  and the routed message's own admission records the typing. The ledger rides the
  `SessionManager` (`_user_input_ledger`), not a module global, so two gateways
  or two tests never share a clock. `kirocrew chat` runs its own provider
  process and registers no session here, so the gateway cannot see it; a caller
  that must cover terminal sessions (the edition's update agent) checks them
  itself. The readers are the restart idle check (the full census), the
  user-clicked restart below and the bind refresh (`dashboard/bind_refresh.py`,
  which waits for the full census before it restarts for a refused bind address).
  No other unattended path reads it. A source that cannot answer (a queue
  or an approval probe that raises, the typed-reply prompts included) counts as
  one waiting item, so the answer fails toward busy.
- **The census names what it counts, only to callers that already list that work.** `_in_flight_work_census`
  is the one definition of what is counted: it returns a `work_holders.Holder`
  (`kind`, `name`, `since_secs`, `count`) for every item, and
  `_in_flight_work_counts` is the sum over the holders of one walk.
  `quiescence.assess` reads it twice in one synchronous step, the counts first
  (an orchestrator may answer those itself) and the names second, with no await
  between, so on the event loop both reads see the same state; work another
  thread starts or ends between the two reads can appear in one and not the
  other, which changes a name and never the decision.
  `quiescence.assess` adds the queue and approval holders
  (`queued_message_holders`, `pending_approval_holders`) and, only when
  something is counted, puts the merged list on `Quiescence.holders`: one entry
  per `(kind, name)`, longest running first, entries with no recorded start
  last. The counts decide; the holders describe them and change no admission
  outcome. `kind` is one of `turn`, `script`, `workflow`, `subagent`,
  `channel_handler`, `queued`, `approval`, `callback`, `refusal_write`,
  `update_build`, `task_runner`, or `unreadable` for a source that raised (its
  `name` says which source and nothing else). Only two kinds of work are
  named, each by an identifier a list route already shows both readers of
  names: a dashboard slot's turn, queue or approval by its slot key (`key`,
  `running`, `queue_depth` and `pending_approval` in `GET /api/chat/slots`),
  and a script or command cron by its job name and age (`name`, `is_running`
  and `running_since` in `GET /api/crons`). Everything else is counted
  unnamed: a session with no slot, a workflow, a channel handler, a job the
  schedule list leaves out (a goal check-in, the stale-wake job). A name is
  never message text, a session title or a path.
  A `workflow` is a `running` Crew engine run or a `running` Kiro Workflows run a
  live Kiro Agent process of this gateway drives (the router row's `driven`); a run
  of either engine paused by a person or on a plan approval is not counted. Router rows that cannot be
  read count as one `unreadable` item.
  - **Who may read a name.** A name identifies another session's or job's work,
    which the slot-visibility filter withholds from an app token, so names are
    read only through `Quiescence.named_holders()`, by two callers, each of whose
    answers carries the first five as `holders` and the rest as the number
    `holders_more`. One is the host-only `POST /api/restart/when-idle` (the local
    secret's `internal_auth` mark and a loopback peer), on its busy answer. The secret proves the call came from
    inside, not who made it, so the handler adds them only for a caller that
    declares no session and carries no app claim
    (`restart_gate._is_host_cli_caller`): the CLI on the host. A caller acting for a
    session (an app's or the person's script cron, an agent's or sub-agent's
    tool call, with `X-Session-Key`) gets the counts alone. This is the caller
    `GET /api/crons` and `GET /api/chat/slots` already answer in full; a
    process that holds the raw secret and omits its session key is that caller
    on every internal route, and this one tells it nothing those two do not. The
    other is `POST /api/restart`'s `409 work_in_flight` and `GET /api/restart`,
    which answers the same body as a 200 and restarts nothing (the desktop app's
    own restart reads it before it stops the gateway). The owner gate
    (`require_owner_dashboard_request`) answers only for the machine owner or a
    Shared Crew teammate, both of whom `GET /api/chat/slots?crew=all` and
    `GET /api/crons` already answer in full; an app token, an internal-secret
    caller and a non-owner dashboard session are refused before the census is
    read. Everything else a dashboard client or an app can receive carries the
    counts alone: `Quiescence.payload()` and `RestartAdmission.detail()` (the
    `update_progress` error step, a tier-0 event delivered to every app token,
    and the "Restart refused" log line).
    `kirocrew restart --when-idle` prints the names after the counts only when
    its stdout is a terminal; a captured run (Remote Crew over SSH or SSM, whose
    output tail the calling dashboard relays) prints the counts alone in its
    sentences. Outside a process Kiro Crew started for an agent, a captured busy
    exit relays the names on one stdout-only line before the busy marker, for the
    Remote Crew hub's update job, which only that hub's machine owner reads (see
    [cli](cli.md) and [instances](instances.md), `GET /api/instances/{id}/update`).
  - **What a name may contain.** A name can be text an agent or a remote party
    chose (a cron job name, a session key). `Holder.__post_init__` cleans every
    one where it is made (`work_holders.clean_name`:
    `terminal_safe.safe_terminal_line`, format characters such as the bidi
    overrides dropped, whitespace runs folded, the active credential policy
    through `platform.redact_via_context` for credentials and credentials
    inside URLs, then at most 64 characters; a host whose policy cannot be
    composed gets an empty name and the work stays counted), and
    `work_holders.describe` cleans the kind and name of each entry it is handed
    again, since the CLI reads them from another process.
  - **One piece of work, one entry.** Work a session runs is named by its
    dashboard slot: the provider and the channel queue are filed under the
    session key (`effective_session_key`, `dashboard:<slot>` or a channel-born
    slot's channel key) and the slot task under the slot key, and
    `work_holders.slot_names` maps the first onto the second. One turn shows at the
    provider, at the slot task and at the session task, so the census counts it once
    for its session key; a turn with no known session key always counts. Unnamed
    work is an entry with an empty name and a `count`.
  - **Ages.** Only a script or command cron has a `since_secs`, from the cron
    service: `cron_svc.running_since` for the start and `cron_svc.get_job`
    (cache-only) for the name. A run in `_running_script_ids` that the service cannot
    describe (no service, a job removed mid-run, a claim already taken) is still
    counted and listed by kind only.
  - An orchestrator that has no `_in_flight_work_census` (a stub, an edition's
    own) answers with its counts and an empty list.
- **The dashboard restart takes the same fence.** `updates_apply._restart_gateway`
  calls `DashboardState._restart_admission` (`restart_admission.admit_restart`,
  wired by `restart_admission.wire` when either server entry point starts, the
  dashboard or the API-only one) after it resolves its
  launcher and before it saves a slot: pause admission
  (`pause_turn_admission_for_update`, holder `"dashboard_restart"`), drain
  callbacks bounded by `_UPDATE_DRAIN_TIMEOUT_SECS`, read the census, and
  fence. Work in flight REFUSES: admission reopens, the restart returns `False`
  and the reason goes out as an `error` update-progress step. The census is
  never waited on (a refusal is cheap and the caller asks again; waiting would
  hold admission closed for a restart that may not come). An explicit restart
  is a person's own act, so it drops the typing window and keeps the rest.
  `force=True` skips the census judgement and the wait on running turn and
  handler tasks (`_drain_update_callback_work(include_turns=False)`: the person
  confirmed cutting them and `close_all()` unwinds them, so waiting only ended in
  `callbacks_not_drained`); it still pauses, drains inbound callback reservations
  and refusal writes, and fences, so it never races an inbound message. A reservation
  spans the whole turn its message started and remembers the task that took it
  (`session_allocation._CallbackToken.owner`), so the forced drain leaves out the
  reservations held by a task that owns a running session turn: `close_all()` cuts
  that turn and releases the reservation, and the claims still admitting a message
  are the ones it waits for. The
  refusals that need no side effect (shutting down, a pause another step holds)
  answer `409` with their `code` BEFORE the 200 (`restart_admission.preflight_restart`,
  `DashboardState._restart_preflight`); the rest reach the user as the progress
  step. A pause another update step holds is not taken. A restart that stops before `update_ownership.restart_committed()`
  (a cancel, a refusal) releases the pause through `DashboardState._restart_release`.
  A state with no wired admission (no orchestrator) restarts as before.
  Past the fence it waits for an installed app updating itself
  (`apps.auto_update.settle_for_restart`, up to `UPDATE_INSTALLER_STOP_SECS`) and
  holds that loop off new updates until the exec, since the exec skips `_shutdown`'s
  app-update drain and an app caught mid-swap would be left half replaced. An update
  still applying at that deadline refuses the restart (`RESTART_REFUSED_DETAIL` on the
  progress stream) and the hold goes back; the Slack `/restart` command waits and
  refuses the same way. The census leaves an applying app update
  out, since this wait covers it. See app-kit-platform § 58.
- **Update arms, the start applies.** `POST /api/update` (`updates_apply.api_update_apply`)
  installs nothing and restarts nothing, whatever is running. Body `{"when":
  "next-start"}`, or no `when`, arms the update through `kiro_crew.update_next_start`
  (a small file in the data home) and answers `202 {armed: true, version}`;
  `{"when": "cancel"}` disarms it; any other `when` or a non-object body is `400
  invalid_body`; a legacy `force` is read as nothing. It never records an arm without a
  version: with no succeeded check yet it awaits the shared check (30 s bound), then answers `409
  arm_check_failed` (the check failed) or `409 update_check_pending` (it has not finished, or named
  no version); `409 no_update` when the check succeeded and found none; a cancel answers `503 update_record_busy`
  when the record stays unreadable past the Windows sharing-violation retry, and changes nothing. An arm (and the
  step-up approval's arm) whose read stays unreadable still arms, with the attempt count reset to 0 and one warning
  logged. `update_next_start.arm` itself
  raises on a blank version, and a boot that finds a record with none drops it. A gateway the desktop hosts
  (`KIROCREW_DESKTOP_GATEWAY`) records the optional `version` string (64 chars at most, else `400 invalid_body`) in the
  body, which `gateway-arm.js` sends, without a check; any other gateway ignores it. The desktop's quit-time apply
  runs with the gateway gone, so the first start that runs the armed version clears the record, hosted or not.
  The status frame carries `update_armed_at` beside `update_armed_version`; its one reader is the desktop's arm sync
  (`managed-lane.js`), which adopts a gateway arm made after a given-up apply of the same version and disarms one made before it. The status frame and `GET
  /api/update/check` carry `update_armed_version` and `pending_apply_error`. The apply runs at
  service boot, in `run()` before the listeners bind and before any session is
  restored (`update_boot_apply.apply_armed_update_at_boot`): when the running version
  is not the armed one it runs the provider's own apply as a bounded child
  (`python -m kiro_crew update`, 15 minutes, output logged) unless the install
  already moved (a staged managed venv), records the running apply (`update_applying.json`: pid and start, read by a `kirocrew restart` waiter, which waits out the 15 minute bound plus its readiness window instead of reporting a hang, and gives the start that follows an apply that has ended a readiness window of its own), refuses the git reset when an untracked file sits on a path the update adds (`pending_apply_error` names the paths), clears the arm BEFORE the re-exec so a restart
  onto the same version cannot loop, and re-execs onto what a restart runs
  (`gateway_restart.resolve_restart_launcher()`, else `respawn_executable()`). An install
  whose restart runs a launcher (a managed install) takes that re-exec after every apply
  that worked, since only the launcher knows which version is current and this process may
  be unable to read it; one that starts through its own interpreter takes it when the
  install moved or its version cannot be read. The
  install moved when the version a start would run (`update_next_start.installed_version`:
  the managed venv's stable link tree, else `release_channel.distribution_version()`,
  the metadata version of the distribution `distribution_name()` names: `kirocrew-lts`
  on an LTS build that installed it, else `kirocrew`) differs from the running one. The
  re-exec leaves the armed version and the running one in the record (`applied_version`,
  `applied_by`, no arm), and the start that follows ends it: on another version than
  `applied_by` silently, on the same one with a `pending_apply_error` that says the update
  did not come in (an installer can exit 0 and install nothing). It applies nothing a
  second time. Before the apply runs, `late_imports.load()` imports what is left to do
  after it, because the install may remove the folder this process runs from. A
  failure clears the arm, keeps the old version and sets `pending_apply_error` (a
  crash loop gives up after three starts). A git checkout behind its upstream arms with
  that commit distance (`armed_behind`, from the check's `commits_behind`), so its
  apply runs even when the armed version is the running one (a pull need not bump
  `__version__`) and it re-execs after a successful apply whether or not the version
  moved. `pending_apply_error` records the version that ran when it failed
  (`error_version`) and is cleared at the first start on a different version, so a
  person who ran `kirocrew update` themselves is not shown the stale failure for ever. Nothing runs at shutdown (the desktop app
  signals the gateway on quit with a timeout), and a gateway the desktop app hosts
  (`KIROCREW_DESKTOP_GATEWAY`) skips the boot apply, because the desktop owns it.
- **A headless Windows desktop install updates from its gateway** (decision entry
  of 2026-11-26, `platform/desktop_installer_update.py`). The Windows desktop bundle
  (`nsis` stamp) on Windows WITHOUT `KIROCREW_DESKTOP_GATEWAY` and with no
  `EXTERNALLY-MANAGED` marker no longer defers. The marker is the one the app's updater
  stands down for (`readExternallyManaged`), in either shape, and presence is the
  signal: an entry of any type at `resources/EXTERNALLY-MANAGED`, or one at the root of
  `resources/app.asar`'s file tree (`desktop_installer_update.externally_managed`); an
  install directory not found or an archive that cannot be read counts as managed. A
  managed install keeps the deferring capability, the boot hand-off and `kirocrew stop`
  skip it, and `prepare` refuses it (`externally_managed`). Otherwise
  `derive_capability` reports `managed_by: electron`, no `unavailable_reason`,
  `can_apply: true` (false when `KIROCREW_CDN_BASE` overrides the source, which
  `POST /api/update` then refuses with `409 host_approval_required`), and the check
  (`updates_check._check_desktop_feed`) reads the app's own feed,
  `<feed base>/feed/<channel>/latest.yml`, with the channel the app's
  `resolveChannel` picks (`desktop_channel`): nightly stays nightly, else the policy's
  required channel (`lts` in an LTS build), else the person's choice in the app's
  Settings. The app is that choice's one writer (electron-store `updateChannel`); the
  gateway only reads it from the app's `config.json` under the same account's
  `%APPDATA%\kirocrew-desktop` (`app_channel_preference`), and a missing or unreadable
  file or a value other than `insider` or `stable` is stable. The data home's `channel`
  file is not read for this shape, and `POST /api/update/channel` keeps refusing it
  (`409 channel_not_applicable_managed`, pointing at the app's Settings). The feed must
  name exactly `<artifact base>/desktop/<channel>/<version>/<installer>` with one
  well-formed sha512 and size. Versions order with `desktop_version_key`: a nightly
  keeps its whole stamp (two nightlies of one day order), an edition's build number
  (`1.2.3-4` or `1.2.3.4`) is a fourth release part, nightly < insider < release on
  one core; the boot's "already reached" test uses the same order. `auto_update_effect` is `notify`, so
  the scheduler stages nothing: a person's Update arms it, and so does the overnight
  update (`update_overnight._desktop_installs`, decision entry of 2026-12-13). Below a policy `min_version` the gateway's floor branch lights the
  badge and logs a pointer to Update and `kirocrew update`, never the pip or wheel hint
  for the bundled interpreter. The boot apply, for an arm this version has not reached, stages
  and verifies the installer in `<data home>/desktop-update/` (feed sha512 and size,
  `Get-AuthenticodeSignature` `Valid` (Windows PowerShell must run in FullLanguage, as
  the helper below must: in Constrained Language Mode the probe refuses and names the
  mode, and that host updates from the app or by hand), an RFC 3161 timestamp, a signer in the app's
  pinned `publisherName`, read from the `app-update.yml` that electron-builder writes
  into the installed app's resources folder, the feed's version strictly newer than the
  running build (the installer's own version is not read), the app's executable present
  in the install directory, the armed version still the feed's, the install scope from the
  uninstall entry's hive with an administrator for a per-machine one), copies every
  memory store (`wheel_apply.snapshot_memory_before_update`; a copy that did not land
  installs nothing, on every hand-off path, CLI included), records the
  apply in `update_applying.json` from before the download (so a `kirocrew restart`
  waiter waits out the download) and then the hand-off (`helper_pid`: the waiter
  prints that the installer took over and exits 0, matching the record by pid or by
  a write after it began), starts a detached PowerShell helper from an
  `-EncodedCommand`, checks after `HELPER_CONFIRM_SECS` (2 s) that the helper's pid is
  still running (a helper gone by then ends the arm with that error, clears the helper's
  record, and this start goes on with the version it has), and exits before any listener
  binds. The helper first writes a `started` record (its pid and the version, and the
  installer's pid once it runs it) to `desktop_update_result.json`, which its result
  overwrites, then waits for that process and then for every process running from the install
  directory (300 s bound), copies the installer into a fresh directory whose ACL admits only SYSTEM,
  Administrators and this account, verifies the copy again (digest, signature,
  signer, the app's executable still in the install directory),
  runs it `/S /allusers` or `/S /currentuser` with `/D=<install dir>` last (silent, so
  its failure prompts answer themselves; `--updated` would make the run visible;
  accepted limit: the installer's own `SOFTWARE\<app id>\InstallLocation` record is not
  checked, and an install that lacks it can be nested below the directory or, for all
  users, sent to the default path, because `customInit` in `installer.nsh` decides from
  that record rather than from `/D=`). The installer unpacks from its own archive, never
  from what the app prepared, and swaps the versions at the end
  (`website/electron/build/installer-switch.nsh`), so a run that fails leaves the old one
  in place; its exit code 5 is reported as too little disk space. The helper then checks
  the installed version in the uninstall entry, writes
  `desktop_update_result.json`, and starts the gateway again with the same argv
  (a restarting helper is spawned with `platform_compat.kept_for_reexec()` added to
  its environment, as a re-exec would hand it on, so the successor adopts the `.env`
  ownership record),
  unless the installer outlived its 900 s bound, when the gateway is left stopped.
  An insider feed may name stable's installer, which the publish lane mirrors there. The next start clears
  the arm once the armed version runs, or turns the helper's failure into
  `pending_apply_error`; a `started` record whose helper pid is gone, and whose installer
  pid (if any) is gone too, is that failure (`ended_helper_error`: the helper ended without
  a result), and `kirocrew status` with no
  gateway answering prints it for the armed version above `kirocrew gateway`.
  **A start made while the helper or its installer still runs** does not serve from the
  install (`platform/desktop_start_after_install.py`): the installer ends every program in
  it, and after `kirocrew stop` or `kirocrew update` no helper would start the gateway
  again. So `gateway_entry.start` looks for the helper's record before it loads anything;
  `hand_off` writes that record itself right after the spawn. When a process it names
  still runs and is no younger than the record (a process whose age this account cannot
  read is not the helper), the start leaves a detached PowerShell script that waits for
  those processes and then runs this start's own command line. A helper that leaves its
  installer running names it (`installer`) in the final record too, and the script starts
  no gateway while that one runs. The start writes the script's pid as `helper_pid` in `update_applying.json`, says on stdout that
  the gateway starts by itself after the update, and exits 0. A later start during the
  same install finds that script, or a helper that restarts the gateway, and leaves no
  second one. When the script cannot be started, the start goes on as if no install ran.
  A start with `--json-ready` or `--test-mode` prints on stderr to start again in a minute
  and exits 1: the script writes the gateway's output to a file, and the ready line holds
  a sign-in token.
  Another Kiro Crew on the same data home (`headless_desktop_install` is false) does not
  wait.
  `kirocrew update` there repeats the helper's last failure
  unless it names a version this install runs or has passed, no arm for it is left,
  and it is not the 900 s timeout (a start the desktop app hosts on that version
  clears the arm, not the record), verifies now and arms (gateway
  running) or hands off at once (none running), and exits 1 on any refusal; a
  person's `kirocrew stop` installs an armed update and leaves the gateway stopped.
  None of these three (boot hand-off, `kirocrew update`, `kirocrew stop`) runs while
  the desktop app runs from the install (`desktop_app_running`: a `Win32_Process`
  count of the app's executables in the install directory; a probe that cannot tell
  counts as running). The app hosts the gateway then and its own updater owns the
  install, so the arm stays as it is, and `kirocrew update` prints the app's updater
  message and exits 0. The host is asked rather than `KIROCREW_DESKTOP_GATEWAY`,
  which a terminal's `kirocrew` never carries. Each Windows PowerShell child here (the
  signature read, the running-app probe, the helper) gets its environment without
  `PSModulePath` (`windows_powershell_env`): a gateway started from PowerShell 7 carries 7's
  module path, which makes 5.1 load 7's modules and exit non-zero, so a valid installer
  read as unreadable. A restarting helper carries the gateway's own value as
  `KC_GATEWAY_PSMODULEPATH`, and `Restart-Gateway` puts it back (or leaves the
  variable unset when the gateway had none) before it starts the successor.
  `POST /api/restart` is the user restart that brings an armed update in: the
  boot after its re-exec applies it. It answers `409 work_in_flight` with the counts
  and the named holders for `{"force": false}` and restarts for the default and for `{"force": true}`. The UI asks in ONE place, the client wrapper in
  `website/src/api/client/updates.ts`: `restartGateway` posts `force: false`, shows
  the counts and the named holders (`utils/workInFlight`) in one confirm dialog (`askAppConfirm`) on `409
  work_in_flight`, and sends `force: true` only after "Restart anyway"; a "no"
  rejects with a `WorkConfirmDeclined`, which every caller treats as a quiet
  cancel (no error shown). The dialog never shows a slot key: `utils/workHolderTitles`
  reads the chat list (and the Bot roster for a Bot's chat) and puts the chat's title or
  the Bot's name in its place, and a chat neither list answers for within 3 s keeps its
  kind alone ("chat turn"). The desktop app's own restart, which stops and
  respawns the gateway instead of calling `POST /api/restart`, asks the same
  dialog first through `confirmRestartIfWorkRunning` (`GET /api/restart`; a read
  that fails asks nothing, as the POST restarts on an unreadable census, but a 409,
  `restart_policy_unusable`, is shown and the app stops nothing). `applyUpdate` posts `{when: "next-start"}` and never
  confirms. Slack `/kirocrew restart`, `!restart` and the CLI `kirocrew restart`
  are explicit commands the person types: they stay, and they apply an armed update
  the same way (the boot after their restart).
- **Outcomes** (`wheel_apply.classify`, shared with the CLI): `busy`, `deferred`
  (memory is still being prepared) and `cancelled` retry on the short cadence,
  with nothing pushed onto another apply's progress feed. `incompatible` comes
  only from the SIGNED release metadata (today `python_requires` against the
  build interpreter), decided again before any download on every cycle; the
  notice goes out once per process per release and names the installer re-run
  (`wheel_apply.incompatible_remedy`), the only way such a host moves onto a
  newer Python. `kirocrew update` prints the same command and the approve route
  appends it to its `failed` step. `failed`, `timed_out` and
  `snapshot_failed` push a `failed` step whose text is redacted in full, then
  capped to the step and the tail of its detail; a pip "no wheel" failure is an
  ordinary `failed`.
- **Bounded.** `wheel_apply.APPLY_DEADLINE_SECS` (30 min) caps the apply from
  the moment it holds the update lock, through its cancel; the wheel download
  has its own total bound (`_WHEEL_FETCH_TOTAL_SECS`) besides the per-read
  timeout, both checked after every `read1`.
- **A stop owns the apply.** Every exit path calls
  `platform_compat.cancel_wheel_applies_in_flight(reason)`, which looks
  `wheel_apply` up in `sys.modules` (never importing it) and calls its
  `cancel_wheel_applies`; with the module not loaded no apply can be running and
  the call does nothing. It runs in `_on_signal` (both signals), at the start of
  `_shutdown`, in both exec seams (`reexec_launcher`, `reexec_python_module`)
  and in `platform_compat.hard_exit`, which the second-signal force exit and
  the owner's `/kirocrew restart` use. A
  deferred or refused restart therefore never cancels an apply: only an exec
  that is about to happen does. Setting the cancel kills the build child's whole
  process group and shuts a download's socket synchronously, so the child is dead
  before any exit path runs. `_shutdown` then waits up to
  `wheel_apply.STOP_GRACE_SECS` for the applies and the coordinator, concurrently
  with the rest of its teardown and without importing the apply module (it is
  read from `sys.modules`). Each build child also holds the update lock's
  descriptor, so a child orphaned by a hard kill keeps the lock and the
  successor's apply answers `busy` instead of clearing a tree still being
  written. Windows locks are not inherited, and the managed venv is POSIX-only.
- **Memory is copied before promotion.** Readiness is checked before anything is
  downloaded (`wheel_apply.check_memory_ready`); the copy is the engine's last
  step before the flip (`wheel_apply.memory_snapshot_hook`). See
  [memory-skills-hooks](memory-skills-hooks.md).
- **Differences from a direct installer run.** This route keeps the current
  interpreter, the same as the CLI and approve routes. Moving onto the managed
  Python, a release whose `requires-python` this interpreter fails (once
  `cli.sh` provisions a series that meets it; see
  [release](../../build/release.md#raising-the-python-floor)), and retiring
  a venv nested inside the data home all need a direct `cli.sh` run, and that run
  still rebuilds the fixed `crew-venv` in place (under the same update lock).

### Restart after update

Automatic-update restarts select and validate the composed gateway launcher before
saving state or draining callbacks/sessions. Without a launcher they retain the
core-managed interpreter resolver loaded before apply. Launcher selection and the
companion integration contract are defined in
[platform-context](platform-context.md#gateway-restart-launcher); the callback
fence and final yield-free drain-to-exec handoff apply to both launch paths.
The session close inside that handoff waits at most `RESTART_SESSION_CLOSE_SECS`
for `close_all()` (`close_sessions_for_restart`) and then goes on to the exec, so
a task that outlives its cancel cannot hold the restart; see
[learn-cron-dashboard](learn-cron-dashboard.md#gateway-restart).

Both launch paths, and the dashboard's own `/api/restart`, reach `os.execv` through
`platform_compat.reexec_launcher` / `reexec_python_module`, and those seams cancel
the loop-stall alarm (`arm_process_alarm(0)`) immediately before the exec, with no
await in between: `execve` preserves `ITIMER_REAL` while it resets a caught
`SIGALRM` to its default disposition, so the deadline the last heartbeat armed
would otherwise reach the successor gateway as a lethal signal it never armed,
during its own boot, with no dump and no log line. The successor clears its own
side too: the `gateway` entrypoint calls `loop_watchdog.disarm_inherited_alarm()`
as soon as faulthandler is enabled, cancelling any deadline that still arrived,
but only while `SIGALRM` is at its default disposition (the same ownership rule
`exit_mechanism()` applies: a Python handler on `SIGALRM` means another owner's
`ITIMER_REAL`, which is left alone).

Before either exec, after the sessions close and the MCP broker stops, both
restarts call `pre_exec_stops.run_pre_exec_stops()`. The exec skips every
cleanup hook but keeps the pid, so an owner that supervises a child process
registers its stop there instead of being named by the restart; see
[instances](instances.md) for its owners, the instance tunnels and the sleep
inhibitor. An owner whose state lives only in memory registers too, when that
state must reach disk: the skill-usage ledger, and the app token refusal
summaries ([dashboard-token-auth](dashboard-token-auth.md)). After the stops the
dashboard restart drains the SEL queue (`flush_audit_queue_before_hard_exit`),
so a row a stop writes is on disk before the exec. The exit path calls `run_pre_exec_stops()` too, before its `os._exit` (Shutdown Sequence
step 4), because a graceful shutdown that runs out of time skips those hooks the
same way. An owner's cleanup hook unregisters its stop only once the hook's own
stop has returned, so a hook the graceful bound cancels mid-stop leaves it for
the exit path. Owners that supervise no child register too when the exec would
lose what they write or undo: the skill-usage ledger's flush, the loop-stall
watchdog's stop and the diagnostic recorder's closing `gateway_stop` row
(`Recorder.stop_before_exec`, at most `STOP_BEFORE_EXEC_SECS`, 2 s; none for a
recorder whose activation had not finished). The recorder's cleanup hook awaits
that row's finish shielded, and a repeat stop hands back the finish while it is
pending. So the registration stays after the hook ran, and when the graceful
bound cancels the hook mid-wait, the exit path's stop waits on the same finish
and the row is written once. Every
run writes one INFO line naming the stops it runs, sorted, before it starts them
(`pre-exec stops before <restart|exit>: running <n>: <names>`, with `running 0`
when nothing is registered), so an owner that never registered shows by its
absence, and one DEBUG line per stop that finished, with its seconds. A stop
that times out or raises keeps its WARNING instead. Both lines show only at an
`agent.log_level` that low (INFO for the inventory, DEBUG for the per-stop
line); the default WARNING drops them.

After the stops, the in-place restart awaits `pre_exec_stops.drain_queued_writes()`,
the drain the exit path runs before its `os._exit` and the owner's `/kirocrew
restart` before its `hard_exit`: the session's log, queued trace spans, the
member event log and the Slack post record (`slack.sent_log.drain_for_shutdown`,
2 s), each bounded and off the loop, which the exec would otherwise
drop with the `atexit` handlers it skips. Then it drains the queued audit events with
`sel.flush_audit_queue_before_hard_exit()`, as those two do. Right before the exec it awaits
`cli.flush_log_queue_before_exec()`, which waits (2 s, off the loop) until every
`gateway.log` record, then the `print()` text (`console_streams`), queued so far
is written, and keeps the log listener running:
the stop the exit path's `gateway.log` drain makes would cost a failed exec its
CRITICAL line. The boot-time update apply awaits the same flush before its exec.
Both find `kiro_crew.cli` in `sys.modules` rather than import it, since an update
may have removed the install tree the image imports from; only the CLI starts that
listener, so a process without it has nothing queued.

### Stopping an in-flight update installer

An apply that replaces the install in place cannot be killed outright. `cli.sh`
moves the managed venv aside before it rebuilds it and restores it from its
interrupt handling. Inside a step, `_run_step`'s own trap stops the step. An
interrupted wheel-install step then restores from its failure branch
(`_venv_restore_after_failure`), as does a venv-create step that fails by itself.
An interrupted venv-create step says that the install was interrupted and to run
the same command again, names no cause, and exits 1 into the EXIT rollback below;
the pip-upgrade step has no failure branch and exits into it too. That failure-branch restore runs with INT, TERM and HUP
ignored and disarms the EXIT rollback only once it has returned, so a second
INT, TERM or HUP cannot cut it short between its delete and its rename. For the
rest of the rebuild, from just
before the move-aside until the wheel lands, `cli.sh` arms an EXIT-trap
rollback (`_venv_rollback_on_exit`, gated on the rename having happened), and
INT, TERM and HUP simply exit into it. A SIGKILL skips all of that and leaves no
venv and no console script. So both arms that stop an apply mid-run stop it gracefully: the
cancellation arm (shutdown) and the timeout arm of the policy route
(`CommandProvider.apply`). The gateway's managed-venv route
(`_auto_apply_wheel_update`) runs no installer: it builds beside the live tree
(see "Automatic apply on a managed-venv install"). The policy route calls
`update_provider._stop_installer`, which calls
`platform_compat.terminate_and_reap`. `kirocrew update`'s installer
(`cli_server._update_wheel`) runs in a session of its own for the same reason,
and its timeout and Ctrl-C go through the blocking sibling,
`terminate_and_reap_sync`. It sends SIGTERM to the installer's process
group, drains and discards its pipes, and waits for the GROUP to empty: pipe EOF
alone is not the end of a trap, because a member that holds neither pipe (`cmd
>log 2>&1`) can still be rolling back. Only then does whatever is left get
SIGKILL. The grace differs by arm:

- **Cancellation arm:** `UPDATE_INSTALLER_TERM_GRACE_SECS`, a share of
  `GRACEFUL_SHUTDOWN_SECS` (both in `gateway_shutdown_budget.py`).
- **Timeout arm:** `update_provider.INSTALLER_TIMEOUT_TERM_GRACE_SECS`, which is
  longer because no shutdown cap applies there.

`cli.sh` runs its pip step in a session of its own (`setsid`), outside the group
the gateway signals. Its TERM trap is what stops that step, so a `cli.sh` that
ignores SIGTERM past the grace can leave pip running after the arm returns.

**Shutdown starts the stop first.** `_shutdown` cancels any in-flight wheel apply
and then the update coordinator (`_update_check_task`). The early steps run alongside the stop because they do not touch the
install. Before the handler and service teardown, `_shutdown` waits for the
stop until `UPDATE_INSTALLER_STOP_SECS` after the cancel, and a task still
pending past that is named in the warning (`update-coordinator`). Without that wait, the 10 s cap's force-exit can
orphan the installer mid-write.

**Once a stop is signalled (`shutdown_event` is set):**

- No new apply is admitted. `SessionManager.pause_turn_admission_for_update` refuses, checked under its
  lock so a stop that lands while it waits is still seen. The gate cannot be
  `_closing`, because `close_all()` sets it only at the end of the shutdown.
- `POST /api/update` answers 503 `shutting_down`.
- `SessionManager.resume_turn_admission_after_update` keeps turn admission
  paused (checked under the same lock), so inbound turns keep being spooled
  instead of being admitted and then cancelled.
- A user-clicked restart that was claimed does not exec once the stop is signalled.
  An armed update takes effect at the next start instead of overriding the stop.

The widest window for these races is boot. The first coordinator cycle starts
before the MCP probe finishes, and the main flow reaches `shutdown_event.wait()`
only after it. The probe can take its whole bound, and it first waits for the MCP servers
of apps that are still starting (app-kit-platform.md §7.5), so `run()` waits for the stop
beside it and shuts down at once when the stop comes first. A probe that was still waiting
for those servers then starts none. With the runtime fabric on, a gateway that serves the page
waits for the probe here only in the starts that "The MCP probe lets a person go first" names.

`systemctl stop|restart` on the generated unit recovers without this: the
unit's control-group SIGTERM reaches `cli.sh` directly. The arms above cover
`kirocrew stop`, Ctrl-C, `POST /api/shutdown` and the installer's own 600 s
timeout.

Not covered here:

- The git route reinstalls through `release_apply.apply_release_supervised` in an
  executor thread. A shutdown's cancel reaches it, so an install still queued,
  or cancelled before its last check ahead of pip, never starts pip (the
  dependency-only branch probes once more after that check), and the engine
  install that follows a landed pip is killed. A pip already running is left to finish
  and can outlive the shutdown: killing it mid-install would leave the venv half
  rewritten, and stopping it safely needs a staged (build-then-swap) install,
  which is not done yet.
- A policy apply started by `POST /api/update` runs in the request handler. The
  shutdown does not stop it first.

### Shutdown Sequence

1. First Ctrl+C sets `shutdown_event` → graceful shutdown begins (10s deadline). SIGTERM does the same, and so does SIGHUP (a closed terminal, a killed tmux session) while its disposition is the default; the ignore a gateway started under `nohup` inherits is kept, so such a gateway stays up. Neither is a Ctrl+C the user chose: no user-stop mark. On Windows the loop takes no signal handlers, so SIGINT and SIGTERM are installed with `signal.signal`; there SIGTERM comes only from the gateway itself (the account-change stop). The handlers are in place early in the start, right after an armed update was applied (which takes SIGTERM for itself) and before the first agent, server or app backend process is started.
   **A stop during the start ends it at once** (`start_stop.py`). `run` waits for the event at a few places only and otherwise finishes its step first, which in a large home took seconds, and a SIGTERM before the handlers killed the process and left the app backends running. So `run_gateway` runs it through `run_until_stopped`: once the event is set, `run` is cancelled where it stands, again every 5 s should a step absorb that, and the exit path below runs on whatever there is. `start_dashboard` hands its runner, its state and the bound port over through `on_serving` as soon as the listener accepts, before the first app starts, so a cut start's server is stopped, with its cleanup hooks, and its chats are saved like any other's. Those hooks unlink its unix sockets, also one that was still coming up: each path is noted before the bind (`listener._start_unix_site`). The API-only server (`start_api_server`) does the same before it writes its credential. The exit withdraws the credential and the run marker of that port, which with `--port auto` only the listener knows, and a start cut during the credential write ends behind the write. A start that had bound nothing yet leaves the port's run marker and credential alone: they are another gateway's. The restore of the saved chats reads its own cancel as "not finished", so no chat it had not built counts as closed ([session](session.md)). Sub-agent orphan notices are not released by a cut start; the next one sends them. `run` can be cut from the handlers' install until it waits for the stop itself (`_start_can_be_cut`), and the exit path never is. A staged start also hears of a stop that came a moment before that. It finds nothing to cut, so `run` looks for one right there and ends itself.
2. A repeat SIGTERM or SIGHUP during that shutdown is ignored, and the first such repeat is logged (`Repeat SIGTERM ignored` or `Repeat SIGHUP ignored`): a service manager can send two SIGTERMs in one stop, a shell hands a hangup on to its jobs and the kernel sends another once that shell has exited, and the shutdown and the manager's stop timeout already bound it. Only SIGINT force-exits.
3. Second Ctrl+C force-exits: `_on_signal` cancels any apply in flight, claims the exit (`_force_exit_claimed`) and returns, handing the rest to one non-daemon `kc-force-exit` thread. That thread drains the SEL audit queue (`flush_audit_queue`), runs the stops the hard exit would skip (`pre_exec_stops.run_force_exit_stops(loop)`: every blocking force-exit stop, among them the app backend sweep `hooks_integration.stop_spawned_backends_blocking` and the skill-usage ledger's write (`skill_usage.flush_all_for_force_exit`, on a thread of its own, bounded by `SHUTDOWN_FLUSH_SECS`), while the pre-exec stops run on the loop, which still turns while the graceful exit waits, waited for up to their own bound plus 1 s from the hand-off and skipped when none is registered), reaps orphaned sessions (after the stops, because its wait for the session lock has no bound of its own), drains the session's log, queued trace spans, the member event log and the Slack post record (`pre_exec_stops.drain_queued_writes_blocking()`, the graceful exit's drains for a thread that cannot await), drains SEL again for whatever was audited meanwhile, drains the `gateway.log` tail, then calls `platform_compat.hard_exit(0)`. Off the loop because the drains block, on a dedicated thread because a second Ctrl-C is the escape from a shutdown stuck on wedged pool work, and not a daemon so interpreter shutdown joins it rather than killing it mid-drain. A repeat signal while it drains starts nothing. A daemon timer hard-exits at `_FORCE_EXIT_DEADLINE_SECS` (45 s, past the sum of the stops' and drains' own bounds) in case a step overruns. Once the exit is claimed, `_shutdown_and_exit` parks on a never-resolving future before each of its own SEL drain, gateway.log drain and `os._exit`, so the graceful exit the first signal started neither stops the log listener under the force thread's SEL drain, nor exits over its tail, nor unwinds `run()` into interpreter shutdown
4. `_shutdown()` cancels every managed-venv apply in flight (see "Automatic apply on a managed-venv install") and **stops the update coordinator** (see "Stopping an in-flight update installer"), then **disarms the loop-stall watchdog** (`dashboard_state._loop_watchdog.stop()` + cancels `_loop_heartbeat`), then saves active chat slots, cancels handler tasks without awaiting them, and closes AutoNudge admission. AutoNudge cancels every timer, dormant or mid-callback, so a channel turn in flight is cut, and its cancellation unwind is awaited by the drain before teardown moves on. It non-cancellably drains every mutation, completion-accounting transaction and post-delivery bookkeeping section that entered before closure, including a dashboard callback outside the timer-task tree, before `_stop_services_and_sessions()` first gathers the cancelled handlers and then begins cron/heartbeat and session/channel teardown. The closed AutoNudge service remains published throughout that teardown, including the dashboard runner cleanup, so a slot close landing in the window reaches closed admission and fails loudly instead of skipping retirement. `_stop_services_and_sessions()` withdraws the singleton and disposes its crew-log subscriptions only after the dashboard, sessions, channels, subagent store, and memory startup have closed. Then it awaits one best-effort prune of this data home's unused skill views off the loop (`prune_skill_view_aliases_at_stop`, see [acp-client](acp-client.md) for what it can leave behind), skipped in test mode, so a home stopped and then deleted does not leave the views its runtimes ran on in the shared agents directory. Last, it awaits the MCP broker stop (`_stop_mcp_broker_for_exit`), which it started as its own task before the session closes and which runs beside them and the steps after them, because the stop's own bound is longer than `GRACEFUL_SHUTDOWN_SECS`; the wait is shielded, so a graceful-bound cut ends the teardown but not the broker stop. The normal path and the interrupted path's owned `gateway-shutdown-teardown` task use that same boundary, and `get_instance()` is `None` once a completed gateway shutdown returns. A handler that keeps running after admission closes receives the expected 503 shutdown refusal at its next mutation write. An approval hold or release that handler signals after closure is dropped at DEBUG instead, because those hooks are fire-and-forget. Session storage therefore cannot close ahead of an accepted accounting fsync; a late callback that never entered before closure is refused. A Slack nudge turn whose provider already returned holds one such section from that return through its completion report, usage row, session release, thread post and replay save (`_fire_slack_nudge`, opened through the service's public `AutoNudgeService.drain_section()`, so the channel layer imports no AutoNudge owner), so a stop landing there drains the reply instead of cutting it; the provider wait itself stays cancellable. `_shutdown()` runs the drain as its own task and cancels it after one `PERSISTENCE_DRAIN_GRACE_SECS` window, or sooner when less than one window would remain of `GRACEFUL_SHUTDOWN_SECS` once the drain's post-cancellation window closes. A cut it makes is not an interruption: `_stop_services_and_sessions()` then runs inline under the graceful bound, so a wedged write holds shutdown for at most twice that window instead of starving the teardown. That cut is not durability either: after the teardown, even one the graceful bound cancels, `_shutdown()` calls the service's public `AutoNudgeService.settle_admitted_writes()`, which waits on every admitted mutation and executor write still in flight, re-snapshotting each pass, until `_shutdown()`'s graceful deadline, so the hard exit after `_shutdown()` returns cannot abandon a write the drain stopped waiting on while the graceful budget still has time. At that deadline, or when the graceful bound cancels the teardown or the wait first, it logs the pending count at WARNING and lets shutdown end; the write keeps running on its thread and the store write is atomic. A cancellation that reaches `_shutdown()` during the drain is remembered: the remaining teardown runs as a separate owned task, and `_shutdown()` waits only for what remains of `GRACEFUL_SHUTDOWN_SECS`, measured from its own start. At that deadline -- already passed when the cancellation was the graceful bound itself -- it cancels the owned task without awaiting it, so a teardown step that swallows cancellation cannot extend the waiter; `_shutdown()` then raises a fresh `asyncio.CancelledError()`. The drain's `PERSISTENCE_DRAIN_GRACE_SECS` window is therefore the only wait `_shutdown()` grants past the graceful budget, and it comes out of `SIGNAL_MARGIN_SECS`. Because the owned task is not awaited after the cut, a cancellation-absorbing step in the default gateway can keep the remaining teardown running in the background, racing the exit path's orphan sweep; with `--no-crons`, the ordinary cooperative path instead skips the later steps after the cut. The watchdog MUST be disarmed before `close_all()`/`cancel_all()` because that teardown deliberately kills every kiro-cli child — the same `os.waitpid` reaping burst the watchdog guards against — and a slow teardown would otherwise let the armed stall alarm (`setitimer(ITIMER_REAL)` with faulthandler's `SIGALRM` handler) end the process mid-shutdown (a clean quit would look like a crash). The watchdog's own `on_cleanup` hook fires too late (inside `AppRunner.cleanup()`, gathered concurrently with the reaping).
5. The gateway clears its port-keyed run marker in both dashboard and API-only
   modes, then `cleanup_orphaned_sessions()` kills any kiro-cli PIDs tracked in
   the PID file, and `run_pre_exec_stops()` runs every stop still registered
   with the pre-exec seam, before `os._exit(0)`. The web server runs the
   dashboard's cleanup hooks only after its in-flight requests drain, so a
   graceful shutdown that ran out of time (an open `/api/logs` stream holds the
   drain) never reached them or cut one mid-stop; the seam is what still stops
   the browser harness daemon and the instance tunnels then. A hook that
   finished its stop has unregistered it, so after an orderly shutdown the seam
   finds only stops that are safe to repeat.

**A gateway whose files are gone can still end and restart.** An update can remove the
folder a gateway runs from while it runs, and such a process can import nothing new. A
stop, the in-place restart and the overnight update import most of what they run where
they use it, so `late_imports.load_after_start` imports all of it once, one module at a
time on the event loop: once the saved chats are back, and at most `CHATS_WAIT_S` after the
ready line. The page that opens at once goes first. A large home takes seconds to bring its
chats back, and the rest of the start, which waits for them, ends the gateway when an import
in it fails, so the loading does not wait for the last chat and takes that part's modules
first: the restore of the other chats and what `run` starts behind it. It also takes what is asked for
later still: behind the wait for the MCP probe, in the jobs of the quiet queue, in the first
look of the config watch and in each start of an agent process. `test_late_imports.py` reads
the functions on those paths, every owner of a pre-exec stop and every method `run` names
below its ready line included, and fails for a module that none of this loads.

**The deadline line names the step.** Each step of `_shutdown()` and
`_stop_services_and_sessions()` records its name in `_shutdown_step` before it
starts, and a wait inside a step reads as that step. The MCP broker stop runs
beside the closes, so it is named at the last wait for it. The timeout line names
the step the deadline came in, read as the deadline fires, so a step that absorbs
the cut (cron's stop, the cut teardown after the AutoNudge drain) does not rename
it, and a stop that returns after its deadline still writes the line. When the
10s deadline cuts the stop, the one warning reads `Graceful shutdown timed out
after 10.0s in step 'stopping the MCP broker' — force exiting` and carries the
cut's traceback, down to the await the cut landed in. When `_shutdown()` raises,
it reads `Graceful shutdown failed after <s>s in step '<step>' — force exiting`
and carries that error's traceback. A `TimeoutError` a step raises on its own,
before the deadline, is such an error: only the bound's `expired()` makes the line
a timeout. An error raised around the cut (one a cut `finally` replaced, or one
raised after an absorbed cut) rides on the timeout line's traceback.
Either way the exit path then runs as in step 5.

**Self-initiated exits carry a non-zero status.** `_shutdown_and_exit` composes
`shutdown_exit_code(watchdog) or persistence_lost_exit_code(...) or
listener_guard_exit_code(...) or bind_refused_exit_code(...)` (the first term, the stale-asset watchdog's, is 0 in every state), so an operator
stop still exits 0 while a shutdown the gateway asked for itself does not —
a restart-on-failure supervisor never relaunches an exit 0:

| Status | Source | Meaning |
| --- | --- | --- |
| 0 | operator (SIGTERM, `systemctl stop`, Ctrl+C) | stay down as asked |
| 72 (`EX_OSFILE`) | persistence watchdog (`dashboard/persistence_watchdog.py`) | the data home stopped persisting after a healthy boot and the re-confirmed failure is the restart-curable `ENOSYS` case (a seccomp filter inherited from a torn-down sandbox). Only `ENOSYS` self-exits: a failure a restart cannot cure (full disk `ENOSPC`, read-only remount `EROFS`, quota) is logged loudly once per distinct reason (not every tick) but keeps serving, since a relaunch would meet the same boot preflight and crash-loop. While a confirmed `ENOSPC`, `EDQUOT` or `EROFS` lasts, the status frame's `data_home_not_saving` names it (`disk_full`, `quota`, `read_only`) and every page shows a banner saying new messages are not being saved; the next passing probe sets it back to `null`. It does NOT gate the exit on a supervisor being able to relaunch (`supervisor_reentry`): the gateway this targets is typically started by hand inside a sandbox (`nohup`) and may have no supervisor, where exiting 72 stops a silent zombie loudly rather than restarting it; a systemd/launchd gateway never inherits the filter but gets the clean relaunch when any other persistence fault later turns `ENOSYS`-shaped |
| 75 (`EX_TEMPFAIL`) | stale-asset watchdog | reserved and never produced: a vanished bundle is reported with an "update ready, restart to use it" notice and the gateway keeps serving |
| 69 (`EX_UNAVAILABLE`) | listener guard (`dashboard/listener_guard.py`), primary or secondary listener | the TCP listener could not be restored, so the process was alive but unreachable; a sidecar listener that cannot be withdrawn gives up with 69 before any rebind attempt |
| 77 (`EX_NOPERM`) | bind refresh (`dashboard/bind_refresh.py`) | a live policy refresh refuses the address the primary listener is bound to and, once the gateway is idle, the in-app restart cannot run, so the gateway stops rather than keep listening there (see [governance](governance.md), "Remote access") |
| 78 (`EX_CONFIG`) | gateway lock refusal (`gateway_lock.LIVE_HOLDER_EXIT_CODE`), before the gateway runs — not a shutdown | the serving-holder predicate (`GatewayLock._serving_verdict`) is True: the process `/proc/locks` positively identifies as holding `gateway.lock` is running, holds the configured dashboard port with its OWN socket at the address this gateway is configured to bind, and answers HTTP there — a sibling gateway already serves this home. The systemd unit's `RestartPreventExitStatus=` names this one status so it is NOT relaunched (see [cli](cli.md), *Service Management*); every other lock refusal — a holder no surface can identify, however the recorded pid looks; a holder whose own socket at the probed address is silent (a wedged gateway); a holder on the port only at another address, or one the platform did not report (the residual row, unasserted by design, so a stranger's answer there is never credited to it) among them — exits 1 and is relaunched |

The listener-guard path is Windows-only in practice: CPython's proactor loop
closes the LISTEN socket after one failed `accept()` and never re-arms it. The
guard rebinds first and only sets this status when rebinding keeps failing, or
when the rebind binds yet the loopback `/api/live` probe still gets no answer —
a state no rebind can fix.

**The stale-asset watchdog reports; it never exits the gateway.** When an update
prunes the running install, the process keeps running with its served bundle
(`dist/index.html`) gone. An update never restarts a running gateway by itself
([decision](../../decisions/2026-11-10-updates-never-restart-a-running-gateway.md)),
so `run_stale_asset_watchdog` (`dashboard/stale_asset_watchdog.py`) keeps serving:
a confirmed vanish (the bundle still missing `_CONFIRM_DELAY_SECS` after the first
missing sample, so a frontend rebuild that recreates `static/dist/` is not an
update) logs one CRITICAL line, records `update_restart_ready.mark(REASON_ASSETS_GONE)`
and calls `on_change` (the boot passes `push_refresh("update_available")`), so the
dashboard shows the same "update ready, restart to use it" notice a staged update
shows. A confirmed vanish while a staged update's note is up leaves that note as it
is (the CRITICAL line is still logged, once per gap): it already asks for the restart that brings the bundle back, and it names the
version the next update cycle checks before building it again. A later healthy sample drops that note, and only that reason's note, so a
staged update's note is never cleared by a healthy bundle. It returns `False` on
every exit and never sets `shutdown_event`: this path has no exit status, drain,
supervisor re-entry check or stay-up refusal. The
`shutdown_exit_code(watchdog)` term in `_shutdown_and_exit` keeps an operator
stop at exit 0 and the other self-initiated exits at their own statuses.
`update_ownership.restart_refusal` has its own tests; in core only
`dashboard/bind_refresh.py` reads it.

**The desktop app restarts the gateway it started when its window shows the
fallback page** (the one exception to the rule above for the watchdog's case,
[decision](../../decisions/2026-12-04-the-desktop-app-restarts-its-own-gateway-once-idle-when-its-window-shows-the-fallback-page.md)).
A window that loads after the vanish gets the "Dashboard HTML not found" page
(`DASHBOARD_HTML_NOT_FOUND_MARKER`, `dashboard/urls.py`), which cannot show the
notice above. The shell's `runtime/gateway/fallback-restart.js` restarts only when
all three hold: the MAIN window shows that page (a window still running the real
dashboard is left alone), the gateway is the child the app spawned and it still
runs (an adopted, service, remote or tunnelled gateway is never asked), and the
gateway's own `POST /api/restart/when-idle` answers idle, first as a read and then
with `commit`, the two steps `kirocrew restart --when-idle` takes, never forced. A
busy, held-off, refused or failed answer waits (15 s, 30 s, 60 s, then every 120 s)
while the window stays on that page, so a running turn is never cut. The restart is
the desktop's Settings restart (stop the child, respawn, reconnect), and the
`commit` is asked once its splash is up, right before the stop, with a deadline
longer than the gateway's drain. The splash, the main window and the same child
are checked before it and again once its reply is in; anything but a clean idle
answer with all three still true withdraws the stop, releases the commit and
reconnects the window quietly. One automatic restart per incident: when the
page is back after it, it stays, and a load of the real dashboard ends the incident.

The operator's opt-out from automatic restarts is read in one place,
`stale_asset_watchdog.auto_restart_disabled()`: `KIROCREW_AUTO_RESTART=0`, or an
`auto-restart.disabled` file in the directory the edition passes to
`set_auto_restart_state_dir` (core has no state directory of its own; an
unreadable one is not an opt-out). The watchdog restarts nothing, so the opt-out
changes nothing it does except one clause of its log line; the seam is there so
the edition's restarter and this watchdog answer from one definition.

**The watchdog stands down for this gateway's own update steps.** Some update
steps leave the served bundle missing while they run: a policy `apply_command`
replacing the install in place (the managed venv's unattended apply builds beside
the live tree, so the bundle it serves stays put), and a frontend build while
`static/dist` is still the dev-mode link into `website/dist` (Vite empties its
output directory first; once `_stage_dist_locked` has made `static/dist` a real
directory, a rebuild leaves it intact). Reporting a gap such a step is about to
close would be a false alarm, so each such step the gateway runs registers with
`update_ownership` for as long as it rewrites the install: the git update (from
the reset), `CommandProvider.apply`, and the dashboard update's worker. So does
the dashboard's `_restart_gateway`, so a restart's teardown is not raced. An update step hands the gap to the restart it awaits:
its own entry ends as the restart's begins, with no yield between. A restart
deferred while callback work drains stays owned for `DEFERRED_RESTART_MAX_SECS`
counted from the FIRST deferral; the coordinator's retries do not extend it, and
it ends early only when a restart commits (`restart_committed`, right before the
sessions close) or finds no usable interpreter (`clear_restart_deferral`). Each
kind has a generous maximum duration (`update_ownership.Step`); an entry past it
stops counting, with a WARNING, so a step wedged on an unbounded wait cannot
silence the watchdog for good. An expired entry is skipped and the search goes
on to older live ones, whatever its kind: the registry is shared by every task,
so the entry before an expired restart can be an unrelated update step that still
owns the gap.

The watchdog reads the registry (on the loop, no I/O) on every missing sample and
once more as the last thing before it reports, with no await in between, so a
step that starts inside the confirm window still stands it down; it names the
owner in a WARNING. A bundle missing at startup while a step owns it is waited
out before the arming check; if it is still missing once no step owns it, the
update made that gap, so the watchdog arms and reports it as a vanish (only a
bundle missing at startup with no owner ever seen is a dev install that leaves
it disarmed). The registry is in-process only: a shutdown can cancel only this
gateway's own steps, never another process's installer, so coordinating with a
terminal `kirocrew update` belongs to a cross-process lease, not to this.

An update that chose to stay up rather than restart records why
(`update_ownership.refuse_restart`): once it has moved the tree and its frontend
build failed (`build_frontend_async` returned `failed`: a restart would pair the
new backend with the previous bundle; the error names `logs/frontend-build.log`,
or says no log was written when none could be opened, as on Windows),
its dependency sync failed, or it raised after the move. A later update that
synced the dependencies of the tree it moved clears it. It is a record for the
log and for the edition; the watchdog does not read it.

### Event-loop stall watchdog & blocking-work executors

The gateway runs a single asyncio loop, so any blocking call on the loop thread freezes the whole backend. App Home skill loader construction and listing run together in a worker: listing can initialize/read the persistent SQLite metadata index. Two mechanisms contain this (see `dashboard/loop_watchdog.py`, `executors.py`):

- **Lag enrichment** — when the heartbeat measures lag over 1 s it claims one lag enrichment per episode (`claim_lag_enrichment`: skipped when `check()` already enriched or a capture is in flight, with a 60 s cooldown) and writes it through `log_lag_enrichment` to the logger only, never to the dump file.
- **Fatal-error dump** (`crash_guard.enable_faulthandler`): the one place that turns faulthandler on, called by the `gateway` entrypoint and by `crash_guard.install` (`test_crash_guard.py` pins that no other module calls `faulthandler.enable` or names `PYTHONFAULTHANDLER`). On Linux and macOS it is `faulthandler.enable()`, so a fatal signal dumps every thread's stack to stderr. On Windows it is `faulthandler.enable(all_threads=False)`, the current thread only. There faulthandler's handler is a vectored exception handler, so it also runs for an exception with the error bit set that an OS call raises and handles itself before it returns: every UI Automation hit test on a WinForms window raises one, 0x8001010D (`RPC_E_CANTCALLOUT_ININPUTSYNCCALL`), and still answers. An all-thread dump reads the other threads' frames without the GIL; when one of them is running Python the dump can fault, ctypes reports that fault as the `OSError` of the call, and after it faulthandler's fatal-error handler prints only the header, with no stack, for the rest of the process (`dump_traceback_later` and `faulthandler.dump_traceback` do not go through that handler and still dump). Measured on a Windows host with Python 3.12.10, in processes with four other threads running Python: the all-thread dump faulted in every process (40 faults in 168 hit tests, and 40 in 156 exceptions raised directly with no UI Automation at all), the current-thread dump in none (0 of 1,200 hit tests, 0 of 1,200 raised exceptions); with no other thread running Python the all-thread dump faulted on 0 of 1,200 hit tests. A real gateway, with no threads added, faulted on 5 of 150 WinForms hit tests with the all-thread dump and on 0 of 100 with the current-thread dump. The calling thread is blocked in the call, so its own frames hold still. Residual: each such exception still writes a `Windows fatal exception: code 0x8001010d` header and the current thread's stack to the gateway's stderr (`gateway-launch.log` under the desktop app, `gateway.log` on a detached start), which is harmless: the call answers and the gateway keeps running. A real fatal error on Windows dumps only the thread that crashed. `faulthandler.is_enabled()` is true on every platform, so the watchdog below still arms.
- **`LoopStallWatchdog`** — armed only when `faulthandler.is_enabled()` (the real `gateway` entrypoint; not `chat`/`tui`). The async heartbeat (`dashboard/server_runtime/heartbeat.py`, 5s interval) `beat()`s it each tick, re-arming the kernel's per-process alarm (`setitimer(ITIMER_REAL)` for `exit_after` seconds, `platform_compat.arm_process_alarm`) with `faulthandler.register(SIGALRM, chain=True)` on the crash-dump file: if the loop goes silent, the alarm dumps all thread stacks from inside the signal handler — in C, with no GIL, so it fires whether the loop thread is blocked in a syscall or holding the GIL inside a long C call — and then hands `SIGALRM` to its default disposition, which ends the process. **A suspend is not a stall:** the alarm pauses while the host sleeps (Linux runs `ITIMER_REAL` on `CLOCK_MONOTONIC`; macOS schedules it on the absolute mach timebase), and the loop's own monotonic clock stands still too, so a laptop resume misses no beat and fires no deadline. faulthandler's own `dump_traceback_later` timer cannot be that decider on every platform: it waits on an interpreter lock whose deadline clock is fixed when CPython is built (`sem_clockwait(CLOCK_MONOTONIC)` with `HAVE_SEM_CLOCKWAIT`, otherwise `sem_timedwait` on `CLOCK_REALTIME`, which jumps by the whole suspend on resume and fires any pending deadline the instant the host wakes, whatever its budget — the branch every portable interpreter build and every macOS build takes). Windows has no process alarm, and a process that already handles `SIGALRM` from Python (pytest-timeout in a test worker, an embedding host) owns `ITIMER_REAL` too; in both cases that timer carries the exit at the same budget and the alarm is never armed or cancelled (`exit_mechanism()`; the startup line says `exit_after=<budget> (alarm|faulthandler)`). The mechanism is decided once per arm and latched (`_armed_mechanism`), and each beat's cancel targets the latched one, so a `SIGALRM` owner that appears between two beats moves the exit onto faulthandler's timer at the next re-arm instead of leaving the pending alarm to fire beside it. Each alarm arm releases faulthandler's `SIGALRM` registration and registers it afresh: a repeat `faulthandler.register` reinstalls nothing while faulthandler believes it still holds the signal, so a temporary owner that handed `SIGALRM` back with `SIG_DFL` would otherwise leave the next alarm to end the process without a dump. On Windows, whose `time.monotonic()` counts a sleep, the heartbeat's lag and the daemon thread's silence are read on the unbiased interrupt time instead (`platform_compat.awake_now`), so a resume is neither lag nor silence there either; faulthandler's timer, re-armed by every beat, still carries the exit. The exit is by `SIGALRM` rather than status 1 and the dump carries no `Timeout (` preamble line; no consumer of either exists. `SIGALRM` and `ITIMER_REAL` belong to the watchdog in the gateway process, and to no successor image: the exec seams cancel the alarm before `os.execv` and the successor's entrypoint clears any deadline that still arrived (see "Restart after update"). A daemon thread measures the silence since the last beat on the clock a suspend does not advance (`platform_compat.awake_now`: `time.monotonic()` on Linux and macOS, the unbiased interrupt time on Windows) for the observability layer — enrichment, then the soft dump — on its 5s poll; each poll also samples the suspend-inclusive clock `platform_compat.boottime_now` (`CLOCK_BOOTTIME` on Linux, the wall clock on macOS, `None` where none exists) and an advance there of `SUSPEND_SKEW_MIN_SECS` (2s) or more beyond the monotonic advance is logged once at INFO as a resume; it decides no exit. Desktop/foreground launches automatically use 25s; managed systemd/launchd gateways, pod gateways (`KIROCREW_POD=1`, set by the pod boot), and gateways whose own supervisor sets `KIROCREW_SUPERVISED=1` (a container entrypoint, runit or s6, a restart loop; consumed at launch like the service marker and used only to pick this budget, never by the restart, uninstall or cutover checks), automatically use 90s because they have no Electron probe and WSL, VM, or heavy disk pressure can suspend scheduling long enough to make 25s a false death. The config value is nullable/automatic so an unrelated full config save cannot pin either launch-class default; any explicit `dashboard.loop_stall_exit_after_secs` value, including 25, overrides both. Older full-config saves may have materialized the former 25-second default; Kiro Crew reports that through the read-only superseded-default warning and `doctor` rather than guessing whether the value was deliberate. The managed path emits a non-fatal all-thread dump to stderr at `stall_after=30s`, never to the fatal crash-sentinel file, then exits at its service budget if the loop has not recovered. **The loop thread is always in the fatal dump:** faulthandler lists at most 100 threads (`FAULTHANDLER_MAX_THREADS`), newest first, so a gateway with more threads loses the oldest one, the event-loop thread. So at enrichment, while the alarm is armed, the daemon thread writes the loop thread's own stack into the crash-dump file from `sys._current_frames()`, under a `Loop thread 0x…` header and one `#` line giving the live thread count (`_write_loop_stack`), and on Windows then appends the enrichment's `# loop thread cpu:` sample, taken after the stack is saved; the alarm's dump lands after it. The daemon thread's first poll after a recovery, or its exit after an orderly `stop()` (including the pre-exec stop `_open_loop_watchdog` registers, so an in-place restart right after a recovered stall leaves no block), truncates the file back to where it was (`_drop_loop_stack`), so a recovered stall leaves it header-only; `beat()` and `stop()` do no file I/O on the loop thread, and a writer that sees a beat or a stop land during its write drops its own block. When faulthandler's dump also lists the loop thread (as `Current thread` on the alarm path, `Thread` on its timer path), the readers take that newer stack over the block. A daemon thread that cannot run in time (the loop thread holds the GIL in a C call, or the host is frozen) writes nothing, and the readers then say the loop thread is missing (below). **A paging loop thread is not a wedge:** on a host short of memory the kernel swaps out part of the gateway, and the loop thread stops beating while it faults those pages back in. So on Linux, once a silence reaches two poll intervals, each poll reads the loop thread's major-fault count (field 12 of `/proc/self/task/<tid>/stat`, parsed by `diag.threads._parse_stat`); a rise since the previous poll of the same silence re-arms the alarm, never past `exit_after + PAGING_GRACE_MAX_SECS` (600s) of total silence, and logs one WARNING per silence saying the exit is deferred. A beat that lands after the poll's sample wins, so a deferral never shortens a recovered loop's fresh deadline. A thread blocked in a syscall or holding the GIL in a C call takes no major faults and still exits on the normal budget; a thread wedged in Python code that keeps touching swapped-out memory looks the same as paging and can stay down for up to the full grace. On macOS the per-thread major-fault reader returns `None` (procfs is Linux-only), so a macOS managed gateway swaps in `read_loop_pageins_under_pressure`: it returns the whole process's `ri_pageins` count (`proc_pid_rusage`) only while the kernel reports memory pressure at or above WARN (`memory_pressure_level`), and `None` otherwise, so the deferral fires only under real pressure and a compressor-served stall with flat disk page-ins still exits on the normal budget. Because that signal is process-wide, not per-thread, it cannot tell the loop thread's paging from another thread's, so macOS uses a shorter `PAGING_GRACE_MAX_SECS_MACOS` (120s) cap and logs a message that names the process page-in count without claiming the loop thread is paging or that the loop is not wedged. On Windows, which has no per-thread fault count either, with the runtime fabric preview on (off, Windows builds main's watchdog, the same as Linux) the gateway passes `read_process_pagefaults_under_pressure`: the process's `PageFaultCount` (`GetProcessMemoryInfo`), only while free physical memory or free commit is at or below `WINDOWS_PRESSURE_FREE_SHARE` (10%) of its total (`GlobalMemoryStatusEx`), else `None`; it keeps the 600 s grace (a 32 GB host at about 1349 chats paged until the 25 s budget ended the gateway). **A paging loop pauses new starts:** every paging deferral, on any platform, calls `start_pause.note_paging()`, and a session about to be created waits in `start_pause.wait_clear` (from `session_parts.claims._budget_claim`) until 30 s (`PAUSE_SECS`) pass with no paging seen, for at most 600 s (`MAX_WAIT_SECS`), a person's start polling four times as often; a turn on a session whose process still runs is not held, while any start that needs a new session waits, a resume of a saved chat and a session whose process died included. A budget below `stall_after` (the desktop default) has no paging deferral. **A slow desktop loop is not a wedge:** for such a gateway, when the desktop app hosts it, each poll of a silence asks `dashboard/loop_progress.py` whether the loop moves on, and moves the exact alarm while it does, up to `PROGRESS_GRACE_MAX_SECS` (120 s) past the budget; the app reads that deadline from the dump file's header and waits for it, for about five minutes at most (`docs/build/desktop-app.md`, *A slow gateway is not ended*). **A loop that is behind is not a wedge either**, with the runtime fabric preview on (off, nothing below is deferred and the exit stays on its budget, as on main): each poll of a silence of two poll intervals also reads the loop thread's CPU ticks plus voluntary and involuntary context switches (`read_thread_progress`, `/proc/self/task/<tid>/stat` and `status`). They rise while the thread runs or waits for the GIL, and stay flat while it is blocked for good, so a rise re-arms the exit one budget out, on every budget the desktop one included, for at most `BUSY_GRACE_MAX_SECS` (120 s) past `exit_after`, and logs once per silence. A loaded gateway (512 chats on one host) went silent for 17-22 s and recovered five times, and one longer silence ended it at the 25 s budget of a plain `kirocrew gateway` launch. With the preview on, the loop thread's line in the stall capture is followed by the protocol a transport `_read_ready` frame reads for (`reading for`) and up to 12 outer frames (`from`, `describe_loop_thread`), and the capture also lists every other thread that is not parked on a wait, a queue or a selector (`describe_busy_threads`, at most 40), since faulthandler prints at most 100 threads, newest first, and on such a gateway cut the loop thread and the thread holding the GIL. With the preview off, or when that switch read fails, the capture is main's text: the collector's lines and the loop thread's frame (with its `Handle._run` callback), and no thread walk. **An app that starts is not a wedge:** while an app's hooks are loaded at a gateway start the budget is `APP_START_GRACE_SECS` (240 s) longer (`while_an_app_starts`, [app-kit-platform](app-kit-platform.md) §7.5), because an `on_startup` that blocks the loop would end the gateway at every start. **A paused process is not a wedge (#32512):** when the whole host stops running user processes (heavy reclaim, a frozen VM, `SIGSTOP`) the monotonic clock keeps running, so an armed alarm expires during the pause and lands on resume before any thread can look. So on a managed budget (`exit_after` at or above `stall_after`, the same line the paging deferral uses) the daemon thread makes the normal stall exit: each poll adds its own lateness past one poll interval to the time it could not run (`_note_own_pause`, one WARNING per silence once a poll is `SUSPEND_SKEW_MIN_SECS` late), and on the first poll when the budget net of that time is spent it rechecks the beat generation and pause-adjusted silence under the beat/stop lock before dumping and exiting on the watchdog thread (`_decide_exit`). It leaves the kernel backstop armed as-is, including when less than one poll remains: shortening it would let a pause in that window end the process before pause accounting can run. The thread raises the armed `SIGALRM` to reuse faulthandler's registered dump target and signal exit; the fallback dumps all threads to the same file and exits with status 1. Because that capture marks the watchdog as `Current thread`, it first writes the existing `Loop thread` block if enrichment has not done so. The existing dump header retains the backstop's deadline. Each beat, and `start()`, arms the kernel alarm one budget later than that as a backstop, `exit_after + min(exit_after, grace)`, where the grace cap is `PAGING_GRACE_MAX_SECS` (600 s) and, on macOS, `PAGING_GRACE_MAX_SECS_MACOS` (120 s), which `heartbeat.py` passes as `paging_grace_max`; a paging deferral moves the daemon thread's exit and re-arms the backstop one budget behind it, never past `exit_after` plus the grace. A host pause shorter than the backstop leaves the gateway running; a longer one still ends it with a dump, which the next boot reads as a host pause (below). A loop thread holding the GIL in a long C call starves the daemon thread too, so it ends at the backstop rather than on budget. Desktop budgets keep today's exact alarm, since a later backstop would let the desktop app's liveness kill land before the dump; an explicit budget below `stall_after` on a managed launch therefore still dies on a pause longer than it. **A host memory stall holds the alarm (`rfc-host-memory-guard.md` §4.7):** on Linux, for a gateway the desktop app does not host (`hosted_by_desktop`), every poll reads `/proc/pressure/memory` `full avg10` (`host_memory_stalled`, passed by `heartbeat.py` as `host_stalled`); while it reads `HOST_STALL_PSI_FULL_AVG10` (10) or more, each beat and that poll arm the alarm `HOST_STALL_GRACE_MAX_SECS` (300 s) past the budget and the daemon thread owns that silence's exit at the budget net of its own pauses (`_hold_while_host_stalls`, `_decide_exit`), on any budget; a loop thread that keeps running moves that exit as the busy deferral does (`_defer_exit_while_busy`), never past `exit_after` plus `BUSY_GRACE_MAX_SECS`. A pause the PSI did not read before it began still ends a desktop budget on resume. The stall reading is that PSI, or free memory under the notifier's tight line, read cgroup-clamped as the notifier reads it (`session_memory_guard_hold.posture_low`). **The watchdog exits a stalled gateway only once the memory guard has nothing left to stop (`rfc-host-memory-guard.md` §4.7):** the guard runs on the loop, so when a silence that read a stall reaches its pause-adjusted budget the daemon thread calls the guard's off-loop step (`tree_hold`, `TreeHold.step`, built by `heartbeat.py`), which scans the runtimes the loop last published (`session_memory_guard_hold.publish`, every guard pass and notifier sample) and, while the guard's trigger holds, stops the one tree the guard would pick; it holds while a tree is stopped or left and for `HOST_STALL_SETTLE_SECS` (10 s) after the last stop, never retries a tree that would not end in the same silence, and exits once nothing is left or at the outer bound, the larger of the budget plus `HOST_STALL_GRACE_MAX_SECS` and the alarm a paging deferral armed, less three polls, so its exit lands before the armed kernel alarm and never ends a paging gateway sooner than main; a silence in which no step found the guard's trigger held and nothing was stopped (also when the stall reading ended before any step ran) is recorded as `wedge`; a paging deferral that moves the exit past the budget does not move the guard's turn or the outer bound. A beat ends the hold with no exit. Every hold (recorded even when the loop beats while the step runs) and every daemon-thread exit (written only once the exit commits) appends one JSON line to `<data home>/diag/watchdog-reasons.jsonl` (sandbox-masked `diag/`, written through `atomic_write.append_line` with `O_NOFOLLOW`; `reasons`, `dashboard/watchdog_reasons.py`): event, why (`wedge`, `memory_stall_stopping`, `memory_stall_nothing_left`, `memory_stall_outer_bound`), budget, silence, pause, PSI, free memory, trees stopped, refused, left and heaviest with their chats and items, and thread count (the loop thread's stack stays in the crash dump). The next boot (`_spawn_watchdog_reasons` after `_restore_dashboard_sessions`, so the chats it names have their slots) and the first beat after a held silence (`take_reasons_pending`) claim the file by one rename (under the lock each append holds, `_SPOOL_LOCK`), merge one silence's records (`merge_silences`), and tell each chat once per silence through `SessionManager.on_memory_guard_stop` (a chat notice, and a `question` report on a sole owner's bound item); a wedge record is logged only. Kernel-alarm exits write no record. If the alarm is off (`exit_after=None`) or fails to arm or re-arm, no fatal capture can follow, so that soft-only dump is written to the dedicated dump file as well as stderr to remain discoverable. `KIROCREW_SERVICE_MANAGED=1` in the generated systemd unit or launchd plist is the live service's sole managed-launch authority (the pod boot never sets it and a pod's unit never carries it, so restart and uninstall decisions stay the live service's); inherited systemd metadata is deliberately ignored because descendants receive it too. `kirocrew doctor` detects an installed definition without the marker and tells the operator to run `kirocrew service install` once to regenerate it and adopt the managed-service default. **Sustained lag** is judged on the same daemon thread: `beat()` records the gap it closed, and each poll that sees a new beat takes that gap minus the 5s heartbeat sleep as one sample. Three samples in a row of 2s or more open an episode: one WARNING (`event loop lagging`), `lagging` set and `sustained_lag_episodes` counted; an on-time beat ends it with one INFO. This catches a loop that keeps answering seconds late without ever going silent long enough for the stall path. `/api/health` carries `loop: {lagging, sustained_lag_episodes}` behind the same direct-local gate as `version`.
- **Default-executor liveness** — the loop staying live is not enough: every `asyncio.to_thread` call waits in the loop's default executor, so when all its workers are blocked (a disk stall, say) no turn starts, every bounded `to_thread` caller times out, and the loop keeps beating, so the watchdog above sees nothing. So the heartbeat beats only while `LoopStallWatchdog.default_executor_live(loop)` answers `True`. With no probe in flight it submits a no-op through `loop.run_in_executor(None, ...)`. A probe still unrun after `EXECUTOR_BUSY_SECS` (5 s, read at the heartbeat, so logged up to one beat later) logs one WARNING `default executor busy: a call has waited <n>s for a worker; <busy> of <max> workers busy, <n> calls queued: <count>x <module.qualname> at <file>:<line> <function> > … (<age>s); …` from `EnqueueOnlyThreadPoolExecutor.describe_running()`: the calls that hold the workers, longest first, at most 8 entries, names and code positions only, never an argument. Each entry gives the call's innermost four Kiro Crew frames, outermost first, or its one innermost frame when it has none; calls with the same name and the same functions are one entry, printed with the lines of the longest-running one. It repeats at most once per `EXECUTOR_BUSY_LOG_EVERY_SECS` (60 s) and changes nothing else. A probe still unrun after `EXECUTOR_STALL_SECS` (300 s, on `platform_compat.awake_now`, so a suspend does not count) logs one ERROR naming the executor and withholds the beat, so the stall watchdog's enrichment, soft dump and dump-then-exit fire on the usual budget after it, with the threads' stacks in the crash dump (faulthandler's 100-thread cap above applies). The paging deferral stands aside while the beat is withheld for the executor: the loop thread is running then, so its faults say nothing about the silence. The probe running again resumes the beats with one WARNING, and the stall recovers like a loop stall does. The budget is minutes, not the loop's seconds, because a busy pool runs the probe once the work ahead of it drains; a queue that deep has already failed its bounded callers many times over. A desktop launch reaches this exit too: once the gateway id is known, the direct-local `/api/live` answer reads it on the loop (`gateway_identity.cached_gateway_id()`), so the app's probe keeps answering instead of queueing behind the stalled pool, and the app's kill after about a minute of missed probes cannot land before the dump. The app then restarts the gateway after the same minute of missed probes it waits after any watchdog exit, about six minutes into the stall rather than one. Idle dashboard terminals cannot drive the pool into this path: each shell's PTY reader blocks on a thread of its own (`mc-pty-reader`), never a default worker (the terminal teardown paragraph in `learn-cron-dashboard.md`). A terminal's input write (`_write_all`) still runs on the default executor, and holds its worker while the shell's foreground program is not reading its input.
- **Cautious boot** (`dashboard/cautious_boot.py`, `dashboard.cautious_boot`, default on, restart-only): when startup finds a loop-stall crash dump with thread stacks under 30 min old (`RECENT_DUMP_MAX_AGE_SECS`), `pause_before(group)` staggers the startup battery (MCP servers, cron scheduler, app backends): `MAX_DELAY_SECS` (10 s) on a `tight`/`critical` `resource_status` posture, `MILD_DELAY_SECS` (2 s) otherwise. Groups that ask while another is still pausing (the app backends start on their own task) get one window each, one after the other. The session restore is not a group and never pauses: rebuilding a chat starts no agent process, and after a crash the chats are what the person looks for first (`test_the_session_restore_never_pauses`). The MCP probe is the last group: the dashboard starts it once the chats are restored, on a task that pauses first, and `run`, which waits for that same probe before it warms sessions, waits out the pause (`pauses_over`) instead of starting it early. With the runtime fabric on, a gateway that serves the page waits for neither, except in the starts that "The MCP probe lets a person go first" names. A third signal downgrades it one step: both servers dispatch (never await, so a stalled data home cannot hold the start) `crash_dump_store.record_healthy_boot`, the dashboard once every saved chat is back (`start_around_tabs._start_after_tabs`, so never in a start whose restore failed or was stopped) and the API-only server where it publishes `DashboardState.ready`. It waits for the enabled apps to have started and, in the dashboard, for the boot MCP probe to be over, since both are part of the battery, and writes this process's `(pid, domain, start_id)` to `<dumps dir>/last-healthy-boot` through `atomic_write`; `dump_owner_reached_healthy` matches it against the dump header, and when the dump's writer had finished its start the next boot runs un-staggered on a calm host and mildly staggered on a pressured one. The marker names only the newest gateway to finish its start, so `later_boot_reached_healthy` gives the same downgrade when the marker is newer than the dump's last write and carries the dump's PID domain (no start identity needed): a later boot ran its whole battery after the stall. The owner match fails closed toward staggering: a missing marker, a start identity absent on either side, a recycled PID or another host's marker all answer no, and the read uses `O_NOFOLLOW`/`O_NONBLOCK` plus an `S_ISREG` check, bounded to 256 bytes, so a planted link or FIFO reads as absent. Any evaluation error boots normally. `start_is_staggered()` answers whether such a start is still being spread out, until the battery is away (`battery_started`, called where the healthy marker is written); while it is, a page's chats are pre-started no sooner than after their ordinary wait, and a Bot's thread not at all (learn-cron-dashboard.md, the `slot_focused` frame; crew-mode.md, "Its session is back before the first message").
- **Host-wide pause vs loop stall** (`dashboard/crash_dump_store.py`, `dashboard/loop_watchdog.py`) — the dump header's third line carries a fixed-width `alarm-due=` field. The watchdog's daemon thread keeps it at the armed stall alarm's deadline on the wall clock with `os.pwrite`, or on Windows, which has none, through a second handle on the same path, so the fd faulthandler writes at keeps its position (never from the loop thread), and writes the unset value once the alarm is off, before any soft dump can reach the file. The kernel delivers an expired alarm only when the process next runs, so a wedged loop's alarm fires on time while one that expired during a host-wide pause fires on resume. `dump_host_pause_secs` reads the lateness between that field and the dump's modification time; `HOST_PAUSE_MIN_LATE_SECS` (20 s, above one poll plus one heartbeat) or more is a host pause. The next boot then blames the host: cautious boot takes the same one-step downgrade as a prior instance that reached ready, `stall_attribution.describe` says so instead of naming a frame or recommending `cron pause`, the cron breaker pauses nothing, the doctor counts no issue, and the boot notification says the host stopped. A dump is named for its gateway's start, so the doctor and the boot replay line also print `dump_fired_at`, its last write.
- **Deferrals never shorten the alarm** (`dashboard/loop_watchdog.py`, `_rearm_alarm`; runtime fabric on only) — with the runtime fabric on, neither stall deferral re-arms the kernel alarm earlier than the one already pending, so a loop thread that both pages and runs keeps the paging grace, not the shorter busy cap (`loop_watchdog_fabric.defer_exit_while_busy`). A deferral that pending later alarm covers still moves the daemon thread's own exit, so a loop thread that paged once and then only runs keeps the busy grace too; only a beat since the deferral sampled cancels its move. With the fabric off there is no busy deferral and a deferral re-arms at the asked time, as on main.
- **Crash-dump retention** (`dashboard/crash_dump_store.py`) — every boot runs `sweep_stale_dumps` then `rotate_dumps` before it opens its own dump. A header-only dump says only that faulthandler never fired, so an orderly end marks it: `record_clean_exit` creates an empty `<dump name>.clean` beside it (`O_EXCL`, never the dump's own bytes), through `mark_clean_exit` (off the loop, bounded to 1 s) as the last step of each orderly exit (`_shutdown_and_exit` before its final force-exit park, and the owner's `/kirocrew restart` before `hard_exit`), and just before an in-place restart's exec, which skips that exit. The update restart marks only after its final unbounded callback drain, so a gateway killed while that drain hangs still reads as unexplained, then looks once more without waiting: work that arrived while the mark was written withdraws it and is drained first (a withdrawal that outlives its 1 s bound can still leave the mark). `unmark_clean_exit` withdraws it when that restart is skipped or its exec fails, and a write still in flight then leaves nothing. Marking earlier would vouch for a teardown that can still wedge and be killed; `open_dump_file` clears any marker its new dump's name already had, and writes `_CLEAN_EXIT_AWARE_TOKEN` into the dump's first header line: a header-only dump without it was written by a build before the marker, so it reads as a clean exit and an upgrade does not report the last pre-upgrade session as unclean. The sweep removes a header-only dump only when its owner is confirmed dead AND it reads as a clean exit (the marker is present, or its header lacks the token), and deletes the marker with it; a dead owner's token-bearing header-only dump without a marker is an unexplained exit (killed or crashed without the alarm firing) and is kept, as the only trace of that gateway, for the `kirocrew doctor` `unclean:` row (`unexplained_exits`). An in-place restart's exec keeps the pid and its start identity, so a dump naming this process's pid has a live owner only when it is the dump the running image opened or it carries no marker: a marked one was written by an earlier image, which marked it before the exec that closed its fd, and the sweep and rotation read its owner as dead. Under the `max_dumps` cap rotation sacrifices marked or unattributable header-only dumps first, then unexplained exits, then unreadable files, then dumps with stacks, oldest first within each; live-owner dumps are never victims, and a foreign-domain dump written within the last 7 days (`FOREIGN_DUMP_KEEP_SECS`) is neither a victim nor counted toward the cap, while an older one rotates like a dump whose owner is gone (a host rename leaves this machine's old dumps in a domain that never runs again). Startup replay and cautious boot read stack-bearing dumps only, and the diagnostics bundle leaves markers out and gives unexplained exits only the crash-dump slots nothing else fills.
- **Bounded executors** — blocking work is offloaded off the default executor (which the loop uses for DNS) into dedicated bounded pools defined in `executors.py`; for example `maintenance_executor()` (`mc-maint`, fast orphan-reaping sweeps + agent-overlay rewrites) and `cron_executor()` (`mc-cron`, long/concurrent cron command & script jobs), kept separate so a burst of cron jobs cannot starve the orphan sweeps. `channel_settings_executor()` (`mc-chanset`, 4 workers) runs the config, credential and SDK reads behind every `GET /api/<channel>/config` (`dashboard/channel_config_read.py`), so the Messaging Channels page answers while the default executor is full and a slow config disk does not stop the loop; the first read builds it on one `subprocess_executor()` worker (`channel_settings_pool_off_loop()`), because building a pool starts threads: reads that arrive meanwhile share that build, and the read after a failed build starts a new one. That build holds a lock of its own, not the one the other getters share, so a getter the event loop calls never waits for it. Gateway start does not build it. MCP `probe_all()` fan-out is bounded by `PROBE_MAX_CONCURRENCY` (5).
- **`init_socket_mode` is a coroutine awaited ON the loop, never offloaded whole** — `WSSocketModeClient.__init__` ends in `asyncio.ensure_future`, which requires a current event loop in the constructing thread, so running the function in a `to_thread` worker would crash every Slack-enabled boot with `RuntimeError: There is no current event loop` (under systemd the unit would crash-loop into `StartLimitBurst` and stay `failed`). Its two blocking calls — the YOLO grant's profiles-dir walk (`set_yolo_mode` → `grant_declared_yolo`) and the enterprise `auth.test` network call (`validate_enterprise`) — are offloaded individually *inside* the coroutine, which keeps the security-relevant early-return ordering (owner check → YOLO grant → enterprise validation) intact. Pinned by `test_slack_events_coverage.py::TestInitSocketMode` — including a test that constructs the **real** `WSSocketModeClient` (a mocked constructor would hide the defect) and a source-level pin refusing `to_thread(init_socket_mode, ...)` at the gateway call site.

### One listener, two applications

`dashboard/staged_runner.py` (`StagedRunner`, on the hardened `SlowlorisAppRunner`) lets a start accept connections before most of the gateway is loaded. One small application, *first*, answers the few requests a page opens with; the whole application takes over the same server object later, so an open connection, a waiting request, a websocket handshake and the listener's guard all carry over. [The staged start](#the-staged-start) runs on it.

| Until | A request `mine` admits | Every other request |
|---|---|---|
| `answer_from_whole()` | *first*, through its own middlewares. A handler that raises `NotYet` leaves its request to wait, and what *first* noted on it is cleared | waits |
| the same, after `refuse_rest(code)` (the start hangs) | the same | 503 with `code`, the waiting ones at once. A websocket and an HTTP/1.0 request go on waiting |
| the takeover has happened | the whole application, the waiting requests included, through all of its middlewares | the same |

- `set_up_whole(app)` starts the whole application on the runner and answers nothing from it. A stop from then on runs its shutdown and cleanup handlers, also when its start failed. Both applications must have one `client_max_size`, or the start ends.
- The runner decides nothing about a caller. It never answers for the whole application, and a refusal says only that the start is not finished.
- A request whose client left while it waited does not run: the client may have sent it again, and a write would then run twice.
- A stop before the takeover answers what waits with `start_stopped`.
- The listener guard is armed on this runner at the first accept and rebinds before and after the takeover (`test_staged_runner.py`). A connection Windows had not accepted when the listener died is lost, as on any gateway.

### The staged start

A person who starts the gateway wants to see their sessions and then the chat they left open. The page and the list need a tenth of the modules, a saved chat two fifths. So a plain `kirocrew gateway` answers those first and loads the rest behind them (`kiro_crew/staged_start.py`):

| Step | What happens | Where |
|---|---|---|
| 1 | The steps every start takes ahead of its event loop: refusals, data home, config, the governance ceiling, the gateway lock | `gateway_entry.start` |
| 2 | The signing key is checked; the signing secret, the revocations and the security log are read; both loopback families are bound, or the one a host without IPv6 has; the listener accepts, its guard is armed, and this run's credential is published | `dashboard/first_stage.py`, `FirstStage.begin` |
| 3 | numpy, then the two children of `gateway_early_start`, then the modules a saved chat needs, one at a time on the loop's thread | `staged_start._start`, `gateway_imports.py` |
| 4 | The dashboard state is made, and the chats on screen are built; from here a page of a chat is answered | `FirstStage.open_chats`, `dashboard/first_stage_chat.py` |
| 5 | Every other module, in the order the last start finished them | `gateway_imports.py` |
| 6 | The start every gateway runs. `start_dashboard(listener=)` takes the stage's socket, credential, runner, guards and dashboard state instead of its own | `cli_server._gateway` |
| 7 | The takeover, right after the chats on screen are back (`tab_restore.wait_for_screen`) | `FirstStage.take_over` |

**Which starts.** The entry points' own `gateway` command line only: a distribution that wraps the start calls `cli.main`, which loads everything first. Of those, not one with `--headless`, `--slack-only` or `--seed`, a live target, `KIROCREW_BIND`, no boot image (it holds the order of steps 3 and 5), an entry port, the Shared Crew preview, a managed proxy, a companion edition or the LTS build, or an update a person armed. A variable counts too when only the home's `.env` sets it. `KIROCREW_BOOT_IMAGE=0` turns the staged start off with the image, for one process. Every one of these loads everything before its listener opens (`staged_start.wanted`, `fits`; `test_staged_start.py`). A staged start reads the home's `.env` into its environment right before step 2 (`gateway_entry.start`), so the port and every other variable set there counts for its listener as it does for any other. `KIROCREW_READY` and `/api/ready` 200 mean the same in both: `/api/ready` answers 503 until `DashboardState.ready`.

**Who is answered before the takeover** (`FirstStage._mine`): a read over HTTP/1.1 from this machine's own browser, addressed to this listener by a loopback name with its port, for the page, the build's files, `/api/theme/boot`, `/api/ui-prefs`, `/api/chat/short-list`, a page of a chat (`/api/chat/slots/{slot}?limit=`), health and readiness; a document with a sign-in link; and the desktop app's `GET /api/token/local` and `POST /api/shutdown`. Each passes the barriers of the whole application, the same functions in the same order (`_facade_compose.borrow`), so it gets the answer that application gives. Everything else waits for it: a write, a websocket, another host, any forwarding, relay, `Authorization` or `X-` header, an app's token, HTTP/1.0 (another gateway's start asks with it whether this one serves), and any request whose answer is not known here, such as one from a user who is not the owner. `test_first_stage.py` asks one listener the same requests before and after the takeover and compares the answers.

- **Every `/api/` read waits until this run's credential is published**, so no caller meets an older run's.
- **Nobody is signed in while an app backend of an earlier run may live.** It holds its app's secret, and only the vet decides whether its app may run (app-kit-platform.md §7.5). `dashboard/leftover_app_backends.py` reads the record those backends leave; when it names one that may run, the signed-in reads, the sign-in, the mint and the stop wait for the takeover, which comes after the reap. The page still comes.
- **The page waits for the apps' frame origins**, read again once their registry is loaded, only when the last scan admitted one (`run/app-frame-sources`), because its header would lack them.
- **The list** is `dashboard/first_stage_list.py`: the rows the last gateway saved, as `api_chat_short_list` gives them at this moment, while they stand without a look at a transcript. After an update, a crash or a change of the redaction rules they come from the transcripts, right after step 4 (`first_stage_chat.list_from_transcripts`): at most 40 transcripts are read (`FIRST_ROWS`), the newest first, and at most 40 more for the pinned and the filed chats, which stand above the others; the saved rows still say which they are, also under other redaction rules (`short_list_store.pinned_or_filed`). A list that leaves chats out says `partial`, and the page asks for it once more when its socket is open. The whole gateway begins to read those chats as it takes the state over (`short_list.read_ahead`, only when a page got such a list), so they are there by then. The list carries `X-Crew-Start: 1`, on which the page holds its other requests back (learn-cron-dashboard.md), and is not kept by the browser.
- **One dashboard state.** `first_stage_chat.open_state` makes the state this gateway has for its whole life. Its services do not exist yet: `SessionsToCome` stands in for the session manager and says that no session runs, and `start_dashboard` puts the real ones in (`DashboardState.attach_services`). So a chat the stage built is the chat everything later works on, and none is built twice (history.md "What the restore builds, and in which order").
- **A page of a chat** is the route's own handler (`chat_api/slot_detail._slot_detail`) behind the redaction audience, on that state. The owner's redaction setting is published before the state is made, so the text is the one the whole application gives (`test_first_stage_chat.py`). The chats on screen are built first, a chat somebody clicks right after them. A Bot's and a channel's chat wait for the takeover, because the passes of the start can still change them; so do a chat that is not coming back, a read of the whole history (no `limit`) and one that asks for `crew_chat_id`.
- **The person is told once** (`dashboard/start_announcement.py`): with a list that has a session, a built page and no such backend, the stage prints the address, opens the browser and lets `/api/ready` say `page_ready`. Otherwise the gateway does, at the time it always has.

**Threads.** Until the takeover only the loop's thread imports a `kiro_crew` module. Two threads inside one import cycle can each be handed a module whose body has not finished. What a worker thread of the stage needs is loaded with the stage, or with step 3 for a chat (`first_stage_chat.py` imports what the restore and the handler import inside their functions; `test_first_stage_threads.py`), and an answer or a chat being made gets 50 ms at a time from the imports, half a second in all.

**A start that hangs** is told to whoever waits 120 s after the process began, as long as the desktop app waits (`start_stalled`), and the log gets the stack of every thread and task. The time the start waited for its port is left out: after a restart Windows can hold it for minutes. The page, the list and a chat that is back are still answered, the start goes on, and it can still take over. The page's websocket goes on waiting: a page whose socket is refused says that its gateway is gone, and covers the sessions it shows.

**A stop** (`SIGTERM`, Ctrl+C, a terminal that closes, `POST /api/shutdown`) before the gateway installs its own handling cancels the start; Ctrl+C is the person's own stop, so it leaves the same mark as in a running gateway and no approval mode comes back (`staged_start._note_ctrl_c`); the stage then stops its guards, withdraws its marker and credential and closes the listener, in `GRACEFUL_SHUTDOWN_SECS` at most, and the process ends as the gateway's own way out ends it: the queued writes, the audit queue and the log are written, and no worker thread is waited for (`staged_start._leave`). So one client that does not read its answer, or a thread on a slow disk, does not keep the gateway lock from the next start. A start that fails in that time says why and leaves the same way. From there on the gateway stops itself as during any start, and takes the listener from the stage when it has no server of its own yet (`start_stop.py`). A listener that is lost and cannot be bound again ends the process with 69, as after the start.

### Boot image

A start imports about 5,000 modules. `kiro_crew/boot_image.py` serves them from one file, `<package>/__pycache__/gateway-boot.<cache tag>.image`, instead of one lookup, `stat` and read per module. `_bootstrap.prepare_gateway_imports()` installs it for `gateway` in both entry points (`_bootstrap.main`, `kiro_crew/__main__.py`), right after the shadowed-stdlib check. `cli.main` does the same for `gateway`, so a gateway that an edition's own entry point starts has it too, for the modules it has not loaded by then. It is in that process only: the CLI, the MCP servers and the MCP gateway daemon import from their `.pyc` files. What loads before the install comes from single files too, so the package's `__init__` imports neither `asyncio` nor `logging`, and the start takes both from the image.

The file holds, in load order:

| Part | Used for |
|---|---|
| The code object of every module the last start loaded, with docstrings dropped as `docstring_drop` drops them | `_Finder`, placed right before the path finder on `sys.meta_path`, so another tool's import hook still sees every module |
| The compiled methods of each dataclass, by their text | `dataclasses.exec` |
| The arguments of each compiled regular expression, by pattern and flags | `re`'s own pattern cache, which it asks before it compiles |
| The names of the modules that start had loaded when it was ready, in the order they finished | `modules_until_ready()`, for a start that imports one module at a time |

**The order.** The import system moves a module to the end of `sys.modules` when its body ends, so `start_is_ready()`, called right before the `KIROCREW_READY` line, only copies that order. Every module comes after the ones its own body imports, so importing the names one by one runs one body at a time. A submodule that its package imports is left to the package, whose name comes later, and an import cycle is one step. The order says what to import early and nothing else: a module that is loaded already, whose file changed, that is gone or that does not import is left out, and the import statement that needs it loads it or fails as it would have. So an optional library whose own dependency broke since the last start costs its feature, not the start (`gateway_imports.py`). `test_boot_image.py` imports the gateway this way and compares every module with the ordinary import. Every start imports `first_stage_chat` before the rest (`gateway_entry.start`), so the order begins with what a saved chat needs. A sealed image names a module it holds no code of too, such as `_build_info`: its tree still has the file.

**It is a cache.** Every rule below ends in the import Python would have made itself:

- A module is served only while its source has the size and modification time it was built from. A name in a folder whose entries changed, and every top-level name, is looked up on the path first; the image then supplies only the code. On Windows one folder listing answers for its files until the saved chats are back (`start_is_serving`, called by `saved_chats_barrier.py`), and each file is looked at on its own after that.
- The whole file is refused for another Python build, another format, a wrong length, or when `boot_image.py`, `boot_image_fill.py` or `docstring_drop.py` changed. `KIROCREW_BOOT_IMAGE=0` turns it off for one process.
- A Python with no `_blake2` of its own has no image, and a start on it is one without: a build made without it, or a distribution's Python on a host in FIPS mode. `hashlib` cannot stand in, because it has no blake2 there either.
- Each read is one `pread` on the open file, never a mapped page (`_ImageFile`). In a folder that several machines share, another one can delete the file or put its own in place while this start reads it; a mapped page that is gone ends the process with `SIGBUS`, a read fails and the module comes from its own file. Windows has no `pread`, and a mapped file cannot be deleted or replaced there (`_MappedImageFile`).
- `_build_info` is never in it: packaging rewrites that module after the rest of the tree is final. An app's own code is never in it: only modules under the package, the standard library and the installed packages are.
- A dataclass text or a pattern is recorded only while a module under those folders is being imported (`_in_module_body`). One compiled later can hold a secret or what a person typed, and would put it on disk.

**Who writes it.** `compile_caches.start` runs `boot_image_refresh.refresh_after_start` 45 s after the last saved chat is back, never in `--test-mode`. It removes the hooks and the finder, and builds a new image only when the start had to make 25 modules or 400 codegen results, or more, itself. The build is a low-priority child (`background_compile.BackgroundCompile`, shared with the opt-2 cache) with this package first on its path, and the exit and restart paths end it, in a thread: on Windows that waits for the child's whole process tree (`compile_caches._track`). It compiles each source itself, never through a link and only inside the folder its root names, because it runs outside the sandbox over folders a sandboxed agent may write. Before it stores a name it checks that the name still means that file. A module whose source did not change keeps its bytes, also one that only another home's start loads. The first build takes some 20 s of one core, a later one only the files that changed. An update of a managed venv has the new tree write its image before the switch (`first_start_prep`, [cli: The release is the unit of install](cli.md#the-release-is-the-unit-of-install)), so that tree's first start has one. A new file, never an existing one or a link, with the mode of a `.pyc`, is renamed into place; what a killed gateway left is removed by a later build. The child itself ends within a second of a gateway that was killed: it runs that gateway's Python from that gateway's folder, and an updater that looks for a process in an old folder before it removes it would keep the folder for one more start.

**What a Windows start reads ahead.** A start that finds its files outside the file cache (after an install, an update or a reboot) waits for each compiled extension, the DLLs behind it and the image itself one at a time, each with its first antivirus scan. `kiro_crew/__init__` hands the list `<package>/__pycache__/gateway-boot.<cache tag>.reads` to `boot_prefetch.start` on its first lines, for `gateway` on Windows only: six threads read every listed file once and throw the bytes away, so the start's own opens find them in memory. Nothing is loaded from what they read, so a wrong or old list costs time and nothing else; a line is only a path relative to the folder the package is in, never rooted or with a drive, and one that leaves the install's own folders is not read. The image's maker writes the list beside it: a desktop build from its traced start (the bytecode of the modules imported before the image, the image, every DLL the process mapped and every file it opened for its content), a venv install after a start that wrote a new image. `KIROCREW_BOOT_IMAGE=0` turns it off too. The Windows installer calls `boot_prefetch.read_all`, which reads the same list to its end, with the Python of an update it has unpacked beside the running app, so the antivirus is done with these files before the first start of the new version. A desktop build also records the patterns and dataclass texts the gateway's imports make with the adoption table the tree ships, so a pattern built from that table is in the image as well.

**Where it may be written.** Beside the package's own `.pyc` files, with their trust: whoever can write there can already change what the gateway runs, and a packaged install seals the folder read-only for every sandboxed child. Nothing is written when Python writes no bytecode there (`-B`, a redirected `pycache_prefix`, a folder this account cannot write) or on the desktop app's bundled interpreter, whose tree is signed. A desktop build makes the file itself (`packaging/build_boot_image.py`), marked `sealed`: that tree is only ever replaced whole, so its files are not looked at, and a sealed image counts on the bundled interpreter only. It keeps a digest of each module's source, which no start reads: `packaging/build_boot_image.py --check` compares them with the tree before it ships.

Measured from spawn to `KIROCREW_READY` with an empty home, without and with the image (medians of 4 or 5 alternating starts; 8 vCPU cloud machines, and an M5 Pro Mac in use):

| Install | Without | With |
|---|---|---|
| Linux, venv | 4.0 s | 2.4 s |
| Linux, venv, cold file cache | 10.2 s | 4.9 s |
| Windows Server 2022, venv | 8.8 s | 4.8 s |
| Windows, desktop backend tree | 14.7 s | 4.8 s |
| macOS, desktop backend tree | 10.0 s | 4.5 s |

The gateway's memory is the same. The desktop trees gain more: Windows ships no bytecode for about 2,000 of the modules, and macOS reads and hashes each source beside its bytecode.

### Packed modules

The Windows desktop build keeps about 7,900 of the 9,300 modules below `site-packages` in two archives (`packaging/pack_python_modules.py`, [desktop-app](../../build/desktop-app.md)); every other install has files only, and nothing below runs there. `kiro_crew/packed_modules.py` imports from them through a hook on `sys.path_hooks`, so the path finder still decides, folder by folder:

- **Who gets it.** Every interpreter that has the bundle's `site-packages` as its own, through `00-kirocrew-packed-modules.pth`. That file imports `_kirocrew_packed`, a copy of the module, because it runs before this package may be imported. `kiro_crew/__init__` makes that copy `kiro_crew.packed_modules`, and tells an interpreter that only has the folder on its path (`PYTHONPATH`) itself. A child started with `-S` imports the standard library alone, which is not packed.
- **Who does not.** An interpreter of another environment that is handed a path into the tree: it runs no `.pth` file of the bundle and may never import this package. It gets files, so whatever is handed over that way stays one. Of this package those are single programs (the browser worker, the local model servers, the Strands gate, the remote session worker and the cloud host scripts), which the build's rules keep by their names or folders. Of the installed packages it is `pip`, whole: `pip --python <another>`, with which Settings installs the browser, starts pip's own runner file there. The build finds such a package by a program in it that no import could name and that loads the package from its own place.
- **One folder under two names.** The app's folder can be a link while a `PYTHONPATH` names what it leads to. The finder serves each entry of `sys.path` that holds the archives under its own name.
- **A module is what it was.** `__file__`, `__path__` and the file names of tracebacks name the place the build took it from; `inspect`, `pkgutil`, `importlib.resources`, `importlib.metadata` and the `pkg_resources` of an older setuptools answer as before (the finder has `FileFinder` in its `__mro__`, by which the last one knows it). One answer is shorter: the `files` of a distribution leave out its packed modules, because `importlib.metadata` lists only files that are on the disk. `linecache` is taught to read a packed module's lines by file name (`teach_linecache`), because it asks the loader of the module a function claims to belong to, and a facade's functions claim another. The interpreter opens the file for the traceback of an error nobody caught, so `sys.excepthook` prints that one through `traceback`. An error nobody caught in a thread, which `threading` prints, names file, line and function without the line's text.
- **A real file wins.** The folder's own files are looked at first, so a package installed over the app, or a managed install's own files, replace a module by being there. Deleting them brings the packed module back: a module cannot be removed from a packed tree ([desktop-app](../../build/desktop-app.md)).
- **Bytecode.** The archive holds it for the closure `precompile_windows.py` traced. Python compiles any other module at its first import and caches it in that place's `__pycache__`, compared by the CRC of the source.
- **Nothing stays open.** Each read opens and closes the archive: Windows renames no folder with an open file in it, and an update renames this one. The index is read once per process, on the first import from its folder. An archive that is gone or not as long as its index says is none, and a read that fails is an `ImportError` that names the archive, for each module anew: "no such module" would pass for an optional package that is not installed.
- **The folder's name can lead to another version.** A managed install keeps one folder per version and may lead the name a running gateway knows its folder by to a newer one. A module that is a file comes from there at its next import, so a packed one does too: a read that meets another archive (its size or time differ) opens that one and its index, once, and the process goes on with them; where the newer version has the module as a file, it reads the file. One case is later than with files: a module that was a file in the older version and is packed in the newer one is found once any packed module has been read.
- **Trust.** The package's archive lies inside the package folder, which every sandbox mode seals read-only; the other lies in `site-packages`, as writable as the files it replaces were.
- **The boot image** is made after the packing, reads the sources through `packed_modules.source`, and falls back to the archive where it would to a file.

A new place that opens one of the package's own modules by path is found by the build's rules when it spells the file name, uses `__file__` or lists a folder in `KEPT_FOLDERS`. One that lists another folder has to be added there: `test_pack_python_modules.py` names every module that goes through `.py` files itself.

### Cyclic GC

A full (generation 2) collection stops every thread, the loop included, for as long as it takes to walk every long-lived tracked object. `kirocrew gateway` imports with GC off (`_bootstrap.prepare_gateway_imports`), and so does `python -m kiro_crew gateway` (`kiro_crew/__main__.py`), the entry the desktop app's launcher and the Windows `kirocrew.cmd` use; once the saved chats are back, or the API socket is bound in a gateway without a dashboard, the start calls `gc.freeze()` on the boot heap and turns GC back on (`slack/gateway_runtime/saved_chats_barrier.py`).

Two changes follow (`kiro_crew/gc_tuning.py`). The threshold is always applied; the freeze only with `KIROCREW_GC_WARM_FREEZE` on (off by default; `1`, `true`, `yes` or `on` turns it on):

| Change | When | Effect |
|---|---|---|
| Generation-2 threshold `10` -> `100` (`GEN2_THRESHOLD`), always | Right after GC is turned back on | A full pass needs 100 generation-1 collections instead of 10, so objects that live for seconds or minutes trigger far fewer passes over the whole heap. Only on a collector that keeps the third threshold: CPython 3.14's incremental collector ignores it, so there the change does nothing |
| One more `gc.freeze()`, with the switch on | Once the dashboard's `startup_tabs_rebuilt` is set, on a tracked background task | Later full passes skip the heap warm-up built. At most once per process: a later set of the event does not freeze again |

The cost is memory: an object alive at that freeze which later becomes part of an unreachable cycle is never collected, and finalizers on that cycle never run. Freezing once bounds it to what was alive at that moment. The API-only server (`--no-dashboard`) has no tabs to restore, so it gets the threshold change only. With the switch off, the threshold is the only change after that.

### `handle_message(slack, sessions, channel, text, thread_ts, msg_ts, user_id, approval_mode, ..., subagent_manager) -> None`
Processes a single incoming message with streaming. It stays in `slack/handler.py` as
the turn's orchestrator; the phases it runs live in the
[owners](#native-handler-composition) -- the pre-turn dispatch (`dispatch.py`), the turn
body (`turn.py`), the permission ladder (`permission_ladder.py`), the delivery and its
verdict (`delivery.py`) -- and use the `!` routing (`_route_bang_command`), the thread
context (`turn_context.py`), the Slack wire of the answer (`_AnswerStream`), the
review-mode draft and the dashboard mirror (`finalize.py`) and the voice reply
(`voice.py`):

**Session key discipline:** the handler derives two values at entry —
`reply_ts = thread_ts or msg_ts` (the bare Slack thread timestamp, used for
posting replies and as the key of thread-indexed maps: `SessionMap`'s
thread→session index and the dashboard `_slack_to_slot` map) and
`session_key = canonical_key(reply_ts)` (the namespaced `slack:<ts>` form,
used for everything session-scoped: `SessionManager` registry, conversation
log, per-thread override maps, trust set). The canonical form is stable
across all messages of a thread; the legacy bare form is folded onto the same
live session by `SessionManager._fold_key` (see session.md).

`slack.dm_single_session` (default off) splits those two for a 1:1 DM. A
message in a `D…` channel runs under `slack:<channel_id>` —
`flat_dm_session_key`, one session for the whole DM instead of one per
message — and a top-level message posts at channel root, so `post_thread_ts` is
`None` while `reply_ts` keeps its thread-index and reaction meaning. A THREADED
reply in that DM joins the same session: in a 1:1 DM a thread is a layout habit
rather than a new topic, so splitting it off would leave the branch without the
conversation it answers. Only the session merges — the reply, the `!stop` ack and
a privacy modifier's confirmation all still post where they were addressed, back
inside the thread. The session is bound to
the channel (`set_channel`) and NOT to a thread: a flat conversation has no
thread for `set_slack_link` to claim, claiming one would give the dashboard
mirror a thread to post into while the conversation itself is flat, and with
several threads the scalar `slack_thread_ts` would flip to whichever spoke last.
Routing needs no claim regardless: the flat key is DERIVED from the channel, so
it is recomputed rather than looked up. That holds
for every writer of the link, not just the turn's own self-link:
`maybe_apply_privacy_modifiers` takes a separate `link_thread` flag, which is
false in flat mode, so `!temporary` / `!incognito` register no thread while still
confirming in place. A thread already claimed by its own per-thread session — the
shape this feature replaces, e.g. from before the flag was on — is ignored so it
cannot pull the turn back out of the merged conversation; any OTHER owner (a
dashboard send-to-Slack) still wins. A Stop (`!stop` or the native Stop) typed or
pressed in a thread whose own `slack:<thread_ts>` session holds a turn — a button
click's turn runs there, outside the merged conversation — addresses that thread as
it does with the flag off (`_dm_stop_flat_key`); a rename there still resolves to
the DM's one session.
Group channels and group DMs (`mpim`) are excluded — a thread there is
a deliberate scope boundary, and an `mpim` is shared with other people. The key
keeps the two-segment `slack:<scope>` shape on purpose, so callers that treat a
Slack key as opaque or reverse-derive from it are unaffected.

One consumer needs the shape spelled out: `file_send`'s upload handler resolves
its target from the session map, and its thread-first branch requires a thread
before it will use the linked channel. A flat DM has a channel and no thread, so
that branch alone would fall through to the owner's DM — a file sent to a different
conversation than the one that asked. The handler therefore also accepts "channel, no thread" when the
session key IS that channel's key (`slack:<channel_id>`), delivering at the DM's
root. Deliberately not broader: a thread-scoped or dashboard session that merely
knows a channel keeps failing closed to the owner DM rather than broadcasting at
the root of a channel it does not own.

`_route_message` derives the same key for its busy/queue bookkeeping; keyed on
the message ts instead, a second DM would read as not-busy, skip the queue and
block inside `get_or_create` with none of the queued-message feedback. That
derivation (`_dm_single_session_enabled`) additionally requires the turn to
take the messaging-transport path, because only `handle_message_transport`
honours the flat key: with `messaging.use_transport` off, or in a review-mode
channel that `_route_message` deliberately keeps on native for its privacy
gate, the turn runs under `canonical_key(msg_ts)` and the bookkeeping keys the
same way. Both conditions live in that one helper so `!stop`, the queue check
and `message_deleted` cannot disagree.

1. Check hooks for auto-reply
2. Route a linked thread to its linked session, and apply privacy modifiers
   (`!temporary` / `!incognito`)
3. Check `status` keyword — reply with stats summary
4. Route `!` commands through `_route_bang_command` (owner-only, with
   `!dashboard` / `!stop` / `!title` open to allowed users)
5. Check keyword commands (`maybe_handle_keyword_command`: `sessions`,
   `spawn`/`bg`, `cron …`, `task run <spec>`)
6. Initialize `StatusReactionController`, set the native thread status
   (`assistant.threads.setStatus` "is working on your request"), and only when
   Slack refused it (no native status on this surface) add the 👀 ack
7. The answer message opens lazily (`_AnswerStream.ensure_started`); there is no
   "Thinking…" post
8. Acquire per-session semaphore (via `get_or_create`) to serialize concurrent messages
9. Create `Task` for lifecycle tracking
10. Stream events from provider
11. Progressive message edits (~1/sec) with cursor indicator (▍)
12. On `text_chunk` event: drop the steering ack and each line that only quotes a
    session-directive marker (`QuotedDirectiveFilter`, its held line handed on before a
    tool call, an approval prompt and the turn's end), then accumulate response text;
    the turn's first text is held while it could still be the backend's alternation
    placeholder and dropped when it is, and each prompt, a timed-out call's
    continuation included, streams through `alternation_echo.drop_echo`
    ([messaging](messaging.md), "Redaction and protocol framing")
13. On `thinking_chunk` event: accumulate thinking separately
14. On `tool_call` event: show its task card and set the thread status to "is using <tool>". The card's title is the call's purpose, or its tool name, redacted and then cut to one line (`tool_call_title.format_raw_command`: the first line, at most 80 characters on a word boundary, `…` when more followed), as the transport renderer cuts its card titles, so the elapsed time the card appends stays on the collapsed card's one visible line
15. On `permission_request` event: auto-approve or post Block Kit buttons
16. On `complete`: record success, check context usage
17. On error: record a breaker failure (trips at 5 consecutive) only when
    `runtime_death.caused_by_this_session` is true; a shared runtime's
    `AcpProcessDied` is counted on a shared-death streak instead, and at the
    threshold the handler resets the session and clears the streak
18. Finalize the status reaction in `finally` block: the 👀 ack comes down with
    nothing in its place (the reply is the done signal), or 😱 on error; release semaphore
19. Strip inline `<thinking>` tags from accumulated text
20. Final update with mrkdwn-converted response (split into multiple messages if over 3900 chars by `split_message` in `slack/format.py`)
21. Post thinking content as 💭 thread reply (if any, and `slack.show_thinking` is true)
22. Show the footer (`build_timing_footer`; in the stream's seal or as its own post, see
    "Where the timing footer lands"): the "Finished in …" context block plus any
    OPTIONS and Link to Dashboard controls. With `slack.show_timing_footer` false (read
    through `slack_cfg()` on each footer, so a change applies without a restart) the
    context block is left out, a footer still carrying a control posts with the control
    only (fallback text `Options`, or `Link to Dashboard`), and an empty footer is not
    posted. The transport renderer, `!compact` and a subagent's Slack reply follow the
    same rule. For the first answer of a 1:1 DM thread (the channel id starts with `D`
    and the message answered is the thread's root) the transport renderer calls
    `build_timing_footer` with `dm_thread_start`, which adds one line: "Reply in this
    thread to continue. A new message starts a new chat." It sits under the timing
    line, and with the timing footer off it is the whole footer

### `StatusReactionController`
The one reaction a Slack turn wears on the message it answers, defined in `slack/handler_runtime/reactions.py`; the table it reads (`_PHASE_EMOJIS`, from `slack.reactions`) is built at import in `slack/handler.py`. Both Slack turn paths (the native handler and `SlackRenderer`) use it:
- **Progress**: where `assistant.threads.setStatus` accepted the working status (`SlackClientOps.set_thread_status` returns True), that native status is the progress signal and the message gets no reaction. Elsewhere it gets the `queued` ack (👀) while the turn runs (`start(native_status=...)`).
- **Done**: `finalize()` takes the ack down and adds nothing; the reply is the done signal. There is no `done` reaction and no per-phase trail, debounce or stall reaction on Slack.
- **Error**: `finalize(error=True)` adds the `error` reaction (😱) on either surface, so a failed turn is never silent. It also upgrades a controller already finalized clean: the turn body finalizes before the reply is delivered, so a reply that then fails to post (`_SlackTurn.book_failure` on the native path, `SlackRenderer.close()` on an un-finalized turn) still shows 😱.
- The add/remove calls are serialized, so a reply faster than the ack's add still takes it down.
- `slack.reactions` accepts `queued` and `error` (either may be `null`); keys of the retired trail (`thinking`, `coding`, `browsing`, `tool`, `done`) are accepted and ignored. Other channels keep their phase ladder (`messaging/status_reactions.py`).

### LLM-Initiated Commands

The LLM executes cron and spawn operations via bash using the `kirocrew` CLI:
- `kirocrew cron add "name" "message" --every 300` — writes to crons.json, gateway auto-detects via mtime sync
- `kirocrew spawn run "task"` (subcommands `run`, `list`) — POSTs to the dashboard API on `127.0.0.1` at the port `kirocrew status` finds (`--port` overrides), gateway spawns subagent

### `handle_interaction(channel, msg_ts, action_id, user_id="", thread_ts="", slack=None, sessions=None) -> str | None`
Routes Block Kit button clicks to pending tool approvals:
- `approve_tool` action → `AcpClient.approve_tool()`, resumes streaming
- `reject_tool` action → `AcpClient.reject_tool()`, stops streaming

A click on a linked dashboard slot's prompt (`_resolve_linked_click`, which settles only
the slot and future the prompt was posted for) and a Trust click whose approval already resolved (`_grant_late_trust`) are `slack/handler_runtime/approvals.py`;
the claimed region that answers the wire is `slack/handler_runtime/permission_ladder.py`.

A linked prompt names its requester at parity with the native path, which keeps
`requester=turn.user_id` for the whole turn with skills, lessons, hooks and the thread
parent in the prompt. The requester is the shared user whose Slack message opened the
slot's running turn (`slack/turn_requester.py`, stamped by `route_linked_thread` on the
turn's task). One rule takes it away: once anyone other than the opener puts words into
the linked turn, the requester is gone for the rest of that turn (`forget_turn_requester`),
and the owner alone may answer. The places that apply it are a steer
(`dashboard/chat_delivery.py`), what the prompt build adds (queued context, a cancelled
turn's preamble, sub-agent notices, a cold-start replay, a responsive recovery transcript;
`dashboard/chat_turn/prompt_assembly.py`), a typed rejection reason
(`dashboard/chat_turn/permission_prompt.py`), a question-card answer
(`dashboard/handlers/ask_question.py`) and an answered engine form
(`dashboard/chat_turn/elicitation_prompt.py`). A queued message's turn, a dashboard, cron or wake
turn, a child's call and a code channel's own session never carry one. A posted card
re-reads the slot's live requester at the click (`live_card_requester`). The requester may Approve, Reject or
Trust; their Trust is the per-session grant the owner's click makes, with the linked card's `trust_grantable`
proof still required, and its SEL row names them as the caller.

A press that returns `None` (a refused clicker, or no approval waiting under that card)
keeps the card's buttons for the owner and tells the clicker why in one ephemeral in the
card's thread (`_handle_tool_approval` in `slack/interactions_approvals.py`): who can
answer it, Trust included (the owner, or the owner and the person whose message asked),
or it is not waiting for an answer.

### `SlackClientOps` (ABC)
Testable interface for the Slack Web API. `slack/client.py` owns the method list
(posting, updating and deleting messages, reactions, pins, `upload_file`,
`open_dm`, `views_*`, streaming, the `fetch_*` readers, `download_file`, …).

**Record of the app's own posts (`slack/sent_log.py`).** Each post Slack accepts
through `RealSlackClient` (`post_message`, `post_blocks`, `start_stream`, and
`upload_file`, whose answer carries a file id instead of a ts), or through the
relay door a Bot's channel server posts by (`channel_host/slack_relay.py`:
`chat.postMessage`, `chat.startStream`, sender
`bot:<server>`), appends one row to
`<data home>/slack-posts/posts-YYYYMMDD.jsonl` (UTC day-files, folder 0700, files
0600 through `platform_log_append.append_line`, 4 MiB per day, deleted after 30
days), off the event loop. A row is `time`, `kind`, `channel`, `ts`, `thread_ts`,
`sender` and, for an upload, `file`; never the message text. `channel` is the
conversation Slack's answer names (a post addressed to a user id records its DM),
and a message or stream row is timed by the ts Slack returned when that ts is within
an hour of the local clock (else, and for an upload, by when the answer arrived), so a
post made just before UTC midnight stays in its own day-file. The sender, capped at the
longest dashboard session key (`dashboard:` plus `MAX_SLOT_KEY_CHARS`), is the one
the caller named with `sent_log.posted_by` (the `/api/send-message` Slack leg and
the Slack `file_send` leg name the `X-Session-Key` session only when the transport
attests it, a script cron's `cron:<job id>` included, a run key recorded as its job;
an unattested key or a body field names nobody), else the cron run the post
is made in (`cron_service.claims.RUN_CLAIM`), else `slack-turn` inside a Slack
turn's `TurnScope`, else empty. A refused post, a post the Stop fence drops, an
edit, a delete and an ephemeral message write no row. Writing the row never fails
the post, and the post does not wait for it: the row is queued on the log's own
thread (at most `MAX_PENDING_WRITES`, 256, held; past that a row is dropped with a
warning, and once the backlog drains one warning gives how many were dropped), so no
await sits between Slack accepting a post and its caller getting the ts. The row is
built before a slot is taken, so a field that cannot be rendered logs a warning and
holds no slot.
`kirocrew slack-posts` lists the rows (see [cli](cli.md)),
reading through the same pinned folder descriptor the sweep uses with no-follow opens,
so a link or a folder under a day-file's name is skipped and a linked folder is an
error. The daily sweep skips an expired file it cannot delete and deletes the rest. The
reader treats the files as untrusted: it opens non-blocking and reads only a single-link
regular file, at most `MAX_FILE_BYTES` of it (naming a longer one on stderr), splits on
`\n` only, skips a line that does not parse (a too-deep one included), and keeps only
the known fields, each a string capped at the writer's length, dropping a row with no
ts and no file. It reads one day-file at a time and holds at most `MAX_LISTED_ROWS`
(100,000) rows, the newest, naming a cut on stderr, and lists them by time and then ts,
an upload after the posts of its second. A filter that matches nothing prints
`No matching Slack posts`. Every table cell goes through `safe_terminal_line`, and `--json` is
ASCII-escaped.

## Per-Channel Activation Modes

Each channel can have its own activation mode controlling when the bot responds:

| Mode | Behavior |
|------|----------|
| `always` | Process every message from allowed users |
| `mention` | Only respond when @mentioned; continue in thread replies if bot has active session |
| `observe` | Passively record all messages with deep history buffer; respond only when @mentioned (like `mention` but with richer context) |
| `off` | Ignore all messages completely — no history recorded |
| `review` | Generate a response and show the owner an ephemeral draft to approve before it is posted. Approve takes the draft from the store before posting, so a double press posts once, and puts it back when Slack answers the post with an error (`SlackApiError`), so the same buttons can retry; a dropped connection may have posted it, so the draft stays gone. Set in config only; `!channel` accepts `always\|mention\|observe\|off` |

**Defaults**: DMs (`D`-prefix) default to `always`. Group channels (`C`/`G`-prefix) default to `mention`.

**Config** (`config.json`):
```json
{
  "slack": {
    "channels": {
      "C0123ONCALL": { "activation": "always", "agent": "ops" },
      "C0456REVIEWS": { "activation": "mention", "agent": "reviewer" },
      "C0789GENERAL": { "activation": "off" }
    },
    "dm_activation": "always"
  }
}
```

**Per-channel agent override**: Each channel can specify an agent that overrides the global default. The agent is passed to `SessionManager.get_or_create()`. When the name is a Kiro Crew agent record (a `config.agents` key) and the agent the turn selected is that channel binding (including when `_hydrate_thread_overrides` restores the same name from the transcript header after a restart), both chat call sites (`transport_dispatch.handle_message_transport` and the native `handler_runtime/turn.py`) run the turn as that record, the way the dashboard and the cron path already do: `resolve_channel_crew` (`session_agent_selection.py`, imported by `slack/channel_crew`) resolves it through `resolve_agent_bindings` off the loop, and `get_or_create` receives the record's `kiro_agent` as `agent`, the record's name as `crew_agent` (the same member identity `resolve_crew_identity` already derived from the name) and the record's workspace directory, anchored by `workspace_dir_from_entry`, as `cwd`; `usable_workspace_dir_from_entry` swaps in the base workspace folder (and logs one line) when that folder is missing or on the sensitive-path list. The same holds when the selected agent is the thread's own (`!bot <name>` stores a record's name as the thread's agent, and it beats the channel's pin). A thread a dashboard session owns (not Slack-born) gets the record's `kiro_agent` and name but no `cwd` (that chat's folder is the dashboard's to set) when that chat runs the record the way the dashboard binds it (`session_agent_selection.chat_runs_bot`: its execution record is a member pick of that record, or it has no record and its transcript header's `agent_kind` is not `template`); a chat that picked something else passes its name through unchanged. A name that is not a record (a plain kiro-cli mode), a `!ta` / `!agent` thread override naming a different non-record agent, and the configured default pass through unchanged. The transcript header still receives the record's name. The context builder (`build_message(agent=...)`) receives the execution TEMPLATE, as on the dashboard: `slack/channel_crew.context_template` collapses any record name the turn selected to its `kiro_agent`, including a dashboard-linked thread whose session is not Slack-born, so a private Bot's essentials never look up a template file named after the record.

**Thread reply behavior** (`thread_follow`, in mention, review and observe mode): When the bot is @mentioned in a group channel, it responds in a thread. A later reply in a thread is admitted without an @mention when the bot has a session for the thread, a session link for it (`get_session_for_thread`), or a conversation log for it; it is then skipped if it is addressed to someone else (below). Replies in threads the bot has none of these for are ignored.

**Thread opener** (`slack/thread_opener.py`): a top-level message whose text ends with the thread icon (`:thread:` as Slack sends it, or the emoji itself; spaces and line breaks may follow) only opens a thread. `_route_message` leaves it alone right after the `msg_ts` dedup: no turn, no queue entry, no history push outside observe mode, no file download, no reaction, no reply, one log line. Every check that decides who is heard runs before it, so a sender or a channel that is refused today is refused the same way, and the `message` and `app_mention` pair of one post is left alone once.
- A message that is only the icon is an opener. A `!` command is not, with or without a leading bot mention: it runs as typed. A reply inside a thread and a message with the icon anywhere but the end run as before. An edit is not read (`message_changed` is not a person subtype), so editing the icon in or out changes nothing.
- An opener with a file is left alone too, and the file is not fetched. Attach it to a reply.
- The thread works from its first reply on. Thread-follow admits an unmentioned reply in it (`thread_opener.opened`, read by `_thread_follow_admits`), as it would had the opener been answered. A session born in the thread reads the opener from Slack as the thread's first message ("Thread parent for a new Slack-born session"). A dashboard chat the replies go to (a Channel Bot's or Channel Conductor's, a Bot joined with `!bot`) holds a conversation already and reads no thread parent, so `_route_linked_thread` seats the opener as one pending-context entry (`thread_opener.seat_opener`, source `slack-thread-opener`) for the first turn that a typed reply by the person who wrote it starts, once. The reply stays as typed. A reply that is queued or steered and a `/` command leave the opener for the next reply; an entry the chat refuses is dropped, never put into the text; a turn that ends without taking the entry does not leave it for the next one. A chat that was handed the thread's first message when it was linked (`_seed_thread_parent`) gets no second copy.
- The openers are kept in memory, the newest 1,000. After a gateway restart a reply in an opened thread needs a mention again, and a dashboard chat is not handed the opener. A single-session DM (`slack.dm_single_session`) whose session already holds turns reads no thread parent, so a reply there does not carry the opener.

**Replies addressed to someone else** (`thread_follow`, in mention, review, and observe mode): one admission rule covers every followed-thread reply that does not arrive as an @-mention. A reply whose text, after leading whitespace, starts with one or more @-mentions of other users or bots and none of this bot is addressed to them and is skipped (SEL `slack.message` denied, `thread-follow: addressed to another user`), so a reply handing the thread to someone else is not talked over. The check reads the message text after forward and Block Kit recovery: for a native forward, the note typed with it, or the first forwarded body when there is no note, never the fence framing. A reply with no leading mention is answered, including one that only names someone in passing (`please retry the deploy, cc <@U…>`), and so is a reply that starts with a mention of this bot: Slack also delivers that as a plain `message` event, which reaches this rule and is admitted by it. The bot's own user id comes from startup `auth.test` (`enterprise.validated_self_user_id()`); when it is unknown the check is skipped and the reply is answered.

**Owner commands** (`!channel`):
- `!channel` — one line naming who answers the channel (Channel Conductor, Channel Bot, channel agent or the default agent) and its activation, then the usage line
- `!channel always|mention|observe|off` — set activation mode, persisted to `config.json`
- `!channel agent <name>` — set per-channel agent override. The name is a kiro agent or a Crew Bot (a `config.agents` key, matched like `!bot`); an exact Bot key wins, and an unknown name lists both. When the saved name is a Bot key the reply adds `channel_handler.AGENT_BOT_HINT_TEXT`: each thread runs as the Bot on its own session, and `!channel agent off` then `!channel bot <name>` makes the Bot's own chat answer the whole channel. No hint for a plain agent or `off`
- `!channel agent off` — remove per-channel agent override. `!channel agent <name>` is refused while the channel has a Channel Bot or Channel Conductor
- `!channel bot <name>` / `!channel bot off` — `slack.channels.<id>.bot`, a Crew Bot key (`resolve_bot_name`; an unknown name lists the Bots). Refused in a DM, with no dashboard state (the Bot's chat lives there), beside the owner's channel agent or a Channel Conductor (an agent a shared user set is replaced, see "A shared user's `!channel agent`"), and for a Bot another channel already has. `off` also unlinks the Bot's chat from this channel's thread; it and `!channel conductor off` need no dashboard state (`_link_map`: the saved link is then cleared on the command's own session map), so a handler set earlier can always be cleared
- `!channel conductor on` / `!channel conductor off` — `conductor_thread.start(channel_wide=True)`: the same refusals and session birth as `!conductor` (owner, `slack.thread_conductor`, room, public-channel opt-in, store, dashboard), refused in a DM, beside the owner's channel agent or a Bot, and in a channel that has one; the binding carries `channel_wide`. `off`, under the channel lock, first unlinks the Conductor chat (open or closed, on both the `dashboard:` and the bare key, only a link naming this channel and the binding's anchor) and awaits `aflush`; a failed save leaves the binding live and asks the owner to retry. Only then does it remove the binding (`drop_channel_conductor`, one store commit; it refuses a row that is not `channel_wide`). A failed remove posts a fixed retry line; the error text, which can name a host path, goes to the log only. Its session key is retired, so the old Conductor's workers stay code-channel workers, and nothing goes into `revoked`, so the thread it answered last is an ordinary thread of the channel: it runs on its own session, a later Channel Bot or Channel Conductor answers it (`claim` finds no row of its own and `move_thread_binding` accepts it as a target), and `!conductor` or `!bot` there goes through. A Channel Conductor's row is never stamped ended, and every other bound thread keeps its first row (`put_thread_binding` is one way). In a Channel Conductor's thread whose chat is closed (or whose row is ended), the owner's `!channel …` still reaches `_bang_channel` (with a live slot, only when no mention leads it), so `!channel conductor off` works in the thread where a closed chat's notice was posted; an ordinary Conductor thread that is ended or closed answers `!channel` with the ended notice like any other message

**Channel handler** (`slack/channel_handler.py`). A channel with a Bot or a Channel Conductor has ONE dashboard chat for all its threads: the Bot's open member thread (`is_member_thread`, `agent == bot`), or the Conductor's bound session. `route_linked_thread` first asks `channel_handler.may_claim` (not a DM, the channel has a handler, the thread is not private (`_private`: the routed session key or the thread's own Slack key is `!temporary` or `!incognito`; a typed message that carries either modifier is not claimed either, so such a thread keeps its own session and stays off the saved chat, as for `!bot`'s join; `_changed` reads the thread's mode again directly before the link write; and a typed modifier in the thread the handler chat is linked to now is refused with `PRIVATE_TEXT` by `refuse_modifier`, not appended to that chat), and `!` commands or bare `sessions` are excluded only when command interpretation is enabled; it loads the code-channel store once, off the loop) and then, under the channel's `asyncio.Lock`, `claim` before the usual route (`_route_linked_thread`). Interaction answers also claim the thread, with command interpretation disabled and their action payload carried into the handler chat's turn. A route pinned to the channel's handler slot (`handler_slot`: the Conductor's open bound session, else the Bot's open member chat) takes the same lock and claim before starting; a route pinned to another slot or no slot keeps its own route. `claim` leaves a thread with its own route alone (an ordinary Conductor thread, live or ended, or a thread linked to another chat, including a closed chat's persisted ownership). Such a thread may have joined another Bot's own chat with `!bot <name>` before the channel had a handler: `_bang_bot` then skips `switch_refusal` for the owner's `!bot off` there (`leaves`: joined, and the joined chat is not `handler_slot`), so the thread can leave, and its next message is claimed like any other; every other `!bot`, and `!bot off` in a thread the handler chat itself answers, keeps the handler refusal. A sender the linked route would not hear (`is_allowed_user` / `is_shared_user`) moves nothing. After those, a channel in `review` activation is refused with a notice (the thread the handler chat is linked to included), because a dashboard chat publishes replies without the draft approval. Otherwise it refuses, with a fixed notice, a closed Bot chat, a closed Conductor chat, a chat whose mirror is another channel or surface, a chat busy with another thread, and, for the Conductor, anyone but the owner (ephemeral, once per user per channel, audited under `slack.channel_handler`). Else it moves the Conductor's binding (`move_thread_binding`, one store commit) and the chat's Slack link (`check_anchor_handoff`, `_link_slack_persisted` + `aflush`, so no map write runs on the loop; a muted chat is muted again before the flush, because `set_slack_link`'s rebind drops the mute; a failed save drops only the attempted link and moves the binding back, then restores the previous link and mute in memory if the binding rollback succeeded, the slot is still live and unlinked, and its previous thread in this channel has no other owner; the debounced save converges on that restoration) to the message's thread. The chat is busy while it is `running`, has a turn task not done or a queue, while a session it created (`worker_approvals.live_workers`) has any of those, or while sub-agents are attached to it (`subagents_attached_async`: running, queued or still delivering, failing closed). Nothing the dashboard does takes the channel lock, so directly before the link write, with no await between, `_changed` reads again what the awaits (the sub-agent probe, the binding save) may have let change: another chat, open or closed, now owns the thread, or the thread turned `!temporary` / `!incognito` (the binding goes back and the thread keeps that route), the handler chat started a turn (busy notice), or it was closed or linked elsewhere (a retry notice). If the binding cannot go back, the link follows it, so a Conductor's link never sits on a thread without its binding; when the thread turned private or another chat took it, the chat is unlinked and the sender told to retry instead, so that thread is never linked to the saved chat. A turn with no Slack message behind it (a worker report delivered to an idle chat, a patrol, a check-in, a dashboard message) posts in the thread answered last. A turn's Slack legs read the link once at turn start, a worker's or sub-agent's result arrives as a later turn of the chat, and no move happens while the chat is busy, so each reply lands in the thread its message came from. A successful move records the chat's previous thread in this channel and the new one in `channel_handler._answered` (memory-only, at most 1000 threads per channel, cleared by `!channel bot off` and `!channel conductor off`), and `_thread_follow_admits` counts such a thread as active while the channel still has a handler, so in `mention` activation an unmentioned reply in any thread the handler answered is followed (`thread_follow: false` still requires a mention, and a thread it never answered is still dropped); after a gateway restart only the currently linked thread counts. Because the binding's anchor always equals the chat's link, the dispatch exemption, Stop and the board treat the current thread as the Conductor thread. Channel Bot, Channel Conductor and channel-agent commands check exclusivity under the channel lock and hold it through the config write or Conductor creation. Bot assignments also hold a shared lock (the reserved `!channel bot` key in `channel_handler._locks`) through the cross-channel uniqueness check and write, so concurrent commands cannot give the same Bot to two channels. Channel Conductor creation holds the channel lock through validation and binding, so concurrent starts create only one Conductor. `!channel bot <name>` in a channel that already has a different Channel Bot is refused with `handler_refusal` ("Send `!channel bot off` first."); naming the same Bot again rewrites the same value and confirms. `!channel bot off` unlinks the Bot's persisted Slack link in this channel even if its chat is closed, and awaits `aflush` before clearing the Bot config and confirming. A failed unlink leaves the config set and asks the owner to retry.

**A shared user's `!channel agent`** (`slack/shared_channel_agent.py`): a confirmed `slack.shared_access` user may send `!channel agent <Bot>` and `!channel agent off`, and no other `!channel` word. `_route_bang_command` hands their `!channel agent ...` to `shared_channel_agent.handle`, with no deprecation notice; their other `!channel` words, and anyone else who is not the owner, get one line that says what a shared user may type (`OTHER_WORD_TEXT`).
- Only a Crew Bot is taken, by the two lookups `!bot` uses (`resolve_bot_name`, then `resolve_channel_crew`). A kiro agent that is no Bot is refused.
- They may set a Bot on a channel with no agent, and replace or clear an agent a shared user set. An agent the owner set is the owner's to change. The record is the channel's `shared_agent` key: `shared_channel_agent.save` writes it with `agent` in one locked write, and refuses (`ChannelAgentOwned`) when the `agent` on disk does not carry it. A write refused after it landed is taken back by the same function (`undo_of`), which saves only while the channel still holds that write, so the owner's set or clear in between stays. Every other agent write (the owner's `!channel agent`, the channels modal) removes it. A mark that names another agent is stale: `ChannelConfig.from_dict` ignores it, and every locked raw edit of `config.json` deletes it (`drop_stale_shared_agents` in `update_config_locked`). A gateway that reads a stale mark at start or when the watcher reloads `slack.channels` deletes it from `config.json` with a locked write (`retire_stale_marks`), so an `agent` changed on the dashboard, with `kirocrew config set` or by hand is the owner's, also when it is later set back. A raw write of the same value changes nothing in the file and so leaves the mark: the owner takes a shared user's agent over with `!channel agent <name>` or by emptying `shared_agent`.
- Refused, `off` included, in a channel with a Channel Bot or Channel Conductor (`channel_handler.handler_refusal`, `CHANNEL_HANDLER_TEXT`): that channel takes no agent beside its handler. `handle` runs under the channel's handler lock (`channel_handler.lock`), which the owner's `!channel agent`, `!channel bot` and `!channel conductor` hold through their check and write, so a shared write and an owner's command never both land. The other way round the owner's later change wins, as with `!channel agent`: `!channel bot <name>` clears a shared user's agent and its mark in the write that sets the Bot, and `!channel conductor on` clears them once the Conductor has started (`channel_handler._pinned`); the owner's own agent still has to be cleared first.
- Refused in a DM with the bot (a group DM is a channel here, as `channel_pinned_agent` reads it), in a code channel (bound, quarantined, or a store that cannot be read), and, for a set, in a channel where a dashboard chat owns a thread, its tab open (a linked slot) or closed (a `dashboard:` session the gateway can still resume whose Slack link is in this channel and still owns its thread, `get_session_for_thread`): a channel with an agent is served only by it, so the chat could stop getting that thread's messages. The chat is looked for before the write and again once the new agent is in force, with no await after the reload, so a chat linked while the write waited takes the write back. `off` is not refused there, since a channel with no agent serves every chat.
- An agent in `config.local.json` is the owner's: the command reads the merged config before the write and after it, and takes the write back when the channel's agent in force is not the one it saved.
- What a set changes for other people: every new thread in the channel, the owner's included, runs as that Bot, with its template, workspace and memory, including the tools that template runs without a prompt. Approvals do not change: a Slack turn still reads the gateway's approval mode, YOLO and the thread's Trust, never the Bot's `approval_mode`. The reply says so in the channel, naming the Bot by `channel_crew.bot_label` (the Bots page's name) next to the key the setting holds.
- It writes `agent` and `shared_agent` only. Every set, clear and refusal is a `slack.channel_agent` audit row with the sender's id.

**Implementation**: `events.py:_route_message()` checks `orch._cfg.channel_config(channel)` before dispatching. The `@mention` prefix is stripped from text before sending to the LLM. `_persist_channel_config()` (`slack/handler_runtime/inbound.py`, re-exported by `slack/handler.py`) writes to `config.json` atomically via tmp+rename. When it or `_set_default_agent()` cannot read or write the file, the chat gets a fixed line that points to the gateway log, where the error goes; a refused value or a wrong-shaped entry keeps its own text.

## Tracking Channel Monitoring

### Slack Commands

#### Slash Command (`events_slash.py`)

Command name configurable via `slack.command` in config (default: `kirocrew`).
`_handle_slash` sets the command's `trigger_id` and room (`(channel, team)`) in
`slack/slash_context.py`'s context variables just before it spawns the handler, whose
task copies them, so two commands handled at once never read each other's.

| Command | Handler | Purpose |
|---------|---------|---------|
| `/<command> #channel` | `_handle_slash` | Tracking-channel prompt (Track/Ignore) to owner |
| `/<command> sessions [all\|ended]` | `_handle_slash` | List the last `slack.sessions_limit` recent sessions as task cards; each card's Resume button (`mc_session_resume_<key>`) resumes it in the current thread |
| `/<command> dashboard` | `_handle_slash` | Generate presigned dashboard link (DM'd to user) |
| `/<command> restart` | `_handle_restart` | Restart the gateway (owner-only; refuses `reason=removal_in_progress` or `reason=cutover_in_progress` while a removal lease is live or a cutover holds the live target, and otherwise holds `restart_pending` through its teardown, given back only if the teardown raises; see [app-kit-platform](app-kit-platform.md) § 52). SEL-audited (approved/denied). How it ends depends on who starts the process again. **Not launched by the generated service definition** (`launched_as_managed_service()` is false): `slack/restart_in_place.py` starts the in-place restart `POST /api/restart` starts (`_start_gateway_restart`, forced), so the gateway re-execs and keeps its pid whether or not anything supervises it; a refusal, before or after that task starts, is answered in Slack, and before the dashboard state exists the command is refused with `reason=not_ready`. With an unreadable policy file both kinds are refused with `reason=restart_policy_unusable` and nothing is closed. `INVOCATION_ID` and `KIROCREW_POD` are not read: every descendant of a unit or pod inherits them, so they do not prove that anything relaunches this process. **Launched by it:** best-effort `save_all_slots_to_history`, the cron service's stop (`stop_cron_before_restart`, see [learn-cron-dashboard](learn-cron-dashboard.md#gateway-restart)), `close_all` + `sel.flush` (the save and the flush bounded by `wait_for`, the cron stop by its own bound, `close_all` by `close_sessions_for_restart`'s 5 s owned-task wait), then `platform_compat.hard_exit(1)` (cancels any apply in flight, then `os._exit(1)`) so the supervisor respawns |

#### Owner-Only `!` Commands (`handler.py`)

Only the owner may use the bot over Slack. Restricted to `KIROCREW_OWNER_ID`.
With `slack.shared_access` on, a listed person Slack confirms may also drive
work as the owner, but of these commands only `!stop`, `!title` and `!compact`;
the rest stay the owner's (`docs/request-for-change/rfc-slack-shared-access.md`).
Processed before keyword commands. Each `!` command is one coroutine in
`slack/handler_runtime/commands.py` (`_bang_<name>`), dispatched by
`_handle_slash_command`; the sender gate in front of it is `_route_bang_command`,
which `_dispatch_before_turn` (`handler_runtime/dispatch.py`) calls on the native
path and `handle_message_transport` (`slack/transport_dispatch.py`) calls on the
default transport path, so both paths answer the same commands with the same gate.

| Command | Purpose |
|---------|---------|
| `!yolo on/off/renew/status` | Toggle, renew or report global auto-approve for all tool calls |
| `!agent <name>` / `!agent off` | Switch kiro-cli agent globally (all new sessions) |
| `!ta <name>` / `!ta off` | Switch agent for current thread only |
| `!bot [<name>\|off]` | Any allowed user, a confirmed `slack.shared_access` user included. No name lists the Crew Bots and the thread's current one: `bots_text` prints each `config.agents` key with its `agent_files.member_label` (the first crewmate, key `mate`, reads "Bot" while it has no display name) and leaves out the reserved `default` record, as do the `Unknown Bot` refusals, `/kirocrew bot`, `!channel bot` and both `!channel agent` refusals; a name (key, or key or display name in any case, else that label; `default` still resolves) stores that key as the thread's agent through `_bang_thread_agent(bot=...)` (the `!ta` pin, metadata write and session removal), so the next turn runs as the record. Every reply that names one Bot ("now runs as", "already talks to", "talks to ... in its own chat", "left Bot ...'s chat", the list's "This thread runs as Bot" head, `bot_chat`'s "chat is already talking to" and "Could not save joining") names it by `channel_crew.bot_label`, the same `member_label` the list and the Bots page use, with no key beside it: none of them asks for the name back, and the label itself resolves. First, `slack/bot_chat.join_bot_chat` looks for the Bot's open member thread on the dashboard (`is_member_thread`, as Discord's `!bot` binds): when the sender is the owner, one is open, the channel is neither pinned nor on `review` activation, the thread keys its own session (a flat DM under `slack.dm_single_session` does not) and is not `!temporary` or `!incognito`, and the chat holds no other Slack thread or channel link, it calls `DashboardState.link_slack`, so `route_linked_thread` runs or queues each later message on that chat and its replies mirror back; a chat linked elsewhere refuses, and with none open the per-thread path below runs. A joined thread leaves only with `!bot off`, the owner's only (anyone else is answered "Owner-only command" and audited): another Bot's name, known or not, is refused and the thread stays joined. `!bot off` there first carries a `!temporary` or `!incognito` mode of the chat's session to the thread's own Slack key (`bot_chat.preserve_privacy`; a refused mode keeps the thread joined), then calls `leave_bot_chat`, which clears the link the way the dashboard's Slack unlink does, audits `bot_chat_leave` and ends the command: none of the per-thread `off` path below runs (when the thread's own key still has a per-thread Bot, the notice names it). Before the switch, `channel_crew.bind_bot_memory` publishes a named-store Bot's execution record through the dashboard's `pin_private_agent_store` and `_record_explicit_agent_selection`, so `session_store_for_turn` reads the Bot's store (its refusals show: thread with history, thread bound to another Bot, `!bot off` on a bound thread; `channel_crew.memory_binding_refusal` applies the same store rule to `!ta <name>`, `!ta off` and `/agent <name>`, from the durable record, so it holds after a restart); `_read_thread_overrides` keeps the Bot's name over the record's template on a Slack-born thread. Refused on a thread that is not Slack-born. `/kirocrew bot [<name>]` only lists: Slack runs no slash command in a thread and its payload names none |
| `!conductor [<goal>]` | The owner (`is_owner`) or a confirmed `slack.shared_access` user (`opener_for`), inert while `binding.thread_conductor_on` is off. `slack/conductor_thread.start` turns the thread into a Conductor thread, one way: refused outside a thread, in a code channel, in a Conductor thread, a thread linked to a dashboard chat or running a Bot (`switch_refusal`, the one Bot-versus-Conductor rule `!bot` asks too), a group DM, a channel shared with another organisation (Slack Connect; a share only inside the Enterprise org does not count) or unread, and a public channel unless `slack.thread_conductor_public_channels`; otherwise `create_bound_session` opens the conductor (`crew_mode_agent`) filed under `Conductor threads/<title>`, `put_thread_binding` binds the thread with its room and `team_id`, the thread so far is queued as fenced context (`routing._seed_context`), the starter is recorded as author (`note_thread_conductor_start`) and the goal is routed as the starter's message. A shared user who starts one is stored as the binding's `opener`; their goal is refused (`GOAL_OWNER_ONLY_TEXT`) when `shared_command_refused` holds (a leading `/`, a privacy modifier), since the goal is routed with commands on, and they may `!stop` the thread like the owner (`thread_stop_gate.decide` admits the binding's `opener` while `opener_admitted` holds; another shared user's Stop stops nothing). In a Conductor thread `route_linked_thread` asks `conductor_thread.gate_message` first: anyone but the owner and a confirmed shared user (`opener_admitted`, which admits every shared user in a Conductor thread and none in a Channel Conductor's, asked live, so a removed shared user is cut off; a quarantined or revoked thread still refuses them) is dropped, audited and told once (ephemeral); a shared user's message runs as their own turn (`note_channel_sender`, `note_turn_requester`), under the approval mode the owner set for the thread, so with Trust on it runs without asking; an ended thread, or one with no live slot, answers a fixed notice and runs nothing (a Channel Conductor's thread passes the owner's `!channel` command on, see `!channel conductor`); `!conductor`, `!bot`, `!ta`, `!agent`, `/agent` and `!link-to-dashboard` are answered, never run. `_NATIVE_BANG_COMMANDS` holds `!bot` and `!conductor` (`THREAD_SWITCH_COMMANDS`) plus `!trust`, so they reach their handlers from any linked thread. `switch_slot_agent` refuses the conductor's chat (`conductor_thread_agent_locked`). `/kirocrew conductor <goal>` checks the same, asks the edition message gate (`message_gate.turn_admitted`; a refusal posts nothing and the gate owns the reply), posts a `Conductor: <goal>` parent where it was typed (ephemeral refusal when it cannot; a `conductor_thread.refusal` one is audited `denied` under `slack.conductor_thread`, as `start` audits its own) and starts under it. With **Always use conductor mode** on (`slack.conductor_mode` a real `true` where conductor mode is offered, `features.conductor_threads_on`; the earlier `slack.code_channel_defaults.conductor_mode` never counts), `conductor_thread.start_by_default` makes the same start for the first message of a new thread, with that message as the goal: both message paths ask it below the `!` and keyword commands, right before a turn would open (`_dispatch_before_turn`, for a typed and unpinned message only; `handle_message_transport`). It starts nothing, silently and with no audit row, so the message opens its normal chat, when `thread_conductor_on` is off, the sender is neither the owner nor a confirmed shared user, `config.local.json` cannot be read, `conductor_thread.refusal` refuses the thread, the message carries a file that is not a picture (`linked_thread_images.carries_other_files`: a linked chat's background turn keeps only pictures, and the handler deletes the other temp files when it returns), or the thread is not new: it runs on another session (a flat DM, a dashboard chat's thread), has a thread agent or a privacy mode, sits in a channel with `slack.channels.<id>.agent` or in review mode, or has a session link or a conversation log |
| `!trust [on\|off\|status]` | The owner, or a confirmed `slack.shared_access` user. For the owner, `slack/thread_trust.handle` puts this Slack-run thread's session on Trust through the in-memory `messaging.session_trust` grant only (no approval-policy or slot write), takes it off, or reports it. `off` leaves a channel-born dashboard tab on the same session unchanged and reports a tab still on Trust. Refused in a Code channel or Conductor thread (one line: `/kirocrew approval trust` for a code channel, the conductor's dashboard chat for a Conductor thread) and in a thread run by another session (a dashboard chat or cron). For a shared user (`_own_turns`) the grant is per sender: `session_trust.add_trusted_sender(session_key, sender, agent)` after the same two policy gates, audited `slack.thread_trust` with the shared user as caller. Both turn drivers read it for a shared user's turn through `thread_trust.sender_trusted`, so only that sender's own turns stop asking: the owner's turns, another shared user's turns and sub-agents are not covered (a call with a `sub_session_id` or `native_child_call`, or from a backend without `child_calls_marked`, is never answered by it; the transport driver asks through `TurnDriver(auto_approve_sender=...)`, which takes the event), and no approval policy is written. It is bound to the session as it runs when the grant is made (`thread_trust.session_binding`: the provider object the session registry holds for the key, held weakly, and that session's recorded agent), so it needs a running session ("Nothing is running here yet" otherwise) and each read compares the binding again: a session that was replaced for any reason (`!ta`, `!bot`, `/agent`, a dashboard switch, a reset, an idle close, a compaction that had to restart it) reads a binding equal to no earlier one, and no write to a thread's, a channel's or the default agent can bring a grant back. The rule is that a sender's grant never lives longer than the owner's own `!trust` would in the same thread. A compaction in place, a cleared conversation, a fresh conversation on the live process (Edit & Resend) and a model or effort change keep the session, its provider and its agent, and none changes who sends or which agent runs: the owner's session grant holds across each, so the sender's does too. A harness that switches the session's agent in place ends it on that event (`thread_trust.end_grants_on_turn_event` in the native turn loop, `TurnDriver._end_sender_grants`). It also ends when the thread joins a Bot's chat (`joined_bot_chat`), when the person is not listed (`shared_access.still_confirmed` at each read; `drop_unlisted_senders` from `_on_slack_config_change` with each applied Slack config), with every clear of session Trust (a `permission_mode` deny, YOLO off, a restart) and with the owner's `!trust off` in the thread. The same refusals apply before a grant; a shared user's `off` and `status` still reach a grant they hold in a refused thread |
| `/agent <name>` | Same switch as `!ta <name>`, owner-only, routed by `_route_bang_command` before the `!` gate. In a thread linked to a dashboard chat it reaches that chat's runner instead, which switches the chat's agent and answers in the thread too, unless replies to it are paused |
| `!voice …` | Voice reply on/off, `global [on\|off]`, <name> and engine/speed/pitch controls; not deprecated (`_BANG_TO_SLASH` maps it to None) |
| `!project <path>` / `!project off` | Thread-scoped agent-discovery directory |
| `!channel always\|mention\|observe\|off` / `!channel agent <name>` / `!channel bot <name\|off>` / `!channel conductor on\|off` | Per-channel activation mode, agent, Channel Bot and Channel Conductor (`slack/channel_handler.py`). Owner-only, except that a confirmed `slack.shared_access` user may send `!channel agent <Bot>\|off` within the bounds under "A shared user's `!channel agent`" |
| `!link-to-dashboard` | Import the Slack thread into the dashboard |
| `!restart` | Restart the gateway. Bang alias intercepted in `events.py` before the LLM session; delegates to `/kirocrew restart` (`_handle_restart`) so the owner check and the choice between exit and re-exec stay a single source of truth (`handler.py:_BANG_TO_SLASH`). Typed after the bot's own mention (`@Bot !restart`) it is intercepted whichever copy of the mention Slack delivers first, read through `_past_own_mention` as `!stop` is |

#### Allowed-User `!` Commands (`slack/handler_runtime/commands.py`)

Available to any allowed user (in practice the owner, since multi-user access is
disabled).

| Command | Purpose |
|---------|---------|
| `!dashboard [duration]` | Get a presigned dashboard link (DM'd to you) — **deprecated, use `/kirocrew dashboard`** |
| `!title` | Set or generate the Slack thread title. An open dashboard tab of the thread, or of the dashboard chat the thread was sent to, is renamed too, through `rename_channel_title_live` as Slack's own thread rename does; the direct transcript-only write runs only when no tab was renamed. A private (incognito or temporary) thread or sent chat gets neither write: the sent chat's mode is read with `session_is_restricted`, as Telegram's `/title` does |
| `!jobs [stop <id>\|stop all]` | `slack/thread_jobs.handle` lists the thread's KAS background jobs (running first; every running job, and at most `LIST_MAX` ended ones), or stops one or all through `background_settle.stop_running(only=...)`, which sends `_kiro/job/cancel`; a stop the engine refuses is said apart from one it did not answer in time. The router admits exactly `!stop`'s senders: the owner, an allowed user, and a shared user unless `shared_user_refused_for_session` refuses the session. A thread linked to a dashboard chat is pointed at that chat's Background tasks panel; a session that started with jobs off says it has none. Each description passes the credential and link redactors and Slack escaping. Sent while a turn holds the thread's session (a router task on the key, or the session held), it is answered at once instead of queued behind that turn (`events_queue.answer_jobs_now`), through the same router and sender gate, and the turn keeps running; the dequeue paths' channels policy check is read again before its hook probe and admission, and a refusal drops it, unrun and unqueued; one sent with `!queue`, one with a privacy modifier and one a message hook answers still queue, and one whose command raises is logged and not queued again. It passes the same routed-message admission as a dequeued message first (`admit_inbound_callback`), so it counts as user input for the restart gate; one refused while an update holds admission is not run and queues as before, so the dequeue path's own admission decides whether it is spooled. Audited as a `!jobs` command invocation |
| `!stop` | Force-halt the active agent execution in the current thread. Sends cooperative `session/cancel`; falls back to hard kill if not acked within `agent.soft_stop_budget_secs`. Posts ephemeral Block Kit stopping message with Kill Now button. If no execution is running, replies "Nothing running." Typed after the bot's own mention (`@Bot !stop`) it stops the same way whichever copy of the mention Slack delivers first: the plain `message` copy keeps the leading `<@BOTID>`, and `_past_own_mention` reads past it when the bot alone is mentioned there. |

#### Keyword Commands (`handler_runtime/dispatch.py`)

Available to all allowed users.

| Command | Handler | Purpose |
|---------|---------|---------|
| `status` | `_dispatch_before_turn` | Runtime stats summary |
| `sessions` | `maybe_handle_keyword_command` | In a 1:1 DM, same as the `sessions` slash command; anywhere else one line that points to the DM, and no list |
| `spawn <task>` / `bg <task>` | `_handle_spawn_command` | Run subagent (blocking / async) |
| `spawn list` / `spawn status` | `_handle_spawn_command` | List active subagents |
| `cron list` / `cron remove <id>` / `cron pause <id>` / `cron resume <id>` | `_handle_cron_command` | Manage cron jobs |
| `task run <spec>` (alias `project run <spec>`) | `_handle_run_command` | Start autonomous task runner |

### Channel Monitoring
- Config: `config.json → slack.tracking_channels` — list of channel IDs to watch
- A user joining a monitored channel prompts nothing: multi-user access is disabled, so there is no allowlist prompt to send. The manifest does not subscribe to `member_joined_channel`; an older app that still sends it reaches a handler that returns
- A tracked private channel needs `groups:history` and `message.groups`, which the default manifest offers on commented lines
- If `tracking_channels` is empty, no monitoring occurs
- The owner's allowlist and tracking controls (the approve and deny buttons, the remove buttons, the channels modal's add and remove) go through `_save_then_apply` (`slack/interactions_settings.py`): an add reaches the running set only after `config.json` saved it; a remove applies at once and again after its own save. Until a remove's save returns, its id is in `handler._removes_in_flight`: `is_tracked_channel` refuses it whatever puts it back in the set (a config reload, the modal, a select), and an add whose save returns meanwhile leaves it out, because saves run one at a time in click order, so that add was clicked before the remove. One gap is left: a config reload that read the file before the remove's save can put a channel back for that one reload cycle, until the cycle that the write removing it from the file wakes. A refused save (a wrong-shaped entry, an unreadable config, a disk error) replaces the success text with what is in force (a refused Keep still tracks or allows the id; a refused deny or Ignore leaves it off), that it was not saved, and why, and records no SEL event
- Tracked channels are capability-probed (`slack/scope_probe.py`, one `conversations.history` call with `limit=1`) after the socket connects at startup or on a reconnect, and whenever a channel is added to tracking. A `missing_scope`/`channel_not_found` result logs a warning and pushes a dashboard notification that the bot cannot read channel history. With the default private-channel permissions, @mentions still arrive, but messages and thread replies without one do not. The `missing_scope` advice offers adding `groups:history` and `message.groups` and reinstalling if the bot should read the whole private channel. The `channel_not_found` advice says to check the channel ID and invite the bot; nothing arrives from a channel the bot has not joined. Deferred (`asyncio.create_task`), best-effort: transient network errors report nothing
- `/<command> #channel` adds a tracking channel via owner approval
- The dashboard's **Settings → Messaging Channels → Slack → Tracked channels** editor (`SlackPanel.tsx`) lists `GET /api/slack/config`'s `tracking_channels` (IDs only) and saves the edit, not the whole list: `PUT` takes `tracking_channels_add` (public or private channel IDs, `TRACKED_CHANNEL_ID_RE`) and `tracking_channels_remove` (stored IDs verbatim, so a hand-written entry can be dropped too). `slack/tracked_channels.apply_tracking_edit` applies it to the section re-read inside the config lock, so a channel added in the channels modal meanwhile stays and a kept entry keeps its activation and agent; a new entry is `{"channel_id": ...}` (default `mention`). A list pinned in `config.local.json`, or an unreadable `config.local.json`, refuses the edit with 409, as does a stored `tracking_channels` that is not a list
- Every untracked-channel refusal (send, update, pin, react, history read) is `tracked_channels.untracked_channel_error`: it names both owner-only routes (the Settings editor and `/<command> channels`) and says no restart is needed
- An agent reads a tracked channel's recent messages, or one thread's, with the `read_slack_history` MCP tool (`POST /api/slack-history`, `RealSlackClient.fetch_history`). A channel that is untracked, that the inbound gate's channels policy refuses, or whose home workspace the origin gate (`slack.allowed_enterprise_ids`) does not admit is refused, as is a caller whose own `channels` governance scope leaves out `slack`; the home workspace is looked up again on every read until it resolves, so one failed lookup does not refuse every later read. Bot posts are dropped before the limit applies, `oldest` keeps only later messages (a thread's parent included), and text comes back only for the owner's messages: anyone else's is listed with `admitted: false` and no text, so the read admits no sender the inbound gate refuses

## File Attachment Processing

Slack `file_share` messages are processed in `_route_message()` after dedup + auth. A file shared in a Slack Connect conversation arrives as its id and `"file_access": "check_file_info"` alone, so before the voice and file passes `resolve_file_references` (`slack/files.py`) replaces each such entry with the file's own entry from `SlackClientOps.file_info()` (`files.info`), for at most the per-message attachment cap; a reference Slack will not describe stays as it came and the ingest reports it as a file with no download URL. The classes (from `messaging.attachments`) are handled in order:

### Voice / Audio (`kiro_crew/transcribe.py`)
- **Mimetypes**: `audio/*`, `video/webm`
- **Flow**: Download via `SlackClientOps.download_file()` → `transcribe.transcribe_audio()` → transcription text prepended as `[Voice memo transcription]...[End of transcription]`
- **Config**: Enabled by default (`stt.enabled = true`). `stt.provider` decides where recognition runs, and the default `local` runs it in this process on a resident whisper.cpp model, so a memo costs one model download (`stt.model`, `base` by default) and nothing after that. A stored retired provider degrades to `local`; there is no binary to put on `PATH`. Availability per provider comes from `transcribe.availability_detail()`, which distinguishes a missing `voice` extra from a platform with no prebuilt recognizer and from a macOS too old for the `apple` provider, because those need different fixes. The pinned audio-only FFmpeg executable decodes the memo's ogg/Opus or webm internally and is bundled in desktop releases; users do not install system FFmpeg. Setup: [configuration](../../../src/kiro_crew/docs/configuration.md) § Speech-to-text.
- **Provider-independent guards**: `transcribe_audio` refuses a sensitive `audio_path` and redacts every provider's output before returning, both before/after dispatch rather than inside a branch, so a provider cannot be added that skips either. See [stt-streaming](stt-streaming.md).
- **Security**: Transcription output run through `redact_credentials()` + `redact_exfiltration_urls()` before injection. Audio file suffix sanitized to alphanumeric only. `_transcribe_files` records a `slack.download_file` and a transcription SEL entry per memo.

### Images (`files.py`)
- **Mimetypes**: `image/png`, `image/jpeg`, `image/gif`, `image/webp`, `image/bmp` (aligned with `AcpClient._send_prompt()` regex)
- **Size limit**: 10 MB (checked from Slack metadata before download and actual bytes after download)
- **Flow**: Download to temp file → inject local path into message text → `_send_prompt()` detects path, base64-encodes, sends as `{"type": "image"}` content block to kiro-cli
- **Temp lifecycle**: Caller (`_route_message`) owns cleanup. Done callback on `handle_message` task cleans up after `_send_prompt()` reads the file. Early-return paths and `create_task` failures also clean up. Queued messages carry their paths in the entry's `image_temp_paths` kwargs; `_dispatch_queued` unlinks after the turn consumes them, and the queue-discard paths — `cancel_queued`, `clear_queue`, `dequeue`'s cancelled-skip, and the `_pending_queue` drops in `_handle_message_deleted` and the `!stop` handler — unlink via `session.unlink_queued_temp_paths()` so entries that never dispatch don't leak files. Known gap: session-teardown paths (restart/remove/destroy/idle sweep) drop `session.queue` without unlinking.
- **Non-inlineable images** (`image/svg+xml`, `image/tiff`, etc.) use the opaque-file path below; they are never injected as ACP image blocks

### Documents (`messaging/attachments.py`)
- **Formats**: documents `doc_parser.is_parseable_document` accepts (PDF, DOCX, …)
- **Size limit**: 20 MiB (`max_document_bytes`)
- **Flow**: text extracted by `doc_parser.extract_text` in a worker thread, then handled as text below

### Text / Code Files (`files.py`)
- **Mimetypes**: `text/*`, `application/json`, `application/xml`, `application/javascript`
- **Size limit**: 512 KB download cap, 50 KB injection cap (a cut ends with `[… truncated: N of M characters of text shown]`)
- **Flow**: Download to temp → read as UTF-16 when it starts with a UTF-16 LE or BE byte-order mark, else as UTF-8, with `errors="replace"` → redact credentials/URLs → inject as `[File: name]\ncontent\n[End of file]`; a cut file's (or document's) whole redacted text goes into a new temporary `.txt` returned among the attachment paths, named by a `[Its whole text is in <path> until this turn ends]` line
- **Temp lifecycle**: the download is always deleted in the `finally` block (its content is read into memory); a cut file's `.txt` copy follows the opaque-file lifecycle below

### Opaque Files
- **Mimetypes**: `video/*` and every format not handled as inlineable image, text/code, document, or audio; this includes ZIP, binary payloads, SVG, and TIFF
- **Size limit**: 50 MB per file, checked against Slack metadata before download and authoritative bytes after download
- **Flow**: Stream authenticated bytes to a randomized `tempfile.mkstemp()` path → inject the bare local path plus `[Attached file: name]` metadata (original mimetype and actual byte count) → expose the complete file to agent tools
- **Integrity and lifecycle**: Bytes are not transformed. The current or queued turn owns the path and unlinks it after the agent turn completes, or when a queued entry is discarded; early-return and task-creation failures also clean it up
- **Passive by default**: Opaque content is never automatically parsed, extracted, or executed. An inlineable image suffix (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.bmp`) is stripped from the temporary path, because the ACP encoder types a path by suffix alone — otherwise a file named `photo.png` but declared `application/octet-stream` would be inlined as an image without passing content-signature validation. Agent tool access remains subject to normal permissions and hooks
- SEL audit logs successful downloads, pre/post-limit skips, and failures

### Safety Controls
- Type-specific size limits are checked from Slack metadata *before* download and against actual bytes *after* download
- Filetype suffix sanitized to alphanumeric only (prevents path traversal)
- `tempfile.mkstemp()` for all downloads — never uses original Slack filename
- `redact_credentials()` + `redact_exfiltration_urls()` on all text content
- SEL audit on every download, skip, and error

## Streaming UX

- Response streams in real-time via progressive Slack message edits
- Edit throttled to ~1/sec to avoid Slack rate limits (Tier 3: ~50 req/min)
- Cursor indicator (▍) shown during streaming, removed on completion
- **Refined tool titles** (transport renderer, `slack/renderer.py`, the default path) — on a backend whose capabilities say `refines_tool_call_titles` (claude), the driver's `TOOL_TITLE` event renames the open card of the call it names in place (`SlackRenderer.on_tool_title`: the same `task_id`, no new card), so a call first announced as `Read` or `Terminal` names the file it reads or the command it runs (or the backend's own description of it) once its input has streamed. A card titled with its call's purpose keeps the purpose and a card already closed keeps its title. The step's details keep the title the call opened with (Slack adds details sent for a step, never replaces them), and so does the thread's `is using …` status line. The native path (`slack/handler_runtime/turn.py`, review-mode channels and `messaging.use_transport=false`) reads `tool_call_update` on the same capability and hands it to `_AnswerStream.on_tool_title`, which renames the open card of the call it last showed in place with the update's title (as it titles a call: no `Running:` lead, redacted), under the same rules; without a stream (review mode, a demoted stream) it rewrites that call's `🫆` line instead, while the line still ends the answer; that line is part of the reply text, so the review draft and the stored turn carry the refined title.
- Tool calls shown inline as 🔧 _tool name_
- **Per-call tool outcome cards** (transport renderer, `slack/renderer.py`, the default path) — each tool call's task card is finalized against the call's own terminal outcome from the driver's `TOOL_RESULT` event (`SlackRenderer.on_tool_result`): every card closes `complete`, and a `failed` / `cancelled` / `canceled` / `refused` call adds the exact outcome to the card's details, so a declined or cancelled call reads as itself rather than being relabelled a failure. No tool-call card is ever sent as `error`: under `task_display_mode: "plan"` Slack titles the whole plan "Something went wrong" (red) when one task is `error`, on a turn that keeps running. A result that lands after its card closed (out-of-order parallel tool use) re-emits that card's `task_id` with the outcome in its details, so a late failure is not lost. A call whose transport sent no result event keeps the ✓ card, so behaviour is unchanged wherever no outcome was reported. This applies to the transport path only; the native path (`slack/handler_runtime/stream.py`, review-mode channels and `messaging.use_transport=false`) marks every card `complete`, and a rejected call's card carries `rejected` in its details. The decision is recorded in `docs/decisions/2026-11-24-a-failed-tool-call-card-closes-done-and-names-its-outcome.md`.
- **Plan header count** (transport renderer, `slack/renderer.py`, the default path) — the renderer counts the tool-call cards that close on the current message (`SlackRenderer._plan_calls`, recorded once the closing card is sent, so a card the age renewal moved counts on the new message and a card no message took -- a result that lands after a `wait` stopped the stream -- is not counted; a step the renewal closes as "continues below" is not a call outcome and is not counted, so the count can be short of the cards shown). Right before that message's stream stops (`_rotate_stream`, the `wait` finalize, `on_done`'s `seal_stream`), if one of those calls ended with an outcome other than `completed`, the plan is titled "`<s> of <n> tool calls succeeded`" ("tool call" when `n` is 1) with one `plan_update` chunk (`SlackClient.set_plan_title`), and the count starts again for the next message. A call with no result event counts as succeeded, as its card shows. A message whose calls all succeeded, the chat.update fallback (no stream) and a turn that ends before `on_done` send no title. A rotation after a refused text append still sends it, which Slack refuses once the stream has ended. Not on the native path (no `TOOL_RESULT`), the dashboard mirror (every card closes `complete`) or the code-channel board. The decision is recorded in `docs/decisions/2026-11-29-a-slack-reply-with-a-call-that-did-not-succeed-heads-its-plan-with-the-count.md`.
- **Thinking/reasoning content** filtered from the main response — accumulated separately and posted as a `*Thinking*` thread reply ABOVE the answer: its ts is earlier than the answer's first message. On the transport path (`slack/renderer_thinking.py`) the reply is reserved before the answer's message opens (the first tool call, a flat reply's first text, or the end of the turn), in a thread as a `*Thinking…*` placeholder when no reasoning came yet, and filled in place at the end of the turn with all the reasoning, including reasoning that arrived after a tool call or after the first answer chunk. A placeholder no reasoning came for is deleted, also by `close()` when the turn ends early, and so is one a native Stop left unfillable (the client's turn fence drops the stopped turn's edits). A flat reply gets no placeholder (each of its posts notifies), so reasoning that starts after its answer opened is not shown. Reasoning that outgrows the reserved messages once the answer is open is cut there with a note; nothing of it is posted below the answer. A refused Thinking post is not retried within the turn. Inline `<thinking>` / `</thinking>` tags are also stripped as a safety net, by the shared `messaging/markup.strip_thinking_tags` on both paths, so a tag pair the reply shows in a fenced block or inline code stays. The native path's live stream appends a send about once a second and cannot take one back, so it reads each send in the answer's whole text since the last `wait` (`strip_thinking_after`): a fence or inline code an earlier send opened still makes a tag code, a fence an earlier send opened closes where it closes, and a block an earlier send opened is cut only where a send holds a pair of it whole, as before, and the text after it is read as if it were gone. Its final copy reads the whole reply. The thread reply is suppressed when `slack.show_thinking` is `false` (default `true`); a channel's `slack.channels.<id>.show_thinking`, when it is `true` or `false`, wins over it in that channel (`KiroCrewConfig.slack_show_thinking`, read per message by `_route_message`, `_dispatch_queued` and the native turn; a value that is not a boolean reads as unset).
- **Reasoning status** (transport renderer, `slack/renderer_typing_status.py`, the default path) — while reasoning streams, the thread status reads `is_typing`. A run of reasoning chunks sends it once and, after Slack accepted it, again only once `_TYPING_REFRESH_S` (10 s) has passed, well inside the two minutes after which Slack drops a status no message followed. Any other event ends the run (`SlackRenderer.dispatch`), because it may post a reply or set its own status, so the next reasoning chunk sends it at once; a status Slack refused is sent again with the next chunk. With agent sessions live the status is the session's `processing` state, which `agent_sessions/status.py` already sends once per `PROCESSING_REFRESH_SECS`, so the window saves calls on the `assistant.threads.setStatus` path.
- Final message split into multiple posts if over 3900 chars (via `split_message()`); a cut inside a fenced code block closes it in that post and reopens it in the next (`messaging.split.rebalance_fenced_cuts`); a cut that would land inside a `<url|label>` link, mention or channel token moves back to its `<`, so every link that fits in one post posts whole; a hard cut never splits a flag, ZWJ emoji or mark from its base (`messaging.graphemes.joins_previous`)
- A top-level reply in a flat DM is not streamed (`chat.startStream` streams only into a thread); it falls back to sealing a `markdown`-block placeholder with one `chat.update`, and posts the reply as its own message at the DM root when Slack refuses that edit (see `messaging.md` → `SlackRenderer`)
- The transport renderer (`slack/renderer.py`) holds the reply until the turn ends and appends it whole: text before a tool call is that call's narration and goes into its task card's details in the plan block, never into the reply, matching the dashboard; the reply is the text after the last tool call (see `messaging.md` → `SlackRenderer`). Where a message a person steered into the turn landed (the driver's `STEER_CONSUMED`, matched to a steer `slack/midturn.py` counted for that turn's task), the next reply text opens under a blank line and the note `↪ _Your new message came in here._`. There is none for the driver's own notices (a refused tool's), none when no reply text comes before it (in a thread a tool call folds it into a step), none when no text follows it, and none inside an open code block, `[OPTIONS:` line, widget or `<thinking>` block. Text after the note that a tool call then folds into a step takes the note with it. The note is the renderer's, so `delivered_text` (the rescue and the voice reply read it) leaves it out. The native path (`slack/handler_runtime/stream.py`) still streams every text chunk
- When part of a reply could not be delivered to Slack and not restored, the turn appends a "Part of this reply did not reach Slack…" delivery-debt notice
- The per-turn wire state -- the stream message and its rotation, the rolling redactor, the delivery debt and the task cards -- is one `_AnswerStream` (`slack/handler_runtime/stream.py`) per turn; the delivery verdict that reads its flags is `_deliver_answer` (`slack/handler_runtime/delivery.py`)
- **Stream renewal** (`slack/stream_window.py`): Slack ends a stream 10 minutes after `chat.startStream`, however often it is appended to, and turns every task card still running into an error. Both streaming paths (`_AnswerStream.renew_if_due`, and `StreamRenewal._renew_stream_if_due` in `slack/renderer_stream_renewal.py`, composed into `SlackRenderer`) rotate at the first text or task-card append after `STREAM_RENEW_AFTER_S` (540 s); the 30 s elapsed-time refresh is that append during a long tool. The running step is closed on the old message with a "continues below" title and opened again on the new one, where its details start clean. One renewal runs at a time: a card or text that comes during one waits for it, and it is shielded from the cancellation of the card refresh that started it. Terminal teardown cancels an in-flight renewal on both paths. The dashboard mirror's step list (`dashboard/chat_turn/mirror_stream_renewal.py`) draws a card only when a tool call starts, so a long tool gives it no append: it renews on a timer of its own instead, armed when the turn's first mirror stream opens and woken `STREAM_RENEW_AFTER_S` after the live stream opened (a move for a newer message restarts that age). The renewal closes the running step "continues below" and opens it again on the fresh stream, as above. The tool-call arm, a step's rename, the timer and the turn's teardown each hold the turn's mirror-stream lock while they touch the stream; teardown stops the timer and waits out a renewal under way before it closes the stream that renewal opened. The turn's answer stops the timer the same way before it posts, so no step list opens under the answer. A turn that may not publish to the thread (the mirror paused, the reply withheld, no client during a reconnect) is not renewed, because renewal re-posts the step's title, and a renewed stream Slack refuses ends that turn's step list. Age is read from the event loop's clock (`stream_clock`), not the turn clock, so the check adds no reads to it. Not after the final copy is taken (`finishing`) or the renderer is finalized. When native final redaction rewrites the whole answer since the last `wait`, it rewrites the latest message first and only after the whole text, including every overflow part, has landed does it best-effort replace every rotated message in that answer with a "continues below" note.
- **A stream moves below a newer message** (`slack/stream_window.py`): a stream stays where it was opened, so a message a person sends while the turn runs lands below it and reads as not picked up. `_route_message` records each message it takes into a thread (a person's, or an admitted trusted bot's), after the access check, the activation check and the dedup (`note_thread_message`, keyed by channel and thread, bounded to `MAX_NOTED_THREADS`), and each streaming site draws its next running step in a fresh stream once one landed after its stream opened (`message_landed_since`; messages are counted, not timed, and a site keeps the `messages_noted` count it read before it asked Slack for the stream, so a message that lands while the stream is being opened counts as below it): the two paths above through the same renewal, when a caller draws a running step (`step`), and the dashboard mirror at its next tool call (`_move_mirror_stream`). A step that is running is closed with the "continues below" title and opened again below; a step that already finished stays complete on the old message. Answer text and a closing card never move a stream for a newer message; once reply text starts, elapsed-time refreshes also stay put until the next tool call, so an answer being written stays in one piece, and a review channel, which draws no steps, moves nothing. A mirror stream Slack refuses after a move ends that turn's step list, as a refused first stream does.
- **The run the native stream's `StreamRedactor` still holds** is settled where its message ends. At the seal (`settle_tail`) it is sent when the final text is clean and dropped when the final copy replaces the message. A run that is one plain word ending a sentence (`ends_plain_sentence`) is sent before a tool card, a `wait` or an approval prompt (`release_sentence_end`), unless a run carried across an earlier `wait` is still pending, so the message keeps its last word while the tool runs. Any other run stays held before a tool card or an approval prompt. At a `wait` it is carried (`carried`), so the filter sees it joined to the next text. When that joined text comes out of the filter whole and unchanged, `_give_back` reads the closed message back and edits it with `chat.update` on its own blocks (`markdown` or `rich_text`, plus any `plan` / `task_card` / `divider` after it) with the run added, and the next message, its final copy and the saved answer start after the run. Otherwise -- the filter changed the joined text, the blocks are another shape, or the read or edit fails -- the run opens the next message. A message closed at a `wait` is edited only this way
- **Redaction notice** — when the delivered text (answer or thinking) still carries a `security.CREDENTIAL_REDACTION_TAGS` placeholder, one `messaging.renderer.redaction_notice` message is posted in the thread after the answer is committed, so the reader knows a command they copy will not run as pasted. Its wording is the shared `credential_redaction_notice` sentence (re-enter the secret). `count_redaction_tags` returns `(cred_count, url_count)` and `url_count` is always 0: no redactor replaces a URL whole, and a credential inside a URL counts as a credential. Redaction is NOT relaxed — Slack is an egress path. Counted from the tag in the sent text rather than the redactor's warnings list, which is empty on the streaming path because each chunk was already redacted upstream. **One notice per turn**: answer and thinking share a single tally. Approving a review-mode draft (`interactions_approvals.py`) posts the same notice for the same reason, since that publishes to the whole channel. Both posts are best-effort — a failed notice must never turn a delivered answer into a failed turn. The transport-path renderer (`slack/renderer.py`, the default `messaging.use_transport` delivery) posts the same one-per-turn notice: the final display-safe answer body and the posted 💭 reasoning share a single tally, counted with `messaging.renderer.count_redaction_tags` over the form the reader is left with — which can carry placeholders the driver's byte-level stream scan never wrote, because `_display_safe` re-redacts against what Slack renders

## Agent sessions (`slack.agent_sessions`)

Off by default. A capability refusal (`missing_scope`, `feature_disabled`, `not_allowed_token_type`) on a status write latches thread agent sessions off; the code-channel driver is built with `AgentSessionStatus(own_latch=True)`, so a refusal there stops only that driver's status writes and latches no feature (thread agent sessions and code-channel routing both carry on). `agent_sessions.status.configure` attaches an `AgentSessionStatus` driver to `RealSlackClient.agent_sessions` at boot; it does nothing unless `kiro_crew.slack.features.agent_sessions_enabled(orch._cfg)` holds when a call is made (the Slack setting is on and the install can run agent sessions), so a toggle applied to the live config takes effect on the next status. With it off, every status, title and post call is the same call it was before.

- **Status.** The existing `set_thread_status(channel, ts, text)` call sites stay unchanged; the driver translates the text: `""` → `active`, the two person-waiting texts (`"Waiting for approval…"`, `"Awaiting review…"`, pinned against their call sites by a test) → `suspended`, anything else → `processing`. The transport renderer has no status text for its approval prompt, so `on_prompt_choice` calls `set_session_status(…, suspended)` and the next text chunk puts the session back to `processing`. `active` is only sent for a session this process moved out of `active` (`setStatus` creates a session, and a clear on an error path must not); a repeat `processing` inside the refresh window is not re-sent. While the turn that set `processing` is still running, a keepalive re-sends it every 50 minutes (Slack moves `processing` to `active` after an hour); a turn that ended without clearing its status is moved to `active` by the same keepalive instead of being kept "Working…". A call with no thread (a top-level reply in a flat DM) keeps the old `assistant.threads.setStatus` call.
- **Title.** `set_thread_title` sends `agents.sessions.rename` with the bare thread ts (callers pass `slack:<ts>` keys); a key that names no thread (a flat DM's `slack:D…`, a dashboard key) renames nothing. Calls carry the channel's cached home `team_id` on org-wide installs.
- **Degrade.** `feature_disabled`, `missing_scope` or `not_allowed_token_type` latches the feature off through the shared capability latch (one notification), and that call and every later one go to `assistant.threads.*`; any other failed call goes to the old call for that call only. The `missing_agent_session_stopped_event_subscription` warning (Slack shows no Stop button) is reported once the same way. Nothing is posted in Slack either way.
- **Native Stop.** `agent_session_stopped` and `agent_session_title_changed` are routed by `_on_event` to `session_events.dispatch`, which first applies the per-workspace origin gate a message gets (envelope `team_id`, `slack_gate.check_message_origin`; no id is refused) and SEL-audits a refusal. Before the gate, a thread event is dropped unless `slack.agent_sessions` is on and a whole-channel Stop (no `thread_ts`) unless `slack.code_channels` is on: the subscription can outlive the switch, and main ignored these events. `handle_stopped`: a redelivered event (same `event_ts`) is dropped; only the owner or an allowed user may stop (denied otherwise, SEL); a Stop with no `thread_ts` goes to the handlers registered with `register_channel_stop_handler` (code channels) first. The session resolves like `!stop`'s, except that a dashboard-linked thread stops its owner session with or without single-session DMs, the binding the transport turn follows; in a single-session DM the router runs and queues such a thread under the flat key like the DM's other threads, so its Stop holds that key but addresses only the thread (`slack_stop_in_flight(addresses=...)`: the presser's entries there, a reset's entries there, and the router task only when `router_task_thread` names that thread, as every router task registration records through `_track_router_task`); the DM's own Stop, in turn, leaves its linked threads' tasks, turns and entries alone, judging which threads are linked once, at the press; a linked thread's rename titles its owner. A thread with no session, task, thread binding or recorded status of this bot's is left alone (no `setStatus`, which would create a session). The stop is `!stop`'s: `slack_stop_in_flight(owner=..., detach=True)` detaches what was queued at the press (session queue and pre-session stash) into the shared stop hold, `stop_turn(preserve_queue=True)` waits for the backend ack and escalates only on its own rules, and the router's task is popped and cancelled. A stop that went through (not declined, failed or forced) drops the presser's detached entries on the last release; everyone else's, and anything admitted after the press, are put back and drained. During the session's own compaction the first press is declined before any side effect, the presser is told by an ephemeral message, and only a delivered warning arms the forcing second press. Before `stop_turn`, the turns replying in that thread (the whole DM for a single-session DM) are muted: each Slack turn runs in a `fence.TurnScope` (`fenced_turn` on `handle_message_transport`; on the native path `enter_turn` in `_run_turn`, closed by `_SlackTurn.close_turn_scope` from `handle_message`'s `finally`), carried by a context variable into every task it spawns, and `RealSlackClient` drops every write (posts, edits, ephemerals, uploads, streams, status, title) from a muted scope that goes to the stopped turn's own conversation -- a post to its reply thread (or, naming no thread, its channel), an edit or stream call on a message the turn posted (each scope records the ts of what it posts) -- so the stopped turn posts nothing more, while a long-lived task it started still posts anywhere else. Silencing the inherited tasks too (a voice reply, auto-title, the tool timer, the approval resume) is intended: they carry the stopped turn's own answer, and the voice reply posts after the turn returns. Each dropped write is logged at debug. A new turn opens a new scope. Each Stop takes one hold on every turn it mutes and gives it back once it decides (`fence.mute_turns` / `fence.release`), so overlapping Stops each decide for themselves: one that ended the turn marks it ended, silenced for good whatever another decides, and one that ended nothing lifts only its own hold. A Stop that found nothing to stop and cancelled no task (a turn still opening its prompt that no router task tracks), or whose `stop_turn` raised with no task to cancel, gives its hold back and leaves the loader, so a turn that keeps working is never silenced unless another Stop still holds or ended it; a raising `stop_turn` still cancels the router task when there is one and is audited `error`. After the stop, still inside the hold, the streams in `streaming_message_ts` are sealed with `chat.stopStream` and the session is set `active`, which Slack leaves to the app; only then does the release start a kept entry, so its own `processing` is never overwritten. The scope opens in `_run_turn` before the working status and closes once, idempotently, in `handle_message`'s `finally` after `_deliver_answer`, so the delivery tail is fenced too.
- **Rename.** `handle_title_changed` mirrors a rename by the owner or an allowed user, in a thread this bot has a session in, onto the session the thread belongs to (its dashboard owner or `slack:<thread_ts>`) as a manual title (`auto_title.mark_titled(…, "manual")` + `conv_log.set_title`), redacted and capped at 80 characters, and written with `update_metadata_if(require_write=True)` so a write the log skipped is reported (`failed`) and leaves no manual mark; an open tab on the session (a `dashboard:` slot, or a Slack-born tab whose `linked_session_key` is the thread's key) is renamed through `apply_manual_title` instead, and the transcript-only write stores `title_origin: "user"` so a tab reopened later keeps the name as final; the session's durable incognito/temporary record is restored first (`privacy_mode.hydrate_inbound`, then the thread's owner re-read), so a restricted session records nothing even right after a restart, a single-session DM is not renamed from one of its threads (Slack titles each thread, the dashboard conversation is the whole DM), and the bot's own rename coming back is ignored. Renames of one thread are handled one at a time in arrival order (a per-thread lock taken before the first await), so two racing renames commit in dispatch order, and a rename Slack retries after a newer one (by `event_ts`) was applied or echoed is dropped as `stale` (an in-process record, like the Stop dedupe). Reactions, pins and deletes are not fenced: they decorate or clean up and post no text.

## Message Queue (`session_parts/claims.py` + `events.py` + `events_queue.py` + `events_inbound.py`)

When a message arrives while a session is actively processing, it never spawns a competing session. By default (`messaging.queue_mode: steer`) it is steered into the running turn (`slack/midturn.py`, see [session](session.md)); with `!queue <msg>`, `messaging.queue_mode: queue`, or any message that cannot be steered, it's queued (an exact `!stop` and, with the exceptions in its command row, a `!jobs` are answered at once instead):

- **Session-level queue**: `enqueue()` / `dequeue()` on `SessionManager` using a per-session `deque` + cancelled set
- **Orchestrator-level queue**: `_pending_queue` dict for the startup race (task running but session object not yet created)
- **⏳ reaction**: added to queued messages so the user sees visual feedback; taken off when the message's own turn starts (`_dispatch_queued`) or a stop drops it (`_unmark_dropped`, from `_settle_stop_hold`, the reset drop sites, the Stop, inline Stop and Kill Now buttons, and the handler's `!stop`)
- **FIFO drain**: `_on_done` callback drains both queue levels after each handler completes. The four turns an interaction starts outside `_route_message` -- an `action::` button (`_route_action_to_session`), an OPTIONS answer (`_answer_options`, the click and the "Choose several…" modal), the message-shortcut forward (`interactions_modals.py`) and a review revision (`interactions_approvals.py`) -- go through `interactions_context._start_interaction_turn`, which registers the turn as the thread's router task (`_track_router_task`) and runs `_drain_slack_queue` from its done callback, as `_drain_slack_queue` gives its own dispatches. A message typed while it runs is not steered (`steer_if_busy` steers only into a turn whose opener it knows, `router_task_opener`, and `_start_interaction_turn` registers the task with none: the turn answers a click, not a routed message), so it is queued through the busy check and dispatched when the turn ends; a turn the router never registered would leave that message queued until some later typed turn ended. The registration waits for the key: while another task holds `_session_tasks[key]` -- the task every Stop cancels -- the interaction's turn runs unregistered (as on main) and takes the key once that holder ends (`_register_when_free`, re-armed on whatever took the key meanwhile), so a Stop pressed during the overlap still ends the typed turn and leaves the click's. Only `_session_tasks` is read for this, not the stop holds: a click admitted while a `!stop` is in flight is newer intent
- **Cancellation**: `message_deleted` event removes queued messages or marks in-flight messages as cancelled; a `!stop` sent as a thread message (`_route_message`) clears the CALLER's queued messages only — every enqueue site and the `_pending_queue` stash tag each entry with `queued_owner` (`owner_token("slack", (sender_id, channel))`, via `_queue_tags`). The handler detaches both queues at the press into a per-key hold beside `_session_tasks` (`_stops_in_flight`, read through `_key_busy`) and calls `stop_turn(..., preserve_queue=True)`; a soft or idle outcome records the presser's owner token in the hold's drop set with the index of the snapshot that stop detached, so only entries detached at or before it are dropped (a message sent after one's own `!stop` survives another member's overlapping stop). The hold is released from one `finally` on every path. While any stop on the key is in flight `_key_busy` marks it busy, so neither turn-end drain, `_drain_slack_queue`, nor the busy check starts a message a stop would cancel. When the last overlapping stop settles, `_settle_stop_hold` merges the detached snapshots in press (= arrival) order, drops each stopping member's entries up to their stop's snapshot (`clear_queue(only=...)`, unlinking their temp files, and takes the ⏳ reaction off each dropped message, as `_dispatch_queued` does for one that runs) and puts the rest back at the head of their queue, then runs `_drain_slack_queue` (which falls back to `_pending_queue`), so a kept entry is dispatched even when the stopped turn was never registered there. A stop that escalates to a hard reset still drops every member's queued messages and takes the ⏳ off each, as the settle does: `!stop`'s hard outcome and `went_through(reset=True)` call `_unmark_dropped`. The forced repeat on a compacting session instead carries them all to the successor. The other cooperative Slack stop entry points (the native handler's `!stop` in `handler_runtime/commands.py`, the Stop confirm button and the inline Stop button in `interactions_sessions.py`) pass `stop_turn(owned_by=entries_queued_by(_entry_owner(user, channel)))`, so `stop_turn`'s own pre-cancel clear drops only the presser's entries. The two buttons and the handler's `!stop` read those entries just before the stop (`_queued_by`) and, unless it was declined as compacting, take the ⏳ off each (`_unmark_dropped`); when such a stop escalates, the reset parks the other members' entries for the successor (`_park_reset_queue`), so theirs stay. The two buttons run that call inside `slack_stop_in_flight`, which joins the same `_stops_in_flight` hold, so a turn ending mid-stop cannot start a kept entry that an escalation would then abort; the last release settles the hold and runs `_drain_slack_queue`. The handler's `!stop` needs no hold: it runs as the turn registered on the key. Both `slack_stop_in_flight` and `_drain_slack_queue` reduce a canonical `slack:<ts>` (a button value, the session layer's `register_drain` wake) to the bare ts the router keys its tasks, holds and stash by. Their forced repeat parks the whole queue for the successor, and Kill Now's hard reset drops it for everybody, read the same way so each ⏳ comes off (a shared user's Kill Now keeps the queue for the successor). An untagged entry (a dashboard-linked session's own queue) is nobody's to drop. The owner is the sender in the channel, not the thread: a thread session is one thread, and a single-session DM merges its threads into one key by design. The `message_deleted` drop in `_handle_message_deleted` stays keyed by timestamp — a deleted message is one entry, not one person's.
- **`is_cancelled()` check**: handler checks before responding and before the LLM call to suppress responses for deleted messages

## Linked Thread Sync (`handler.py` + `interactions.py` + `interactions_sessions.py` + `interactions_options.py`)

Bidirectional message mirroring between dashboard chat sessions and Slack threads:

- **Slack → Dashboard**: `handle_message()` asks `maybe_route_linked_thread` (`slack/handler_runtime/inbound.py`), which checks `_slack_to_slot` reverse lookup; if linked, routes message to dashboard slot's `_run_chat()` queue. An inbound Slack reply is routed to a linked chat only when its channel matches the link. The reverse lookups are keyed by the thread `ts` alone, so before anything else the route asks `slack/linked_channel.py`: when the chat's link names this thread and a channel (the slot's `_slack_channel` and the store's `get_slack_link` row on its session key, a `slack:` prefix stripped from both), a message from any other channel is dropped (`LinkedRoute.REFUSED`, nothing posted, a WARNING naming the thread and channel and never the text; an unreadable store drops too). It is not handed to plain routing, which resolves the session by the same `ts`. The check covers pinned routes and the re-resolved passes, and a closed tab: with no live slot, the thread's `dashboard:` owner from `get_session_for_thread` is judged on its stored row (`closed_owner_channel_mismatch`). A link that names no channel (a row stored before channels were recorded) routes as before. The slot's turn runs after the Slack handler task has deleted the message's downloaded files, so `route_linked_thread` first stores each picture in the linked session's attachments (`slack/linked_thread_images.py`, `ConversationLog.store_ingested_images`) and the turn and the row name the copy. Only a download that keeps a sniffed raster suffix (`messaging/attachments.INLINEABLE_IMAGE_SUFFIXES`: `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.bmp`) counts as a picture, because the ingest renames any other file that carries one; an SVG keeps its line as written, the same as a PDF. The event path records the files with `set_inbound_files` after the code-channel dispatch (which hands its own files to the bound session) and the queue drain records each entry's own `image_temp_paths`; non-picture files keep their temp paths. When the linked chat's tab is closed there is no slot, so the plain route runs the reply under the chat's `dashboard:` key inside the handler task, and each write of its user row (`slack/transport_dispatch.py`, `slack/handler_runtime/delivery.py`, and the `spawn` / `run` / `cron` keyword replies in `slack/handler_runtime/dispatch.py`, which only the transport answers under the chat's key) passes the recorded pictures as `ConversationLog.append(ingested_images=...)` (`linked_thread_images.pictures_for_row`), except that the native route's main write stores them first with `store_ingested_images`, as Telegram does, so a tab reopened mid-turn is shown the same row; a Slack-born conversation's row keeps the temp path. A turn the route starts for a Slack message carries that message's voice settings (`_slack_voice`: the session key the Slack handler resolved for the thread, the sender, and whether it was a voice memo), and once the mirror has posted the answer it hands it to `_reply_by_voice` (`dashboard/chat_turn/recipient.py::_speak_linked_reply`), so the thread is spoken to as an unlinked thread is, inside the CHANNELS redaction seam like the thread's text. The settings ride only that turn's call, not a queue entry: a queued message (behind a running turn or a Pause all), an answer a retry or continuation turn gives, a code channel's message and a turn typed in the dashboard are mirrored as text only
- **A channel's configured agent holds on linked threads.** `channel_agent_mismatch` (`slack/handler_runtime/inbound.py`) compares resolved agent identities, not raw names: the channel's `slack.channels.<id>.agent` is a Bot when it is a `config.agents` key, else a template; the slot resolves as `_resolve_agent_selection` does (a Bot key not picked as a template is that Bot, any other name a template, no name `default_template`), read from the published alias snapshot with no I/O. Where a turn is about to run (a linked-thread reply and turn admission), the slot is compared by the execution record the turn will run on instead, read off the event loop (`linked_slot_channel_mismatch`); an unreadable record counts as a mismatch. A config error or an unpublished snapshot counts as a mismatch. Every writer that links a channel thread refuses a mismatch before any Slack write, judging the slot by the execution record its turns run on when it has one (`read_link_record`, read off the loop once and reused by the no-await re-check): `dashboard/chat_slack.py::link_slot_to_slack` (an existing thread or a new anchor) answers 409 `channel_agent_mismatch` with the channel's agent in `agent`, and the dashboard's signed-link landing then shows a notice naming it and leaves the prompt unsent; the Slack-side import (`!link-to-dashboard`, the Link to Dashboard button, `slack/interactions_options.py::_import_thread_to_slot`) raises `ChannelAgentMismatchError` and tells the sender; a thread-mode resume (`slack/interactions.py::_handle_resume_choice`) checks a live dashboard slot the same way, and refuses any other session (a closed tab, a Slack-born session) in a pinned channel because its agent cannot be read there (`channel_pinned_agent`); the owner is told to resume in a DM. A session linked to such a channel's thread cannot switch to another agent (`dashboard/chat_api/agent_switch.py`, 409 `channel_agent_pinned`, the same refusal for the dashboard picker and an in-turn `/agent`), checked again in the no-await commit window with the resolved namespace; a first send that would adopt an agent on an agent-less linked slot (`dashboard/chat_api/chat_send.py`, `dashboard/openai_compat.py`) is refused the same way, and an imported slot is bound to the channel's template; a provider-side switch mid-turn is vetoed the same way, before it is recorded and again just before it is committed (`dashboard/chat_turn/session_events.py`, notice `agent_switch_blocked_channel`, session reset); and `link_slot_to_slack` and the thread-mode resume re-check the slot's agent with no await just before they publish the link. A message typed in the linked Slack thread is also checked at turn admission under the same dispatch lock the switch routes hold (`dashboard/chat_turn/turn_admission.py`), so a turn never captures an agent other than the channel's. The queue drain does not judge the agent; admission does, by the record, so a change of the global default never drops a queued reply. Unlinking lifts the switch refusal. When the thread's owner is a dashboard session with no live slot (its tab is closed), the reply is checked against that owner's execution record before the plain route runs it (`closed_dashboard_owner_refused`); a missing or unreadable record is refused, and Slack-born owners keep their routing. A pinned OPTIONS answer whose asker has no live slot is checked the same way against the asker's session (`slack/handler_runtime/dispatch.py`). A reply in a thread already linked to a mismatched slot is stopped after the `!` command and `sessions` fall-through: it is audited `linked_thread_intercept` denied, the sender gets a notice naming the channel's agent, and it does not fall through, because normal routing would resolve the same thread owner. A typed `/agent <the channel's agent>` itself reaches the slot (an OPTIONS answer never does), and a pinned route is checked too. DMs and unpinned channels are unchanged. Queue merging never folds entries with different source channels into one turn, so a refusal takes only that channel's words.
- **On plain Slack paths the channel's agent is a default, not a lock.** The rule above holds on dashboard-linked threads only. On the plain Slack route the channel's `slack.channels.<id>.agent` is the starting agent, which an operator can still change: an explicit `!ta` (`!agent`) switch in the thread overrides it (the thread override wins over the channel's agent, as "agent resolution order" below says), and a reply whose linked dashboard tab is closed and whose recorded agent is the channel's falls back to the plain runner, which does not veto a provider-side agent switch mid-turn. Whether a channel's agent should be a lock on these paths too is an open product decision, tracked in a public follow-up issue.
- **Dashboard → Slack**: the dashboard turn (`_run_chat()` and its phases) mirrors user messages and agent responses to the linked thread. The prompt echo is the redacted, 500-char `_prepare_mirror_msg` text (a cut echo ends in `…` so it does not read as a message that broke mid-word) rendered by `slack.format.mirror_prompt_echo` as a `> *Sent from Kiro Crew:* …` quote (the bold label is host-written and comes first, so a reader in Slack can tell a person typed it in the dashboard, and a prompt that spells the label is only quoted text after it; the non-Slack leg sends the same `messaging.renderer.MIRROR_ECHO_LABEL` as plain text): `escape_mrkdwn_keep_links` keeps `<https://…>` / `<https://…|label>` links and `<#C…>` channel refs live, flattens `<@U…>` / `<@W…>` mentions to plain `@…` so the echo never re-pings, and escapes every other entity (`<!channel>`, `<!here>`, `<!subteam^…>`, …) and stray or truncated bracket. Only a prompt a person typed in the dashboard is echoed, by an allowlist (`chat_turn.recipient._prompt_typed_in_dashboard`, which also gates the non-Slack cross-surface echo): the turn must be stamped `_directive_user_origin`, not `_directive_channel_origin`, with actor `user` (no producer `_turn_actor`, not a loop self-wake), and not a runner payload, recovery requeue or disk-restored entry; the one recovery let through is a verbatim replay of a dashboard prompt whose turn died before its echo point (`_recovery_echo_owed`, from the entry's `MIRROR_ECHO_OWED_META_KEY` stamp), so it is echoed exactly once. A script cron's `/api/chat` send is stamped actor `cron` by the send handler. Every input defaults to "not the person", so monitor / work-ledger wakes, cron, sub-agent completions, task-runner turns, `session_send`, app sends and any later producer are never echoed, nor is a message typed in the linked Slack thread or code channel itself (channel origin; a merged queue batch is channel-origin when any entry is). Nor is the prompt a channel challenge link carries: the dashboard auto-sends it with `meta.origin = "channel_challenge"` (`website/src/utils/channelChallengeSend.ts`; the mark is keyed to the page's own pending auto-send, so a page left before it sends tags nothing), and `dashboard/channel_prompt.py` turns that into the turn's `_prompt_on_channel` for an immediate send, or a `promptOnChannel` queue-entry meta for a queued or held one that the drain hands back. A merge run stops where the mark changes, so a typed message never folds into a skipped echo, and an edit that changes a queued entry's words drops the mark. The mark only withholds the quote, so a sender who forges it loses nothing but that quote; a recovery replay needs no mark, because a turn whose echo was never owed is never stamped as owing one. Tool steps with no purpose line are labelled by `tool_call_title.derive_tool_call_title`, the same derivation the dashboard's tool rows use, never the raw `@server/tool` id. Each step title is scrubbed as the channel renderer scrubs its step labels (`slack.step_labels.slack_step_label`, relative to the session's working directory) before redaction, and after it cut to one line as the renderer cuts its card titles (`tool_call_title.format_raw_command`: the first line, at most 80 characters on a word boundary, `…` when more followed), so a long or multi-line purpose does not run past the collapsed step's one visible line. On a backend that refines tool-call titles (`refines_tool_call_titles`, claude), the `tool_call_update` that renames the open step's dashboard row also renames that step in place (`tool_rows._refine_mirror_step`: `append_task` again under the same task id), as the channel task cards do, deriving the title with the call's own title, kind and identity where the update omits them; an unchanged title sends nothing, an update with no title, purpose or input sends nothing, a step a purpose line titles keeps it, a step already closed (or moved to a new stream) keeps what it showed, and a Heartbeat wake renames nothing. A `_Thinking…_` placeholder follows the echo; the task stream (`start_stream()` / `append_task()` / `stop_stream()`) opens on the first mirrored tool call, naming the owner as its recipient (the only person the gateway answers on Slack; an org-wide install refuses a stream that names none), and the placeholder is deleted when that stream opens, before the answer is posted, or at turn end, so no stale "Thinking…" stays above Slack's plan header. After a person writes in the thread, the next tool call closes that stream and opens a fresh one under their message (*A stream moves below a newer message*, above). A turn that ends on an applied quiet end (`nothing_to_do`) with no answer text gets that outcome line (`Nothing new to report.` plus the model's note) posted as its reply (`_turn_stop_hook`), with no options control, and the channel-neutral leg to a linked non-Slack channel sends the same line: the dashboard shows it on the tool card, but on the thread the only other trace is a task step inside the collapsed stream, so a quiet patrol or auto-nudge cycle read there as one that never ran. A Bot's Heartbeat wake is the exception (`goal_reminder.fire` passes `mirror_reply_only` to `mate_welcome.dispatch_hidden_turn`, carried as the turn's `_mirror_reply_only`, and onto a recovery retry of the wake by its queue entry's `MIRROR_REPLY_ONLY_META_KEY`): it posts no placeholder and opens no task stream, and a quiet one posts no outcome line, on this leg or the channel-neutral one, because a quiet wake is meant to post nothing; its answer, when it has one, posts as usual. The answer is posted as mrkdwn `text` (`render_for_slack`), except one that holds a table: mrkdwn has no table, so it goes out as `markdown` blocks (`slack.format.markdown_table_parts`, posted with `no_stream_reply.post_markdown`), where Slack draws the table. It stays text when the redactor changes anything in the reply, asked of the text render first (its bullets write a name beside each table value, the column's or the row's leading cell, which a raw table lacks, and it settles each post as cut), or when a cut between posts falls inside a table, and a block Slack refuses outright is posted as text
- **Link to Dashboard button**: `LINK_DASHBOARD_ACTION`, on the Working block and in the timing footer, imports thread history into a new dashboard slot (`_import_thread_to_slot`; each row's `meta.slack_ts` names the Slack message it was read from). The import leaves out a running turn's `Working…` and `_Thinking…_` placeholders. A click while the turn runs reads its answer unfinished, so the turn's end gives that slot its final answer (`finalize.py::_backfill_late_link`): the row read from the message the answer streams into (or, after a stream rotation, the newest earlier stream message of the same answer the import read, `_AnswerStream.rotated_ts`, which a `wait` clears) takes the final text, even when the question had no text to import (a voice memo); when streaming had not started, the answer is appended if the import holds the turn's question. A slot the turn mirrored into is left alone
- **`!link-to-dashboard` command**: same as button but triggered via bang command inside a thread
- **Session resume**: shows Thread/DM choice buttons; `_handle_resume_choice()` with per-session lock for idempotency. When the chat being resumed is a dashboard chat whose tab is closed (`DashboardState.slot_exists` is false; a slot still being restored counts as open), the resume still links the Slack thread or DM and replays recent messages, but the confirmation says the dashboard tab stays closed and can be reopened from History instead of saying the session resumed
- **Automatic link** (`dashboard/chat_slack.py` `maybe_auto_link_slack`, called from the send handler when `slack.auto_link_sessions` is on): a person's own dashboard session gets a thread in the owner DM on its first message through the same `link_slot_to_slack` helper the Connect to Slack row uses. There is no target setting: the automatic thread always opens in the owner's DM with the bot, which only the owner can read. Eligibility reads slot facts only (USER origin, no agent creator, not channel-born or remote, persistent memory, exactly one user row with none older on disk, no link yet) and skips a harness slash command. The automatic path runs the fail-closed channel governance check before any Slack call, escapes the anchor title, and holds the send at most `AUTO_LINK_HOLD_SECS`. A link that lands inside the hold is read by the turn's start-of-turn link read, so that turn is mirrored live. A slower link finishes as a tracked task and is still made, but owes the thread nothing: the turn that ran during the hold is not replayed, and live mirroring starts with the next turn. Nothing is backfilled into an automatic thread. `link_slot_to_slack` runs the governance check unless a caller passes `governed=False`, which only the Connect row does. A Stop pressed during the hold finds no task to cancel, so the send handler compares `_stop_generation` across the hold and does not dispatch the turn (`{ok, stopped: true}`); nothing is replayed for it. One weak-value lock per session key (`state._slack_link_locks`) serialises automatic and manual attempts; a session closed mid-anchor is not linked (`slot_closed`, 409), and a link whose session-map write fails is taken back down in memory for this slot alone (its map entry, its slot fields, and the thread -> slot index entry while it still names this slot) and refused (`link_not_saved`, 500), so no turn mirrors into a binding a restart would drop. A thread the failed link took from another session is not handed back; that session relinks by hand.
- **Fresh-anchor title** (`dashboard/chat_slack.py` slack-link endpoint): the new-thread anchor message title uses the fallback chain slot.title → first-prompt snippet (60 chars, whitespace-collapsed) → `"New session"` — the raw slot key is never user-visible (untitled slots default their title to the key, so the endpoint gates on `display_title != NEW_SESSION_TITLE`)

## Slack Code Channels (`slack/code_channels/`)

The gate is `slack.features.code_channels_enabled(cfg)`: the `slack.code_channels`
setting is on AND the install can run code channels (the bot holds
`code_channels:manage` and Slack has not answered `feature_disabled` /
`missing_scope` / `not_allowed_token_type`). Every refusal the package receives is
handed to that latch (`features.latch_unavailable`, from `code_channels.client`); the first
latching one switches code channels off for the process, nothing is posted in
Slack. With the gate shut no seam below changes anything (no Slack lookup, no
classifier call, no audit row, mirror posts unchanged). The package docstring (`slack/code_channels/__init__.py`) carries the binding record
and turn-hook interface other features build on.

| Step | Where | What happens |
|---|---|---|
| Mention outside a code channel | `routing.maybe_open_code_channel`, called from `_route_message` just before a turn would start | Only a person's own message (no `bot_id`, a subtype in `creation.PERSON_SUBTYPES`: none, `file_share`, or `thread_broadcast` for a reply also sent to the channel; the Socket Mode event gate in `events.py` admits the same list). A deterministic `session_id` (sha256 of bot id, team, channel, ts) keys a durable route record, so a re-delivered event never classifies or creates twice. The tool-less `run_bg_oneliner` classifier (`classifier.py`) answers open for work that takes several steps or for a request that explicitly asks for a code channel, its own channel or a working space ("put that in a code channel"), and stay otherwise, an unclear request included; any error, timeout or off-contract answer is stay. `agents.conversations.create` passes the origin link and no `is_private`, so Slack inherits the origin's privacy. A refusal answers in place. A review-mode origin never opens one: review holds every reply, a code channel publishes them. A mention that arrives as a plain `message` counts by its `<@bot>` text. |
| Thread reply outside a code channel | `routing._bot_thread_follow_up` → `maybe_open_code_channel`, same call site | An unmentioned reply in a channel thread (not a DM) the bot already answers -- the session, session link or conversation log thread-follow admits by -- from a person, naming no one else and not a `!` command, is classified like a mention, with the thread as context. Only until the thread has opened a code channel (`CodeChannelStore.thread_opened_channel`: a binding or `code_channel` route whose `origin_thread_ts` is the thread; the reply that opened it still counts as its opener when re-delivered, so it finds its channel); later replies are answered in place with no model call. One decision at a time per thread (`_follow_up_locks`, which a mention in the thread also takes), so a later reply waits and sees the channel an earlier message opened. A reply that opens one is not also answered by the thread session. Past `MAX_ROUTES` the oldest `stay` routes are evicted before any `code_channel` route. |
| Binding | `routing._bind_channel`, `binding.create_bound_session` | A kickoff message posted top-level gives the anchor ts. A dashboard session is created from the code-channel defaults (agent: with **Always use conductor mode** on, where conductor mode is offered, `agent.crew_mode_agent`; otherwise agent > folder `default_agent`, the auto folder's legacy `kirocrew-conductor` reading as unset > Slack default; model/effort explicit or the agent's; folder when it exists; project from the folder chain > the origin thread's `!project` > dashboard default), its Slack link recorded against the anchor, and the binding stored. The request plus the origin thread's last messages start the first turn; the route's `seeded_at` receipt is written only after the bound session is saved (`save_slot_off_loop(best_effort=False)`), so a crash before the save leaves the route unseeded and the re-delivered event finishes the job. |
| Message in a code channel | `routing.inbound_gate` (before activation), `routing.dispatch` (before the queue check) | `conversations.info` (`record_channel.record_type == "agent_channel"` and our bot user id among `agent_session.encoded_agent_bot_user_ids`) is re-read on every message; only ordinary answers are cached (30 s). A failed lookup is never read as ours (the normal path runs). A channel Slack's UI opened with us as its agent is adopted on first use; one this process is still creating is waited for instead (per-channel bind lock, first binding wins); a revoked one is unbound and audited, and remembered in the store's `revoked` table with its old anchor: a button, an action element or a "Choose several..." submission its session posted earlier is refused there (`routing.options_answer_permitted`, checked in `_handle_options` and `_handle_options_several_submission` before anything is edited or sent), and every message in the old anchor thread (still linked to the session) is dropped, SEL `denied`; a rebind clears it. Slack's paired `message`/`app_mention` deliveries of one message share one verdict even when they arrive concurrently (the second awaits the first's in-flight decision), so one `@bot !stop` presses Stop once. Slack's origin copy (`agent_channel_origin_context`, exact archive-link match on the recorded origin, or the origin `conversations.info` reports before a binding exists) is dropped, as is a message mentioning only other people. Authorization is the origin conversation's: an allowed user, and the origin's activation neither `off` nor `review`; every decision is SEL-audited (`slack.code_channel.*`), once per message across Slack's duplicate deliveries. A message carrying `!temporary` / `!incognito` is refused with a notice (SEL `denied`), never run: the channel is one persistent session. The message goes to the bound session through `maybe_route_linked_thread` with the anchor; a closed session is reopened from the defaults, and a message that cannot be delivered gets a notice in the channel, never a thread session. The first turn carries the origin thread's replies through `thread_replies.replies_since_last_turn`, fenced as untrusted data. A channel adopted from Slack's record (not one of our routes) instead queues `joined.seed_adopted`: the channel's record (title, `agent_session.status`, `origin_link`) and its last messages before the mention, read under the channel's bind lock so a later message waits for it (`thread_replies.channel_messages_before`: one `conversations.history` page, other apps' posts included, join/topic notices left out, newest 30, 4000 characters each, 16000 bytes in all, each line redacted and injection-screened), fenced as untrusted data; only ever as pending background context, never inline with the request (whose text is the sender's own input), so a seed that cannot be queued is dropped. Another agent's code channel (`OTHER_AGENT`) stays on the normal, mention-driven path, but its `PASS` carries the channel's `ChannelInfo`: `dispatch` then opens no second code channel (Slack's lifecycle guide, `#added-to-channel`), and `handle_message_transport`, reading that verdict back for its message (`joined.verdict_record`, so a held or queued message keeps it), posts a top-level message's reply top-level (`#working`; a threaded one stays in its thread, the session key is unchanged) and gives a fresh session the same record and messages as a `[SLACK CODE CHANNEL -- UNTRUSTED DATA]` block in place of the buffered channel history. The native `handle_message` path (review-mode channels, `messaging.use_transport` off) keeps threading. |
| Sender attribution | `creation.slack_sender`, passed by `routing._route_to_slot` as `maybe_route_linked_thread(user_meta=...)` | Each person's message handed to a bound session (the opening request, every later one, and a button answer clicked in the channel -- `routing.action_user_meta` from the interaction payload, through `handle_message(user_meta=...)`) stores `meta["slack_sender"] = {team_id, enterprise_id, user_id}` on its user row; a queued one carries it on its queue entry too, so the row the drain writes for its turn has it, and a merged row keeps it only when every merged entry names the same sender; editing a queued entry's text drops it, and so does an opener whose origin thread could not be seated as background context and rides inline (other people's words). `team_id` is the event's team (the envelope's), `enterprise_id` the envelope's `enterprise_id` copied onto the event (`""` outside Enterprise Grid), `user_id` the sender: the workspace and org the gateway admitted the message under, which for a Slack Connect participant from another organisation is this install's, not theirs. Raw ids, each full-matched against its shape (`\AT[A-Z0-9]{1,31}\Z`, `\AE[A-Z0-9]{1,31}\Z` or `""`, `\A[UW][A-Z0-9]{1,31}\Z`: verbatim the shapes Shared Crew's reader checks, pinned by `test_the_id_shapes_are_the_shared_crew_readers_verbatim`); a bot copy, Slack's origin-context copy or any malformed id leaves the key off. Plain data for Shared Crew's attribution: no access decision reads it. A reply that reaches a bound session through the ordinary linked-thread path (code channels off, or a failed channel lookup) is not a code-channel turn and carries no sender. |
| Sender line for the agent | `sender_label.sender_label`, written by `handler.route_linked_thread`; read by `sender_label.label_of` in the dashboard turn's prompt build | Every message the linked-thread route hands to a dashboard session (a code channel, a Conductor thread, a thread linked to a dashboard chat) stores `meta["slack_user"]`, one line, on its user row and on its queue entry. The line is `<display name> (Slack id <id>, <role>)`: the name the event route resolved (cached name, `users.info`, `slack.allowed_users`; carried to the route in `midturn.Inbound.sender_name`, which a message drained from Slack's own queue carries on its own record that cannot steer), the id the route authorized, and `owner` or `shared user` from the route's own `is_owner` check. The name is NFKC-folded to one line of at most 64 characters with every bracket character (Unicode `Ps`/`Pe`) and control removed, and is left out when it is missing, is only the id (a failed lookup), matches an injection pattern or contains the words `Slack id`; a button answer has no event route behind it and names the id and role only. The turn that runs the text passes the line to `build_message(user_display_name=...)`, so it carries the `[CURRENT USER]` line a Slack turn carries. Each message keeps its own sender: queued messages merge only while the line is the same, a retry of the same request keeps the line, an edited queue entry drops it, and a message steers into a running turn only when that turn's own row (`slot._turn_row`) carries the same line or none (otherwise it queues and runs as its own turn). The route replaces a caller-supplied value and the dashboard send ingress strips one (`RESERVED_ROW_META_KEYS`). Text for the agent only: no access decision reads it. |
| Sender role line and `[SLACK SENDER]` block | `sender_label.turn_sender`, `sender_label.sender_block`, `sender_label.RULE_SENTENCE`, `turn_requester.row_sender_id`; `build_message(slack_sender=..., slack_door=...)`, passed only by `handler_runtime/turn.py`, `transport_dispatch.py` and the linked door in `dashboard/chat_turn/prompt_assembly.py`; `sender_label.channel_server_door`; `delivery_records.slack_sender_due` | While `slack.shared_access` is on and lists someone, a turn a Slack message opened says who sent it by role. The three Slack doors hand the builder the sender's Slack member id: the plain doors the id of the message they run, the linked door the id `turn_requester.row_sender_id` reads from the row (only when the row carries a stamped sender line, so a turn typed in the linked chat passes none; a row whose fields name two people passes nobody). The `[CURRENT USER]` line is then `<name> (Slack id <id>, <role>)` on every door, with `owner`, or `member` or `guest` from the people record (`slack/people.py`). The owner's line has no more. A listed person's line is followed by one rule sentence, and their `[SLACK SENDER]` block goes ahead of it when due: on their first message in the session, when the block changed, and in a new context window; the record counts only once the turn landed. A guest's block lists every saved line (`slack/permission_store.py`), their own and then the `everyone` lines, and the exact sentence to refuse with; a member's block holds no line. A listed person who cannot be looked up (off the list since the door admitted them), a store that cannot be read and a list over its limit give a guest's block with no line and a "cannot check" sentence, never the refusal. Any other sender a door admits, such as a trusted bot, is nobody's role and changes nothing. A new context window drops the session's records whoever opens its first turn. The block is built from the two records only and written after every scrub; a copy of its head or end in untrusted text is removed on every channel. With nobody listed the doors build the message they built before, and a turn no Slack message opened never carries any of this. A channel server's row (a Bot's own Slack app, `channel-host.md`) is the linked door's too, and carries where the host proved the post came from (`sender_label.channel_server_door`, passed as `slack_door`): the person was admitted by the Bot's own `allow_senders`, the owner's own post is not stamped, and the record is read only while that workspace passes `sender_label.record_workspace` at the turn, so a sender it does not name is a guest with no line. With nobody listed such a row is not stamped and changes nothing. A member's block on such a row does not promise a lesson saved as their tip: that turn's lesson save cannot name the member. The roles notice is not sent for such a row. Words for the agent: memory by role is held in code elsewhere, and what a guest may ask for is held by this block. |
| The owner's roles notice | `roles_notice.send_if_due`, called by the three Slack doors; its record is `roles_notice.NOTICE_RELPATH`, in the data home's `routing` folder | The first turn a Slack message opens while people are on the shared list sends the owner one Slack DM: everyone listed starts as a guest, first give each person a name on the Slack setup page, then say "move my permission lessons" in the DM. Sent once per data home; the record holds only that it went out, and deleting it sends the notice again. A process tries once, and the DM's two Slack calls share one short bound (`roles_notice._SEND_TIMEOUT_SECS`) because the turn waits for them: a DM Slack did not take in that time leaves no record, so the gateway's next start tries again; a record that cannot be read sends nothing. Nothing is sent or written while nobody is listed. |
| Judging an unmentioned reply | `events_inbound._unaddressed_reply` (read in `_route_message`, carried in `midturn.Inbound.unaddressed` and on a Slack queue entry's `unaddressed`); `handler.route_linked_thread`; `turn_entry._directive_reply_optional`; `sender_label.JUDGE_NOTE` | In a Conductor thread (`thread_runtime.conductor_thread_of`) that anyone besides the owner, or an unnamed author, has written in (`code_channel_exemption.others_wrote`), a typed thread reply that names this bot nowhere may be people talking to each other. Not such a reply: a thread's first message (`thread_ts` absent or equal to the message ts; a `!conductor` goal is marked addressed by `midturn.mark_addressed`), a DM, an `app_mention` copy or a code channel's directed message, a plain copy with `<@bot>` anywhere in it, a `!queue`/`!steer` word, a button answer, or any message while the bot's own id is unknown. Such a reply never steers into a running turn: it queues and runs as its own turn. Its turn runs with `_mirror_reply_only` (the queue entry carries `MIRROR_REPLY_ONLY_META_KEY`, which an edit drops and a drained batch keeps only when every entry has it): no "Thinking…" placeholder, no step list, and no outcome line for a quiet end. The prompt carries `JUDGE_NOTE` before the request, outside the send-once rules block. Its `nothing_to_do` is applied (`producer_reply_optional`) unless a person's message was steered into the turn (a channel one from its admission, `_turn_channel_narrowed`; a dashboard one once the session took it in, `_person_steered_turn`), so a turn the model judged not for it posts nothing in the thread. A retry of that turn (`_queue_recovery`) keeps the mark only while no person's message was steered into it; otherwise the retry is an ordinary turn that owes a reply. The dashboard send ingress strips a caller-supplied `MIRROR_REPLY_ONLY_META_KEY` (`RESERVED_ROW_META_KEYS`). A thread only the owner writes in, a mention, a patrol wake, a `[Worker report]` and an open ask keep their own rules; plain followed threads, a Channel Conductor, a Bot's thread, a DM, a code channel and a thread linked to a dashboard chat are not judged. |
| Dispatch from a code channel | `session_control_parts/code_channel_exemption.judge_code_channel` at the creator, session-control and work-ledger gates | The channel's recorded session may create, drive and close its own one-level workers and run its own ledger, on turns the owner or the channel's opener drove, in a workspace-internal channel, with only the published-fields projection reaching the channel; switch `slack.code_channel_dispatch` (off when unset; its sub-toggle under Code channels on the Slack Code card; a settings save that first turns Code channels on saves it on, and a stored value, an explicit off included, is kept). See [session-control: Code-channel conductor callers](session-control.md#code-channel-conductor-callers-the-second-exemption). The channel's share state (`audience.py`) is refreshed from the `conversations.info` read above. |
| Replies and status | `chat_runner._run_chat` mirror leg; `binding.mirror_post_thread`, `notify_turn_start/end`; `status` | Mirror posts and the stream omit `thread_ts` for a code channel's own session (`start_stream` omits an empty `thread_ts`). Turn hooks fire once per turn on every exit path; the built-in subscriber moves the channel to `processing` then `active` through its own `agent_sessions.status.AgentSessionStatus` instance (the one `setStatus` writer, `thread_ts=None`), gated on code channels rather than on thread agent sessions. A code-channel turn runs outside a Slack turn scope, so no keepalive is armed and Slack's one-hour timeout bounds `processing`. The gate is read live, so when `slack.code_channels` goes off mid-turn a settle to `active` (turn end or `settle_after_stop`) still goes through for a channel this driver left on `processing`, clearing Slack's loader; a `processing` write stays gated. |
| Stop | `agent_sessions.session_events.register_channel_stop_handler` (whole-channel Stops); `!stop` in the gate; the context bar's Stop (`actions.py`) | Stops the bound slot through `stop_slot_turn(escalate=True)`: a redelivered `!stop` is answered from `inbound_gate`'s per-message memory and a redelivered native Stop is dropped by its `event_ts`, so each call is a fresh press and a second one takes the escalation (the compaction escape included). A Stop declined because the session is compacting posts `COMPACTING_STOP_TEXT` in the channel. An idle channel's status is set back to `active`. It also stops the channel's helper agents and their sub-agents (see "What a Stop covers"). Every Stop (Slack's button, `!stop` and the bar's Stop) runs `routing._stop_bound`, the stop fence first (`surface.mark_stopped`). The bar's Stop is the same Stop as Slack's button: it is asked exactly the checks Slack's Stop event is (`session_events.admits`, then `handle_stopped`), none in front of them and none left out, so with `slack.code_channels` switched off mid-turn it still stops the running session. |
| Archive, unarchive, rename | `lifecycle.dispatch`, routed by `_on_event` (`channel_*` / `group_*` events, subscribed under `#@code_channels`) | Only a bound channel is touched, and nothing while the code-channels gate is shut. Events for one channel apply one at a time in delivery order (a per-channel lock taken before the first await), so an archive cannot land after the unarchive that followed it. An event with no workspace id, from a workspace `slack_gate.check_message_origin` does not admit, or not naming exactly the binding's recorded workspace (a binding with none matches nothing), is refused and SEL-audited. Archive stamps `archived_at`, unarchive clears it, rename sets `channel_name`; each applied change is audited as `slack.code_channel.lifecycle` and re-pushes the dashboard slot list. |
| Dashboard badge | `dashboard_view.with_code_channels`, applied by `DashboardState.serialize_slots` for a dashboard user or owner and by `serialize_slot_views` to the dashboard-user and owner frames | A bound session's slot row carries `code_channel` (`channel_name`, `status` = `archived` > `wrapped_up` > `active`, and `web_url` `https://slack.com/app_redirect?channel=…&team=…`, Slack's documented redirect that opens the desktop app when it is installed and the web client otherwise; empty unless the team and channel ids are well formed; only what the badge draws). Absent for an unbound session and for every session while the gate is shut; the gate is read first, and a store not yet read from its file yields no badge while it is loaded off the loop and the slot list re-pushed. Meanwhile every row that carries a Slack thread (`slack_linked`, or a Slack-born session's `slack_origin_thread_ts`) carries `code_channel_pending: true` instead, so the header draws no thread link on a session that may turn out to be a code channel's. It reaches a person's dashboard only: the bare list (`/api/stream` SSE, an app token's `GET /api/chat/slots`) never carries it and `filter_slots_for_app` removes it from an app token's WebSocket rows; within a person's views the member-principal row filter drops it with any row the member may not see. Withholding a field from audiences that never had it is not a per-request decision and these are the sidebar's high-frequency list reads, so it writes no SEL row of its own. The sidebar row (on its meta line, so the row keeps its height, and standing in for the row's connected-to-Slack mark so the row shows one Slack mark) and the session header draw a "Slack code channel" badge from it (`CodeChannelBadge.tsx`). |

The store (the file named by `STORE_FILENAME` in `slack/code_channels/store.py`)
decides which session a channel's messages run in, so it lives in the data
home's `routing` directory, which the
security floors already fence whole: refused to agent file tools on read and
write, masked in every sandbox and pre-created. `{}` reads as no records.

## Sessions View (`sessions_view.py`)

Shared data-collection and Block Kit rendering for recent sessions, used by three surfaces:

- **`/<command> sessions` slash command** — `_handle_sessions` in `events_slash.py`
- **`sessions` keyword in DMs** — `_handle_sessions_command` in `handler_runtime/dispatch.py`. Outside a 1:1 DM (a channel id that does not start with `D`: a channel, a thread in one, a group DM) it posts "Type `sessions` in a DM with me." and reads no session, because a post there is read by everyone in the room
- **App Home Tab** — 🧵 Sessions section in `_publish_home_tab` (split into "Main chat" and "Task runner" sub-lists)

The channel-neutral collection lives in `messaging/sessions_view.py`; `kiro_crew/slack/sessions_view.py` wraps it and renders the Block Kit, so both `events.py` and `handler.py` can import it at module top-level without forming a circular import. `sessions_view.py` depends only on `kiro_crew.messaging.sessions_view`, `kiro_crew.config.paths`, `kiro_crew.slack.blocks` and `kiro_crew.security` — it knows nothing about `events` or `handler`, which is what keeps the import graph acyclic.

All three surfaces call `await _collect_recent_sessions_off_loop(sessions, *, limit, kind, include_ended=False)` — the required entry point for async callers, which runs the synchronous collector `_collect_recent_sessions` in a worker thread via `asyncio.to_thread` — to read JSONL files under `~/.kiro/crew/sessions/`, classify them as `dashboard` (main chat slots), `taskrunner` (task runner steps), or `other`, and `_build_sessions_blocks(rows, *, for_home_tab=False)` to render them. The sync collector does unbounded-size transcript reads and is worker-thread-only: never call it directly from an `async def`. It pre-scans the directory (kind from the filename stem, rank from each candidate's line 0) and reads only the newest `limit` matching transcripts in full. A stateless cron job's per-run transcript (`cron_<job>_<run>`, `cron_service.identity.is_stateless_cron_run_key`) is left out in that pre-scan unless its line 0 says `cron_run: "tab"` (a `new_chat_per_run` run with its own chat tab), as session search leaves it out of its window (`history_search._searchable`): each fire writes one and the residue prune keeps each job's newest 20, so ranked by mtime they would take every slot. `include_ended` and the third skip reason are covered under "Ended rows leave the list" below.

**The rank is a session's last HUMAN turn, not its file mtime.** The key is `last_user_at` on the metadata line when the transcript carries one and `st_mtime` when it does not. mtime records the last WRITE, so a cron wake, a monitor loop, a subagent turn, an auto-title refresh or any bulk maintenance pass over the directory reorders the whole list although nobody read those sessions — and a pass that visits them in activity order inverts it outright, because the freshest session is rewritten first and ends up holding the oldest stamp. That is why the rank costs one `readline` per candidate rather than nothing: `stat` cannot answer it. Line 0 is always the metadata line, and a stamp that is missing, malformed, or not on a metadata line falls back to mtime instead of raising. A stamp that cannot be parsed must NOT rank: `transcript_sort_key` reports unparseable through its BUCKET and pairs it with a fallback epoch of `0.0`, so a rank taken from its seconds alone would pin the session to 1970 and bury it below every other row permanently. The file's mtime is a real instant, so a corrupt stamp costs the session its precision, not its place in the list. A decode failure is caught too, at BOTH read sites (`UnicodeDecodeError` is a `ValueError`, so an `except OSError` does not stop it): the rank read touches line 0 of every candidate, so one transcript of invalid bytes would otherwise raise out through the collector and render "Sessions unavailable" on every surface, on every scan, until someone deleted the file. So is a stamp that PARSES but cannot be resolved: `transcript_sort_key` resolves a naive value with `astimezone()`, which raises at the representable boundary (measured: `year 0 is out of range` for `0001-01-01T00:00:00`, `year 10000` for `9999-12-31T23:59:59`), and the unparseable path never sees those because they parse fine. Both the rank read and the writer's own fold guard the conversion, the writer per stamp so one bad row cannot abort a slot save.

`last_user_at` is derived in `dashboard/slot_persistence/metadata_line.py` (entry point `chat_persistence._save_slot_to_history`; see [history](history.md)), during the slot save, which already rebuilds the metadata line and already holds the window, so it costs no extra I/O. It is derived from the newest window row carrying `history.HUMAN_TURN_META_KEY`, folded MONOTONICALLY against the value on disk, and deliberately absent from `SLOT_OWNED_META_KEYS`: the window is bounded, so a save whose window has scrolled past the last user row derives nothing, and an owned key's absence would erase a real turn.

**The marker is an ALLOWLIST, and it has to be.** `role == "user"` does not mean a person typed the row: the gateway drives agent turns through the same shape, and `_ChatSlot.enqueue_or_run_prompt` appends `("user", prompt, "msg msg-u")` for an Issue Radar wake — identical in role AND in presentation class to a typed message. A reader that excluded the machine callers it happened to know about would be broken by the next one, silently, with background sessions displacing human-active ones. So the send paths a person actually reaches set the marker (`chat_handlers` ordinary send, `chat_delivery` steer, `channel_slots` channel turn projection, the `chat_runner` queue drain of a human-origin turn, and the Slack-to-linked-slot mirror in `slack/handler_runtime/finalize.py`) and everything unmarked simply does not count. An app token reaches `api_chat` as well, so the ordinary-send marker is gated on the same empty-`request_app` signal that handler already reads for `user_origin` and `turn_actor` — an app's send is not a human turn and must not advance the stamp. The steer marker is gated on `user_origin`, because the `session_send` peer steer reaches the same path with `user_origin=False`. Under-counting is the safe direction: a session with no marked row keeps ranking by `st_mtime`.

The slash command and keyword (which post via `chat.postMessage`) use the shared `blocks.session_task_card` builder. The Home Tab calls with `for_home_tab=True` and uses `section` blocks instead — Slack's `views.publish` API rejects `task_card` with `unsupported type: task_card`. Both paths keep the canonical `mc_session_resume_{key}` action ID handled by `interactions_sessions.py:_handle_session_resume`.

The Home Tab requests up to `slack.home_tab_sessions_per_kind` rows per kind (default 5, `_HOME_TAB_SESSIONS_PER_KIND`, also used for a value below 1) so both surfaces stay well under Slack's 100-block view limit. The slash command and keyword each request `slack.sessions_limit` rows, default 10 — the collector's own `_SESSIONS_DEFAULT_LIMIT`. A configured value below 1, or one that is not a number at all, falls back to that default INSIDE the collector: the read loop breaks on `len(rows) >= limit` before it opens a file, so a 0 would render an empty list forever, and an uncomparable value would raise inside each surface's try block and turn a bad number into "Sessions unavailable" plus an error audit. The guard sits at the one chokepoint every surface passes through, so no surface can skip it. The UPPER bound is Slack's own and therefore lives in the Slack module: `chat.postMessage` rejects a payload over 50 blocks, the message layout costs 3 blocks per row less the trailing divider, and 17 rows render exactly 50 (measured against `_build_sessions_blocks`, and pinned by a test that measures it rather than restating the arithmetic). So `_message_surface_limit` clamps the DM keyword and the slash command to `MAX_MESSAGE_SESSION_ROWS`; an over-budget payload is rejected WHOLE, so an unclamped `sessions_limit: 18` would render no list at all, which reads as the feature being broken rather than as one number being too high. The Home Tab is unaffected: it posts through `views.publish`, whose budget is different, and asks for `slack.home_tab_sessions_per_kind` per kind.

**At most `_HOME_TAB_COLLECT_CONCURRENCY` Home Tab collections run at once.** Every `app_home_opened` from an allowed user schedules its own publish (while `slack.home_tab_builtin` is on, see below) with no dedupe, and each collection reads up to `limit` transcripts on the process-wide default executor — shared with history appends, cron store writes and session storage. Ungated, a burst of tab opens fills that executor with multi-MB reads and unrelated `asyncio.to_thread` callers queue behind them. The gate wraps only the collection; the Slack API calls around it stay unserialized. It is created lazily rather than at import, because a module-level `asyncio.Semaphore` binds to whichever loop is current when the module loads and the gateway's loop does not exist yet.

**`slack.home_tab_builtin` off publishes nothing.** `_home_tab_builtin_enabled` reads it from the live shared config at each open; the loader (`_safe_bool`) reads any stored value other than `false` as on. While it is off, an open from an allowed user still writes its `slack.home_tab` audit row but schedules no publish, so a Home view the owner published with the same bot stays as published.

Each surface emits a SEL audit event for the data-access via `sel.log_api_access`:

- Slash command: `slack.sessions_slash_data_access` (caller = Slack user id)
- Keyword: `slack.sessions_data_access` (caller = session key)
- Home Tab: `slack.home_tab_sessions_data_access` (caller = Slack user id)

Sharing the builder also means the `sessions` keyword displays the same 🟢 active / ⚫ inactive marker as the slash command.

### Ended rows leave the list

`⏹️ End` (`mc_session_end_{key}`, handled by `interactions_sessions.py:_handle_session_end`) records a **dismissal** on the row's transcript: `closed: True` plus a `closed_at` epoch on the metadata line, written through `ConversationLog.update_metadata_if` and therefore mtime-preserving. `messaging/sessions_view._row_is_ended` reads that flag back and the collector leaves such rows out unless the caller passes `include_ended=True`.

Three details are load-bearing:

- **The record is written whether or not a session is live.** The soft remove above it only kills a process, and a cluttered list is mostly idle rows — for those the removal branch resolves no key and does nothing, so without the record End would have no observable effect at all.
- **The skipped row frees its slot.** Dismissed rows are skipped inside the read loop the same way empty and unreadable files are, so the list still fills to `limit` with live sessions instead of shrinking. The cost is one read per skipped row: with the *n* highest-ranked rows dismissed, *n* transcripts are read and discarded before the first kept row. Unlike the corrupt-file skips this is an ordinary state, so it is reachable in normal use; it is bounded by the directory, and `with_messages=False` reduces each such read to line 0.
- **`closed_at` is stamped after the teardown**, because consolidation and skill extraction write the transcript on the way out of an End. Nothing in this list compares it (see below); it is written because the dashboard's reader does, and a flag with no instant makes every close there permanent.

A live session outranks the flag, so a resumed conversation is listed immediately. `▶️ Resume` also clears the flag outright (`ConversationLog.clear_closed`), so the row stays listed once that process exits.

This is deliberately **not** the rule `dashboard/channel_slots._close_stands` applies to the same field. That one asks whether a channel conversation outran a closed tab and compares the close against the channel's last write. This one asks whether the user still wants the row, and background housekeeping — consolidation, skill extraction, an auto-title — writes the file without the user doing anything, so any write-based rule would put a dismissed row straight back at the top.

The opt-in is `sessions all` / `sessions ended` (DM keyword) and `/<command> sessions all` (slash). `sessions_view.SESSIONS_INCLUDE_ENDED_ARGS` is the one vocabulary, read both by `sessions_view.sessions_include_ended` and by `handler._is_sessions_keyword` — the matcher has to admit the argument or the message is never routed to the sessions handler at all. Opted-in rows render 🛑 in both the task card and the Home Tab layout so they are distinguishable from merely idle ones. The Home Tab has no argument surface and always uses the default.

## `!compact` Command (`slack/handler_runtime/commands.py`)

Triggers in-place ACP `/compact` on the current thread's session (`_handle_compact_command`):

1. Refuses when a turn holds the session (`sessions.try_acquire`) or the backend
   cannot compact (`compact_unsupported_backend`). A session the Kiro account check
   flagged is refused too and answered with `COMPACT_ACCOUNT_CHANGED_TEXT`
   (`sessions.is_retiring`), not the busy text (see [session](session.md),
   "Account-identity retirement")
2. Posts "Compacting context…"
3. Runs `messaging.commands.start_compaction(provider)`: `provider.compact()`
   bounded by `COMPACT_PROMPT_TIMEOUT_SECS` (120 s). For a backend that keeps its
   session (`keeps_session_on_unhelpful_compaction(provider)`, strands) the turn is
   cancelled before the bound's `TimeoutError` is raised (see [messaging](messaging.md)). Then
   `provider.wait_for_compaction(timeout=sessions.compact_wait_budget_secs())`
   (the `session.compact_wait_secs` budget)
4. Posts result (✅/❌, ⚠ on a timeout) + timing footer (no footer when `slack.show_timing_footer` is false)
5. On an exception: posts "❌ Compaction failed unexpectedly.". For every backend but one that keeps its session it then calls `sessions.discard_conversation(session_key)` — kills the session and drops only the resume sid, so the next message cold-starts. A backend that keeps its session (strands) keeps the conversation: `start_compaction` ended the turn, so nothing is wedged. The session-map ENTRY survives, keeping the thread↔session linkage `get_session_for_thread` routes later replies through; `destroy` here would fork the thread into a fresh session with none of its context. Housekeeping never removes a channel identity (see [session](session.md))

## Wedged-Session Recovery (`AcpPromptBusy`)

When kiro-cli reports a prompt is still in flight ("already in progress" — a tool stall, timeout, or message race), `AcpClient` raises `AcpPromptBusy` (`acp/transport_errors.py`, re-exported by `acp/client.py`) with a friendly "I'm still processing a previous request… it clears on its own once the stale turn expires" message. `handle_message`'s turn body (`_run_turn`) catches it and auto-resets the wedged session via `sessions.reset(session_key)` so the next message cold-starts cleanly, then records the failure (the reset itself is best-effort — a reset failure is logged, not raised). The message deliberately names no command: the auto-reset above is what recovers the session, so the text has nothing to ask the user for (`!restart` would be wrong here: it is Slack-only, owner-gated, and restarts the gateway rather than the session -- see `common/error-handling.md`).

## OPTIONS Buttons (`format.py`)

LLM responses ending with `[OPTIONS: choice1 | choice2 | choice3]` are rendered as a card of one-click Block Kit buttons:

1. `extract_options()` parses the `[OPTIONS: ...]` tag from the response text
2. Tag is stripped from the displayed message
3. `build_options_blocks()` creates one plain button per choice (max 10, five to an `actions` row; more wrap into a second row; choices past 10 are listed numbered in a context block to answer by typing). A label over 75 characters is cut with `…`; the button `value` keeps the full choice. The last row ends in an unstyled **Choose several…** button (only when there are two or more choices; on a row of its own when the last row already holds five, so a 10-choice card keeps all ten). Every row carries the staleness token in its `block_id`; rows after the first add a `~<row>` suffix (`outbound.options_row_block_id`), which `decode_options_token` reads past.
4. A button click → `_handle_options()` → `_answer_options()`. **Choose several…** → `_open_options_several()` opens a modal of checkboxes (option values are indices; the card is held under a nonce by `outbound.remember_options_several`), and its submission → `_handle_options_several_submission()` → `_answer_options()` with every picked index.
5. `_answer_options()` is the one answer path: the staleness check (the asker's newest SPEECH row against the token's, `ConversationLog.last_speech_row_ts`, so a compaction or watchdog-recycle notice appended after the answer never supersedes the card), then the edition message gate (`message_gate.turn_admitted`; a refusal claims and edits nothing, so the card stays answerable), then the once-only claim under the message's edit lock, then the in-place edit that replaces the card's rows with `✅ <@user> chose <choice>[, …] · <time>` (`build_options_answered_blocks`; each choice in full, or each as its button showed it when they do not all fit into the line), then the turn: the chosen button values joined with `, `, with an `[OPTIONS multi-select: …]` context entry, started through `_start_interaction_turn` so a message typed while it runs is queued and dispatched when it ends (see "Message Queue" above). A superseded card is struck through and an already-answered one left alone; either way the clicker gets a private "Already answered." and nothing is sent.
   The turn runs with `interpret_commands=False`, as on the transport channels: the model-authored choice reaches the agent, or the linked slot, as the answer, never as a `!` command, privacy modifier or keyword command (`status`, `sessions`, `spawn`, `run`, `cron`). A linked slot gets it with `_commands_off` and `_expansions_off` (idle) or `COMMANDS_OFF_META_KEY` and `EXPANSIONS_OFF_META_KEY` on its queued entry (busy or paused), so the slot never runs it as a `/` command and never expands its `@prompt`, `$skill` or leading quick-prompt (`/plain`, a `slash_command` prompt) token; the label reaches the agent word for word, a recovery retry keeps both marks, and a typed message expands as before. A tap in a thread with no linked slot is sent as written too: its own turn builds the prompt with `quick_prompts` off (`build_message(quick_prompts=turn.interpret_commands)`, since commands-off reaches a Slack turn only from these presses), so a leading quick-prompt token reaches the agent word for word while the same text typed still expands.
6. Authorization is the dispatcher's allowed-user check for a click; the modal submission re-checks the same `is_allowed_user` and the `channels` governance gate before answering.

Action IDs: `options_choice_<i>` (a choice), `options_several` (the **Choose several…** button, or the ⋯ overflow menu item on a card posted before the button replaced it: both open the same modal); modal callback `options_several_submit` (with `notify_on_close`, so Cancel frees the held card). A Send press on a checkbox card posted before this card replaced it (`options_submit`) gets a private "This card has expired"; its checkbox ticks (`options_checkboxes`) are ignored. When an OPTIONS card ends the footer, the Link to Dashboard button gets its own row, so answering the card leaves it in place.

**Where the timing footer lands.** A streamed reply with no `[OPTIONS]` hands the footer to `chat.stopStream`'s `blocks`, so it renders at the bottom of the answer message (`finalize.py::seal_stream`, called from `_AnswerStream.seal` and `SlackRenderer.on_done`). Every other turn posts it as its own message: an OPTIONS turn (the next turn strikes the card with a `chat.update` on that ts), a footer holding only the Link to Dashboard button (`slack.show_timing_footer` false: it has no text the read-back could confirm), a reply that did not stream, a footer seal Slack refuses (`message_not_in_streaming_state` after the stream's 10 minutes; the stream is then sealed bare), and on the native path a sealed stream that a `chat.update` rewrites (a redaction overwrite or a stream demoted at the seal). A finished turn shows exactly one footer, or none when `slack.show_timing_footer` is false and no control rides it.

Beyond the reply-finalization path in `handler_runtime/delivery.py`, two other Slack delivery paths also render `[OPTIONS: ...]` as buttons: the dashboard `send_message` MCP tool (`api_send_message` in `dashboard/handlers/messaging.py`) and cron subagent delivery (`_deliver_cron_response` in `gateway_runtime/result_egress.py`). Both call `extract_options()` / `build_options_blocks()`, skip the tag parse when the caller supplies explicit `blocks` (those own their own layout), and wrap the follow-up options post in `try/except` so a failed options post never fails the primary message.

### Inline action values (`action::`)

`action::` is an inline-action **value** protocol inside legacy OPTIONS controls, not a general Block Kit routing protocol. Its source surfaces are a message card and the App Home tab. `slack.interactions.dispatch` calls `_handle_options` only for action IDs carrying `OPTIONS_ACTION_PREFIX`, which `slack.format` defines for OPTIONS choices; every other action ID reaches the tool-approval fallback when the interaction supplies a channel and message. `test_unknown_action_id_falls_through_to_tool_approval` locks that fallback. A Home-tab click (`view.type == "home"`) on an element of the action-button shape described below is matched before the dispatcher's OPTIONS gate, by `_is_home_tab_action_button`, and routed by `_handle_home_tab_action` into the clicker's DM with the bot; this is a contract for owner-built Home views ([decision](../../decisions/2026-11-14-a-slack-home-tab-action-button-starts-a-new-thread-in-the-owners-dm.md)). Every other Home-tab click keeps its path: a numbered OPTIONS button, **Choose several…**, the `_done_` marker and an `action::` action ID stay no-ops there, because the payload carries no channel and no message.

Two gates run before any handler: `is_allowed_user(user_id) or is_shared_user(user_id)` on the dispatcher, and `channel_inbound_permitted("slack")` for OPTIONS interactions. Both are load-bearing because the action value becomes agent-visible context and a routed turn. A Home-tab action button is the owner's only: the dispatcher admits a `slack.shared_access` person for card answers, so `_handle_home_tab_action` asks `is_allowed_user(user_id)` itself and refuses anyone else with an `owner-only action` denial row; then, in this order, `channel_inbound_permitted("slack")`, `open_dm(user_id)` and `channel_refusal(<the DM id>, operation="slack.interactive", caller=user_id)`; the dispatcher's OPTIONS gate is not evaluated for it, because `channel_refusal("")` would refuse the empty channel under a channel-id allow list such as `["D*"]` and write a misleading denial.

An `OPTIONS_ACTION_PREFIX` element whose action ID is NOT a numbered card button (`options_choice_<digits>`) and whose `value` starts with `action::` enters the action branch of `_handle_options`. A numbered button is a choice on an OPTIONS card and always answers through `_answer_options`, whatever its value says, so a choice the model wrote as `action::…` cannot skip the staleness check, the once-only claim or the asker pin. The remainder of `value` is an opaque payload — the handler neither parses nor requires JSON — and the visible label comes from `action["text"]["text"]`, falling back to the selected overflow option's text. `_route_action_to_session` then asks the edition message gate (`message_gate.turn_admitted`; a refusal edits and posts nothing) and performs the shared delivery:

1. Redact credentials, inside URLs too, from the label, then attempt to replace matching elements in the source message with a context label. A Home-tab click has no source message, so nothing is edited.
2. Post the redacted label as a visible reply in the source thread. A Home-tab click posts it as a new top-level message (`thread_ts=None`) in the clicker's DM, so each click starts another thread there. A failed post aborts routing, so an agent turn never runs without its visible Slack message; `test_post_message_failure_aborts` locks that ordering.
3. Redact and bound the payload per `_ACTION_PAYLOAD_CAP`, record the Slack access event, and build an `Action button clicked` context entry.
4. Call `slack.handler.handle_message` with the source message's `thread_ts` (`None` for a Home-tab click, so the reply threads under the posted label), the new reply timestamp, the visible label, `action_context` and `interpret_commands=False` (the label is model-authored, so it never runs as a command).

`ContextBuilder.build_message` appends a non-empty `action_context` ahead of the message text, so the payload arrives as context rather than displayed verbatim in the thread (`test_redaction_applied_to_payload`). In a bound code channel the answer is pinned to the channel's own session (`routing.action_answer_slot`) and its label posts top-level; that delivery goes through `maybe_route_linked_thread(turn_context=...)`, which seats the payload (marker-neutralized, framed as content rather than instructions) as the slot's pending context when the session is idle, so the row and the echo show only the label, and drops the entry when that turn's task ends without taking it (a Stop during admission, a command label, a refusal), so no later turn inherits it; when the session is busy it is appended to the queued entry's text. The source-message update is best-effort: `_route_action_to_session` logs and continues when `update_message` fails, so a successful route does not guarantee the original button was visually replaced.

`_mark_button_clicked` walks every `actions` block; for each block containing the supplied action ID it removes every matching element, inserts a `context` block holding `✓ {label}` immediately before that actions block, and omits the actions block once no elements remain. Blocks without a matching element survive untouched. The identifier match is the load-bearing link between Slack's interaction payload and the rendered message, so an action ID reused across separate actions blocks produces one context label per matching block. `TestMarkButtonClicked` covers replacement, no-match input, and empty-block removal.

`_handle_options` also carries a direct-handler branch for an `action_id` beginning with `action::`: it parses the suffix as a JSON object, obtains a selection through `_extract_selected_value` (which handles `selected_option`, date, time and datetime fields), adds `selected_value`, derives a label from `placeholder.text` plus the selected display text, and routes through `_route_action_to_session`. Malformed JSON or a non-object payload stops the branch without routing. **That branch is not reachable through the Slack dispatcher** — `dispatch` forwards only `OPTIONS_ACTION_PREFIX` action IDs, so an `action::` action ID falls through to `_handle_tool_approval`; `test_extended_element_happy_path` and `test_bad_json_in_action_id_no_crash` (malformed and non-dict JSON) exercise `_handle_options` directly. An element with an `OPTIONS_ACTION_PREFIX` action ID whose selected value starts with `action::` enters the value branch instead, where that value is the opaque payload and no base JSON object is merged with `selected_value`. Agents must not treat `action::` in an extended element's `action_id` as an available Slack protocol.

`test/test_action_interactions.py` covers the direct action-handler path, payload redaction, audit logging, the block-transforming helpers and the Home-tab route (`TestHomeTabActionButton`); `test/test_slack_interactions_coverage.py::TestDispatchPayloadParsing::test_unknown_action_id_falls_through_to_tool_approval` covers the dispatch boundary that excludes arbitrary action IDs.

## Messaging Transport (`messaging.use_transport`)

A channel-neutral dispatch path that replaces the native `handle_message` stream loop with a shared `SlackTransport → TurnDriver → SlackRenderer` pipeline. Gated by `messaging.use_transport` (`MessagingConfig`, default `True` in KiroCrew — the transport abstraction is the canonical path; set `false` to fall back to the legacy native handler — `config/loader.py`). When the flag is on, `events.py:_route_message` routes the message to `handle_message_transport`; when off, nothing in the live gateway path imports the transport (it is purely additive).

- **`SlackTransport`** (`slack/transport.py`): wraps `SlackClientOps` in the neutral `MessagingTransport` contract (dependency direction `slack → messaging`; the `messaging` package never imports Slack). `authorize()` is **deny-by-default** over the allow-list it is built with (the owner roster; spool replay adds the listed shared IDs, see Shared access below) — an empty allow-list authorizes nobody, and it SEL-audits **every** rejection (`operation="slack_transport.authorize"`, `outcome="denied"`), including empty/missing `user_id`, so the deny-by-default control is observable.
- **`TurnDriver`** (`messaging/driver.py`): channel-neutral turn loop converting provider `AcpEvent`s into abstract `OutputEvent`s. Approval ladder mirrors the native `APPROVAL_*` contract — `APPROVAL_AUTO` / `APPROVAL_TRUST` (approve all), `APPROVAL_TRUST_READS` (approve `tool_kind == "read"`), `APPROVAL_INTERACTIVE` (deny-by-default unless the injected decider approves). Two injected predicates keep the driver channel-neutral: `auto_approve_tool` (the `spawn_run` / `auto_approve_subagent_spawn` hook predicate) and `auto_approve_session` (per-session Trust). Interactive buttons are rendered only when a decider is present — without one, `_approve()` denies by default so posting buttons would leave dead controls.
- **`SlackRenderer` + `SlackApprovalDecider`** (`slack/renderer.py`): renders abstract output onto a Slack thread and holds the underlying `SlackClientOps` so the dashboard→Slack mirror keeps working. Approval buttons use `mc_tool_approve_` / `mc_tool_trust_` (per-session Trust) / `mc_tool_deny_` action prefixes. `SlackApprovalDecider` maintains a process-global `_REGISTRY` keyed by request id so the module-level interaction handler can `resolve_global()` a click without a direct reference to the per-turn decider; `session_for()` maps a click back to its session for per-session Trust. The decider is **deny-by-default** — it `wait_for`s the button future and returns `False` on timeout.
- **`handle_message_transport`** (`slack/transport_dispatch.py`): agent resolution order is thread override (`!agent`) → per-channel override (`slack.channels.<id>.agent`) → configured default → canonical `"kirocrew"` (`_DEFAULT_KIROCREW_AGENT`); a per-channel name that is a Kiro Crew agent record is collapsed to its `kiro_agent`, `crew_agent` and workspace `cwd` as described under "Per-channel agent override". The final fallback matters: without it an empty `agent.default_agent` makes kiro-cli launch its bare built-in default with no `kirocrew-core` server, so `spawn_run` would be missing. Before the turn, after the privacy modifiers and ahead of the keyword commands (the native order), the message goes through `_route_bang_command` on the mention- and modifier-stripped text: `!compact`, every `!` command and `/agent <name>` are run, denied or answered there with the native sender gate (owner-only, except `!compact`, `!dashboard`, `!stop` and `!title`, which allowed users may also run; each denial SEL-audited) and never reach the model, and a `!ta` / `/agent` thread override set this way is the one the thread's next turn resolves. Fires the ack reaction + working status before the (cold-start) session acquisition, matching native ordering. After a finished turn it runs the voice reply native delivery runs (`_reply_by_voice`, through `speak_finished_turn` in `slack/transport_voice.py`), speaking `SlackRenderer.delivered_text` into the conversation the answer went to; `had_voice_input` reaches it on the immediate call, both session queues and `_dispatch_queued` ([voice-streaming § Slack voice replies](voice-streaming.md#slack-voice-replies)), and a thread's `!voice on` opts it in as on the native path. A failed turn posts `_transport_error_text`: a classified backend `AcpError` (one Kiro Crew worded for the user, marked by `user_worded`, or the `AcpPromptBusy` type; a retryable one too, for example a throttle or a usage limit) is shown as its own reason under the native path's `❌` prefix, decided by `agent_sdk.drivers.acp_vocab.is_user_worded_failure` (so the transport module never names the ACP classes), redacted for local paths and for credentials as Slack displays the text (`_display_safe`, so a key split by `*`, `_` or backticks is caught) and truncated to 1000 characters like the `UnknownMemoryStore` refusal; an unclassified `AcpError` (the formatter's fallback that passes the provider's own text or the raw error dict through, a child exit with its stderr tail, a shutdown notice), timeouts, process deaths and non-ACP faults keep the generic retry text. The exceptions are a host that can start no agent, which gets the fixed `host_sandbox_refusal.CHANNEL_TEXT`, and the runtime's `AcpScopeAdmissionTimeout`, a non-ACP timeout whose text is always the fixed diagnosis from `scope_admission.timeout_message`, so it shows that diagnosis under the `❌` prefix.
- **`_resolve_approval_mode(orch)`** (`events_queue.py`): the single per-message chokepoint that folds runtime YOLO (owner-toggled `/kirocrew yolo`, TTL-capped `safety_override`) into `APPROVAL_AUTO`, evaluated fresh each message. A turn a click or modal starts (an OPTIONS choice, an `action::` button, the "Choose several..." and Forward to Agent submissions, a review-mode revise) takes the same configured mode through `_configured_approval_mode(orch)`, the resolver minus the YOLO fold: those turns run on the native path, whose permission ladder checks live YOLO per request, so a timed YOLO ending mid-turn stops auto-approving instead of riding a mode captured at the click. The transport `TurnDriver` only sees this resolved mode, so both the native and transport paths honor the runtime toggle consistently rather than an unconditional auto-approve. Every mode but `auto` resolves to `APPROVAL_INTERACTIVE`, which is deny-by-default unless a decider approves. `agent.approval_mode` itself defaults to `auto`, so a gateway with no `--approval` flag and no configured mode auto-approves every channel tool call the PreToolUse gate allows.

## Tool Approval Flow

1. ACP sends `permission_request` event during streaming
2. `events_queue.py:_resolve_approval_mode()` evaluates runtime YOLO, then the CLI `--approval` override, then `agent.approval_mode` read live at each message (`approval_mode_live.configured_approval_mode`); only `auto` yields `APPROVAL_AUTO`, otherwise it yields `APPROVAL_INTERACTIVE`. The unset `agent.approval_mode` is `auto` (`AgentConfig`), so that is the default; the flag replaces it, and each of its values (`reads`, `yolo`, `interactive`) yields `APPROVAL_INTERACTIVE` here, so a Slack channel turn under `reads` or `yolo` asks as under `interactive`; those two auto-approve on the background approval path (`slack/gateway_runtime/turn_approvals.py`). Native and transport dispatch both use this chokepoint, preventing an operator policy from being silently bypassed. The mode is the same for every sender: a listed shared user's turn gets the owner's mode, so under `auto` or an active `!yolo` their tool calls are approved without a prompt (by design, `docs/request-for-change/rfc-slack-shared-access.md`). The owner's session Trust does not cover them, and they cannot toggle `!yolo` or change the mode.
3. Handler posts a Block Kit message with ✅ Approve / 🤝 Trust session / 🚫 Reject buttons in a DM, and ✅ Approve / 🚫 Reject in a group channel, with one intentional exception: a Slack Code channel's own session also offers the owner-only **Trust this channel**, behind a confirmation, and only the owner (by identity) can change that channel's approval mode (`docs/request-for-change/rfc-slack-code-channels.md` §3.4); there is no YOLO button (YOLO is owner-only via `!yolo on`) (`_request_approval` in `slack/handler_runtime/permission_ladder.py`; the blocks are `_build_approval_blocks`, `slack/handler_runtime/approvals.py`). Every card, a DM's or a group channel's as well as a code channel's, mrkdwn-escapes its agent-authored text (title, purpose and tool input, `format.escape_mrkdwn`) and swaps a literal code fence in the input for `CODE_FENCE_STAND_IN`, so the input cannot close its code block or carry a `<!here>`/`<@U…>` entity. When the request's MCP identity is proven (`messaging.renderer.trusted_mcp_identity`: `mcp_identity_trusted` and a server name), the footer names the server and tool beside the title (`mcp_identity_text`, `MCP tool: *<server>* / *<tool>*`, a thin wrapper over the channel-neutral `messaging.renderer.mcp_identity_line` every channel's approval prompt names its server through), because the title is model-authored and does not say where the call goes. The dashboard mirror (`post_linked_approval`) is passed the permission event's identity fields and builds the same card, its title led by what a yes covers when Trust keeps it for the session (`chat_turn/override_card._session_card_lead`), and the transport card draws the same line
4. `events.py` routes `interactive` Socket Mode event to `interactions.dispatch()`
5. Approval/rejection sent to ACP, streaming resumes or stops
6. Approval button message replaced with outcome text
7. Timeout — steers an in-band approval-timeout notice into the running
   turn (`deny_notice.steer_refusal_notice`: capability-gated, cause
   `approval_timeout`, bounded by `constants.STEER_NOTICE_BOUND_SECS`,
   best-effort), then auto-rejects. The model is told the prompt expired
   unanswered instead of reading kiro-cli generic denial text as a human
   refusal (the dashboard does the same). Both Slack paths do this: the
   native `_request_approval` arm (window from the shared
   `dashboard.turn_dispatch.tool_approval_timeout_secs()`) below, and the transport path, where
   `SlackApprovalDecider` records `last_deny_cause = approval_timeout` on
   expiry and the channel-neutral `TurnDriver` steers it before `reject_tool`
   (see the messaging spec's approval ladder).
   On the transport path the turn goes on after 30 s and the card outlives that
   window (messaging spec, *Cards that outlive the wait*); the native path waits
   the window out.

### Claim-winner invariant (timeout arm ↔ `handle_interaction`)

The pending-approval registry entry is claimed with `pop(key)` BEFORE any
await, on both sides:

- `_request_approval`'s timeout arm pops first; only when it wins the claim
  does it steer and answer the wire (`reject_tool`). A lost claim means a
  click owns the answer; the arm then awaits the click's real outcome via the
  shielded waiter future until it resolves -- no bound, no fabricated
  rejection, nothing on the wire. Every way the click can end resolves that
  future: its approve/reject completes, its write raises (the click
  self-answers the wire), or a backend that stopped reading stdin is torn
  down by the ACP tool-stall watchdog, which raises out of the parked write.
- `handle_interaction` pops at lookup. If its `approve_tool`/`reject_tool`
  raises after claiming, it answers the wire itself (`_reject_orphaned_tool`)
  and resolves the waiter — a timeout arm that already returned can never
  claim again.

Exactly one side ever answers a given `request_id`: a second answer lands in
the ACP client's popped-options cancelled-outcome fallback, which cancels the
whole turn. Every fallback rejection that reaches the wire is recorded in the
SEL audit trail by `_reject_orphaned_tool`. Editors of either function (both in
`slack/handler_runtime/permission_ladder.py`) must preserve this contract.

### Deny with reason (transport card)

On the socket transport path, a request that takes a reason (KAS's one-time Deny,
`AcpEvent.takes_rejection_reason`) gets a fourth button, **Deny with reason**
(`mc_tool_reason_<key>`, carrying the card's own token), after Deny. Deny stays one
click, and every other card is byte for byte the three buttons it was
(`slack/approval_blocks.build_approval_blocks`). Relay mode always keeps those three
buttons because `views.open` is not a relay method, so it cannot open the reason
modal. The press (`interactions_approvals._open_deny_reason_modal`) opens that modal
in socket mode (`slack/approval_reason.deny_reason_modal`: one required box of at
most `REJECTION_REASON_MAX_CHARS`, English like every Slack card string).

Approve, Trust and Deny keep the press gate in `interactions.dispatch`, including
its audit rows and private notices. Deny with reason does not move that gate. Its
press first passes dispatch's access and code-channel checks, then calls the
synchronous decision `interactions_approvals._refuse_transport_answer`. The modal
submit calls the same decision after its own awaited checks. The decision admits
an allowed or shared user, admits a shared user only on their own turn's prompt,
and refuses a shared user whose code channel is owner-only when the caller supplies
that check's result. It returns the refusal cause and writes its audit row. The
caller sends the existing private notice afterward. The modal open and submit also
check that the prompt still waits before applying the requester-only reason rule
(`_refuse_reason_from_non_requester`, which tells anyone else
`REASON_ONLY_REQUESTER_TEXT`). On a shared user's turn only that user may give a
reason. Their sender Trust keeps answering the turn's calls, so another person's
words never enter it, and the owner's plain Deny still works.

The submit (`_handle_deny_reason_submit`, callback `mc_tool_deny_reason`) cleans the
reason with `rejection_reason_text`, refusing one that is not text or is over the
cap. It awaits the shared user's code-channel check first (`shared_user_refused_here`)
and the channels policy for Slack last (`channel_inbound_permitted`, an off-loop
read), so the policy that decides whether the words reach the agent is the newest
answer. Every check that needs no wait runs after that last await, in one
synchronous step with the settle. The step reads the stored binding again
(`shared_user_refused_in`, which the code-channel check loaded), so a channel unbound
during either wait refuses its opener and the card stays open. It asks the policy for
this channel (`channel_refusal`): a refusal keeps the words out, and the submit
still denies as a plain Deny does, with no reason
(`with_reason=dropped_channels_policy`). A channels policy that drops Slack during
the code-channel check does the same. Then it runs `_refuse_transport_answer`,
checks that the prompt is pending, applies the requester-only reason rule, settles
the Deny and hands the reason to the decider with `keep_person_reason`. A person
removed from `slack.shared_access` or refused by the code channel settles nothing. The audit result, private notices and card
update follow that step. Only the submit that settles the wait keeps the reason,
so the waiter the settlement wakes finds it. A submit that settles nothing
(another person answered while the modal was open, a second modal lost the race,
or the card is stale) keeps no reason, so the winner's stands, and leaves the card
as it is. Only the submitter is told privately that it is not waiting. The
`TurnDriver` sends the reason with the reject (`deny_notice.decider_reject_kwargs`,
see [messaging](messaging.md)); a submit that comes after the turn went on is too
late for that reject, so the late answer the agent is told quotes it instead
(`late_cards`, "They wrote:").

The card then reads `🚫 Denied`, the SEL row is `slack.transport_tool_approval` with
`with_reason=1`, and the reason itself is never logged or posted. The native path's
card (review-mode channels, `messaging.use_transport=false`) and a linked chat's
mirrored card offer no reason, and no Slack card offers Remember this: the lessons
route names a writer only for a dashboard actor or a turn initiator.

## Session Management

See `session.py` module spec. Each Slack thread_ts maps to a separate AcpClient instance with idle timeout cleanup.

### Message Queue

Messages arriving while a session is busy steer the running turn (↪ reaction) by default; one that is queued instead gets a ⏳ reaction and is drained FIFO after each handler completes. See [Message Queue](#message-queue-session_partsclaimspy--eventspy--events_queuepy--events_inboundpy) above.

### Startup

`start_pool()` creates the background session for cron/heartbeat on backends without a shared runtime; on the shared-runtime backend (`kiro`) it is created on its first turn instead. Chat sessions cold-start on first message — no warm pool, no MCP reset hack.

## Live configuration

`GatewayOrchestrator` is the process's channel host, so it owns four config
appliers (channel restart, Slack, default agent, and the
`session_environments.*` applier), registered in `_register_config_appliers` on the shared `ConfigWatch`
(the appliers' callbacks, `restart_channel` and the boot re-hoist are
`slack/gateway_runtime/channel_lifecycle.py`; the hoists and the registration are
`slack/gateway_runtime/channel_boot.py`)
(`config/live.py`). The `Subscription` objects are kept on `self._config_subs`
because the watcher holds a bound method WEAKLY — an orchestrator a test builds and
discards must not pin itself into the registry. See
[messaging](messaging.md) § Live configuration for the shape every channel shares.

### The hoist is one function per channel

Boot reads each channel's enable flag, credentials and options out of the config
and onto the orchestrator (`_wecom_enabled`, `_telegram_bot_token`, and so on)
before `_start_channel_transports` runs. That work is one
`_hoist_<channel>(cfg, creds)` per channel — `_hoist_wecom`, `_hoist_telegram`,
`_hoist_weixin`, `_hoist_whatsapp`, `_hoist_feishu`, `_hoist_discord`,
`_hoist_webex`, `_hoist_imessage`, `_hoist_teams` — called from `__init__` in
roster order. One function per channel is what makes a reconnect possible at all:
`restart_channel` re-runs exactly one of them against a fresh config instead of
re-deriving every channel's state, so restarting Telegram cannot disturb Discord.

### `restart_channel(channel_type, *, cfg=None)`

The in-process equivalent of a gateway restart for ONE channel, in boot's order:
bounded close of the old handle (`registry.shutdown_tasks`), drop the handle, its
legacy `_<channel>_client` mirror and the dashboard's `<channel>_connected` flag
(the old client's start published it and most clients never report their own
shutdown), re-run that channel's hoist against `cfg`
plus a fresh credential read off the loop, re-evaluate the `channels` governance
gate and the readiness badge, then `desc.start(orch)` and store the new handle. A
channel whose new config disables it, leaves it uncredentialed, or is denied by
policy ends CLOSED with its badge explaining why — exactly as it would after a
real restart.

The channel's section on `self._cfg` is replaced with `cfg`'s, because the
`maybe_start_*` factories and the dispatchers they build read their allow-lists
and options from `orch._cfg.<channel>`; without that the restarted transport would
authorize against the boot-time roster. The close, the hoist and the publish of
the new handle run under `_channel_restart_lock`; the connect between them does
not, so a disable's inline close is never queued behind a slow connect, and the
per-channel restart generation (bumped by every close) decides whether the
connected client is published or torn down as superseded. A superseded start
also takes back what its factory already published -- the transport
registration on `DashboardState.channel_transports` and the legacy
`_<channel>_client` mirror -- by identity only (`_forget_superseded_start`),
so a closed transport never keeps answering `get_channel_transport` while a
newer start's registration is left alone.

`_on_channel_config_change` decides when to call it: a channel restarts only when
a changed path names one of its descriptor's `boot_keys`
(`registry.changed_boot_keys`, `messaging/registry.py`). Live fields of the same
section — allow-lists, thresholds, render toggles — are applied by that channel's
own applier without a reconnect, so a change touching only them leaves the socket
alone. Before `_channel_transports_started` the applier raises `ConfigDeferred`
instead of restarting, because the boot loop starts every channel from the hoist
and a restart there would race it; the watcher keeps the paths stale and re-runs
the applier every tick against its CURRENT snapshot, so the first tick after
`start_channels` flips the flag performs the restart the edit asked for. The boot
loop itself never calls the applier: a replay outside `ConfigWatch._apply_one`
would skip the degraded check, and a document with a discarded channel section
retained during the window would then raise straight out of boot instead of
being deferred. That deferral
covers boot keys only, so live fields
edited in the same window — an allow-list revocation between the watcher arming
at dashboard init and the transports starting — are covered differently: the boot
loop re-hoists every bootable channel from the watcher's CURRENT snapshot
(`_adopt_channel_sections_from_watcher`) before the enabled census, so a channel
switched on in the window is started at all, and then re-hoists EACH channel
again (`_adopt_channel_section_from_watcher`, the `before_start` hook of
`registry.start_channels`) synchronously, immediately before that channel's
factory. The second pass exists because channels start one after another and a
connect can take seconds: a revocation that lands while an earlier channel is
connecting has no applier yet for a channel that is not constructed, and a single
read at the top would have left the later channel building from a document the
earlier connects had let go stale. The hook is synchronous and every
`maybe_start_<channel>` constructs its dispatcher — which subscribes to the
watcher — before its first await, so nothing can be dispatched between that read
and the channel's own subscription. A snapshot whose
channel section is degraded leaves the boot copy alone — fail-closed, like every
applier. The whole-config marker alone does not: the snapshot never carries a
torn document's defaults (the watcher keeps the previous values while the file
does not parse), so on a snapshot `*` is the loader's process-long memory of a
repaired tear, and refusing on it would freeze the roster until a restart.

### The Slack applier

Slack is deliberately NOT in the restart loop. Its socket client is owned by
`_connect_slack` under the `channels` governance gate (a deny must DROP the
client), and its tokens live in the credential store rather than `config.json`, so
no `slack.*` write can change the connection. `_on_slack_config_change`
(subscribed on `slack` + `messaging`) reconciles everything else in place:

- `slack.tracking_channels` / `slack.open_channels` → the orchestrator's sets AND
  the `handler` module globals, mutated IN PLACE so the Slack-native modal, which
  edits those same set objects, and a CLI write converge on one set rather than
  two that disagree. A channel this puts back while an owner's remove of it is
  still saving stays refused by `is_tracked_channel` until that save returns.
- `slack.channels` / `slack.dm_activation` / `messaging.*` / `trusted_bot_*` /
  `home_tab_builtin` / `home_tab_sessions_per_kind` / `forward_to_agent_callback`
  → the shared config
  object every Slack read reaches through `handler.slack_cfg()`, updated
  section-by-section in place so `orch._cfg` and `handler._orch_cfg` cannot
  diverge.
- `slack.reactions` → `handler.refresh_phase_emojis`, which rebuilds `_PHASE_EMOJIS`
  in place; the read sites call `phase_emojis()` rather than the module global,
  so a reaction rename lands on the next status update.
- `slack.observe_*` → the live `ChannelHistory` caps, and observe-mode registration
  follows the new channel activations.
- `slack.allowed_enterprise_ids` → `enterprise.reload_allowed_team_ids` off the
  loop, which re-runs the VALIDATED `_load_allowed_team_ids` rather than a raw
  read, fails closed on a degraded file, and SEL-audits the change. It runs
  whether or not the workspace has been validated yet: before validation the
  module is default-open, so a reload that skipped that state would leave a
  freshly written allowlist unapplied and every workspace admitted; the
  validated read adds the validated team id only once there is one, and
  `validate_enterprise()` re-runs it when the workspace is known. Never widening
  is the point: this list is what keeps another Grid workspace out.

Fail closed as a whole: when the loader DISCARDED the `slack` section
(`degraded_sections`) nothing under it is applied, the previous sets stay in force,
and the change is logged by PATH only — a `slack` section contains tokens, so no
applier logs a value. A change to `slack.trusted_bot_ids`, `open_channels` or
`tracking_channels` is SEL-audited as its own event, because those sets widen who
may drive a turn; the per-message admission decision is still audited where it is
made.

No Slack field is marked `restart=True` in `config/sections_slack.py`.
`slack.command` is live: the applier sets `orch.slack_command` (also set from the owner's typed command), which the Home tab,
usage strings and code-channel pickers read; Slack's routing is the manifest's and the
router already answers every manifest-shaped name. No channel CONNECTION field is
marked, because `restart_channel` applies those without a process restart.

### The default-agent applier

`_on_default_agent_config_change` (subscribed on `agent.default_agent` alone) hands
the reloaded value to `handler.adopt_default_agent`, which sets the cached default a
thread with no `!ta` / `!agent` override starts on (`_cached_default_agent`). The
local `!agent` command sets that cache itself right after its own write; every other
writer (the dashboard, `kirocrew config set`, an editor) reaches a running gateway
through this applier, and the watcher then applies `!agent`'s value again, which
changes nothing.

A DISCARDED `agent` section holds defaults, so the applier keeps the configured
default and defers its own path, retried until the section validates. It is a
subscription of its own because the watcher merges the paths a subscription defers
with the ones it already holds stale: raised from the Slack applier, the deferral
would keep the `slack.*` paths stale for as long as `agent` stays discarded, and the
Slack work (an authorization audit record, the enterprise-id reload) would run again
on every tick.

The applier is Slack's alone. The other channels read `agent.default_agent` at the
point of use (`agent_switch_command.LiveDefaultAgent`, keeping the last value while
the section is discarded, as this applier does, and pinning it per conversation
until the conversation rotates), so they need no applier; see
[messaging](messaging.md) § Live configuration.

## Subagent & Cron Acknowledgment

Subagent completion and cron execution results post to both dashboard (WebSocket) and Slack (DM with ack button). Shared `ack_button()` helper in `interactions_context.py` handles button replacement:

1. Try `response_url` first (instant, works for 30 min)
2. Fallback: `chat.update` via Slack API (works indefinitely)
3. Section text truncated to 2990 chars (Slack's 3000 char limit)

Bidirectional sync: Slack ack → resolves dashboard approval future + broadcasts `notification_ack` WS event. Dashboard ack → resolves Slack pending future.

### Subagent Slack Replies

When a subagent with a Slack parent session completes, the synthesized LLM response is posted to the owner's DM thread. Long replies are split into multiple messages using `split_message()` from `slack/format.py` (3900 chars per chunk, split at a line break at least a quarter into the chunk, or before a line that fits one post whole (`slack/break_point.last_break` plus the last post's full limit), and hard-cut otherwise).

A parent session born on any other channel (Telegram, Discord, `unified:` DM buckets, …) delivers the same synthesized reply through the governed cross-surface transport ladder instead (`_deliver_channel_reply` in `gateway_runtime/result_egress.py`): the conversation is resolved via origin link (recorded by Discord's inbound dispatch) → non-Slack mirror link (e.g. a Telegram `/link` binding) → for direct (1:1) sessions only, the stored `"{namespace}:{user_id}"` channel value resolved through `transport.resolve_configured_target`; the target is vetted by `_resolve_channel_target` (SEL-audited, fail-closed, capability-gated on `supports_proactive_send`), then redacted and chunked to the transport's `max_message_chars`. Delivery is best-effort and fail-closed on ambiguity — group/forum sessions without an origin or mirror link, dispatchers that record neither, and denied egress all degrade to the dashboard notification (never a cross-conversation send), and the injected ACP turn still keeps the parent session aware of the result.

## Tool Approval via Slack

### Structured monitor completion adapters

The AutoNudge router keeps its historical `on_fire -> bool`, `cycle_count`,
`fired`, and rearm contracts. A separate runtime-only hook is supplied only when
a structured monitor already has an actionable fingerprint marked in-flight;
legacy loops and ordinary channel messages receive none. `MonitorController`
runs the typed GitHub probe off the event loop, persists the decision and
in-flight claim, and calls the Slack/Discord or dashboard adapter only for
`WAKE_ACTIONABLE`. The adapter receives the already formatted envelope and does
not add the legacy cycle tag. Every non-actionable, retry, and terminal decision
dispatches zero turns.

A Slack message routed into a linked dashboard slot retains channel provenance on
the immediate turn, queue entries, and recovery turns. A monitor directive produced
there persists `channel` as its creation surface even though its storage binding is
the linked chat key, so the link cannot confer dashboard owner credentials on its
provider probes.

Terminal observer notifications are deduplicated for structured monitors within
one gateway process. The retained monitor record also stores whether the dashboard
durably appended its terminal notice. Startup schedules every terminal notice without
that delivery marker as a supervised background task, so notification persistence
cannot delay gateway readiness. The task persists the marker only after the captured
notification append future succeeds, giving the persist-then-notify boundary at-least-once crash
semantics: a crash or append failure can repeat a notice, but cannot suppress the
only notice permanently. A failed notification creation or append releases the
process-local deduplication claim, allowing a later observer event to retry without
requiring a gateway restart. Gated
legacy loops use only their existing `expired` notification; the following `fired`
event must not deliver the same terminal notification again.
Terminal notices identify the watched pull request by its stored target URL,
including channel-bound watches with no dashboard jump link. The completed body,
including the retained target, passes through shared URL and credential redaction
before dashboard notification persistence. The stored stop
reason distinguishes a merged pull request from one ready for review: only a
merge says no action is needed. A `pull_request_closed` blocker states that the
pull request was closed unmerged and offers reopen-or-abandon recovery. Other
known blockers name the credentials, permission, setup, approval, completion,
conversation, or saved-record problem; unknown reasons point to retained details
without guessing that the pull request closed. An unavailable-session notice
directs the operator to start a new watch from an active conversation.

Slack's structured inline nudge runs through `TurnDriver` with the shared,
session-bound directive consumer. Genuine core-MCP `monitor_update`,
`monitor_stop`, and structured `autonudge_stop` tool results therefore mutate
the authoritative Slack monitor before any later raw completion; forged or
sub-agent results retain the driver's fail-closed behavior. Legacy nudges keep
their collector path. Both paths consume `provider_last_turn_usage(client)`
exactly once. That one `TurnUsage` object is fanned out to the existing usage-row
writer and, when the stream observed safe completion evidence, the monitor hook.
ACP-synthesized terminals are excluded. Because stale-stream synthesis reuses
`end_turn`, that reason remains uncharged until ACP events expose provenance;
other safe reasons determine cancellation or failure.
Stream exhaustion and timeout before that event still write the existing usage
row but do not report monitor completion or charge the monitor budget. Callback
or usage-row persistence failure does not change the Slack delivery result. A
structured stream that started reports `DISPATCHED` even if it exhausts or raises
before `EVENT_COMPLETE`; the controller's persisted evidence deadline resolves
the missing callback. Legacy callers retain their historical boolean result.

Discord synthetic nudge injection passes the same hook through
`DiscordDispatcher` to `TurnDriver`. Only a safe `EVENT_COMPLETE` reason reports
completion; a command return, dispatch exception, or renderer
`close()` is not completion evidence. Thus dashboard, Slack, and Discord all
reach the same typed controller callback even though their transport lifecycles
remain different. A queued dashboard turn revalidates its claim after background
admission and before entering `_run_chat`, so a stopped monitor cannot run
prompt-submit hooks; `_run_chat` revalidates again immediately before provider
entry to cover revocation during turn setup. Their pre-completion delivery
contract is also shared:
`DISPATCHED`, `BUSY`, or `UNAVAILABLE`; BUSY is an ordinary durable retry of the
same claimed wake, while only UNAVAILABLE terminates the monitor.

Background task approvals (subagent, cron, task runner, and AutoNudge) post approval buttons to Slack DM via `_interactive_approval()`, racing with dashboard approval. The dashboard prompt opens on the tab running the parent session's turn (`_displaying_slot`), else the published tab name (`dashboard_tab_name`), so two result tabs on one closed chat show the card in the tab in use; Trust still reads the authorization slot `approval_slot` (`dashboard_slot_key`):

1. Posts ✅ Approve / 🚫 Reject buttons to owner DM
2. Creates `_PendingApproval` entry for interactive handler
3. Dashboard callback resolves Slack future on dashboard approve
4. Slack button click resolves dashboard future
5. `handle_interaction()` guards against None provider and double-set on futures
6. A caller that passes `requester=` (the cron turn: `cron job <id>, agent <agent>: <name>`, where the agent is the job's alias or selected member, or the sequence step's alias, and the user-authored name comes last so it cannot forge the fields before it) gets a `From …` context line on the card, in its plain-text fallback, and on the answered card (`🔐 *<title>* — ✅ Approved`). Both the fallback and the answered card escape Slack entities in the redacted title. A job name is user-authored, so the text is folded to one visible line (no line break can draw a forged line on the card), then redacted and mrkdwn-escaped once, because Slack parses entity markup.
7. A caller that passes `on_host_decision=` (the spawn gate and the running child's tool-prompt callback, both in `subagent_wiring.py`) is told `(request_id, cause)` for every answer given with nobody asked: an auto-approve source, the `--approval` mode, the YOLO override, slot trust, no UI at all, or a Slack prompt whose window closed (`cause` is `approval_timeout` there, `""` otherwise). Each callback turns that into a `HostSpawnDecision`, so its crew-log decision says `by: host`. The tool-prompt callback builds its `_interactive_approval` per request, because a tool request's id is counted per connection and two children can ask with the same one. A dashboard-only prompt is covered too: `DashboardState.request_approval(..., on_host_decision=...)` reports its expiry as `approval_timeout`, and a cancel while it is open is raised to the caller instead of answering `False`.
8. A call held for a person (a Bot limit, a dangerous cloud command, a first use of the AWS access tool; [security](security.md), "What Trust and YOLO ask, in every kind of session") follows the chat the spawn tree started from: a live YOLO, that chat's own included, answers all three, its Trust the AWS one, and under Trust a yes for the session to either other covers that limit or cloud service in the chat (`dashboard/session_approvals.py`; the record's `session_allow` names it). Approve on a Slack copy that names it is such a yes, and that copy has no Trust button. For a sub-agent no mode may answer for (`answering_mode.run_takes_mode`) and for an app's turn, the limit and the AWS use ask whatever the mode. Turning YOLO on answers a waiting card a live YOLO would have drawn none for (the record's `yolo_answers`, `approval_posture.mode_answers_card`), and keeps nothing for the session, since no person said yes. An app turn's `auto` and an `auto_approve_sources` entry answer none of them.
9. An `auto_approve_sources` entry refuses a child request it cannot vouch for (`AcpEvent.child_unconditional_grant_eligible`) at once, because nobody watches that source, unless a live YOLO or the parent slot's Trust answers it. An app's expiring grant (`_trust_scope`) takes such a request to the card.
10. A waiting first-use AWS card that turning a mode on answers is recorded as that mode's: the sweep of every waiting card names it (`approval_posture.note_mode_answer`, read once by the approver), and a chat's own YOLO is read when the answer comes.

### Background Deny-Fast (Unattended Sources)

`_interactive_approval(source)` is used by both interactive UI/slack and
**unattended** background sources. For background sources there is no human
responder, so waiting the interactive approval window on every approval would
stall cron, heartbeat, task-runner, or AutoNudge turns.

- `_BACKGROUND_APPROVAL_SOURCES = {"cron", "heartbeat", "taskrunner", "autonudge", "app", ""}` (module
  constant in `slack/gateway_runtime/tool_policy.py`, re-exported by `gateway.py`). `is_background = source in _BACKGROUND_APPROVAL_SOURCES`.
- `subagent` is **NOT** background: subagent approvals route to the dashboard
  where the spawning human is present (via the parent slot), so they keep the long
  interactive window. The parent slot of a workflow step's spawn is the chat that started the run: a parent key beginning `wf:`, `wf-pool:`, `wf-unpooled:` or `wf-worker:` resolves through `_spawn_parent_slot` to the origin `session_key` the workflow run registry recorded for that run, so the approval card and the Trust grant belong to that chat. An unknown run, a blank origin or a registry failure resolves to no slot and the spawn prompts as before.
- When `is_background`, both the Slack `wait_for(pending.future, ...)` and
  `DashboardState.request_approval(..., is_background=True)` use
  `DashboardState._BACKGROUND_APPROVAL_TIMEOUT_SECS` and then **deny** on expiry —
  letting the turn proceed/fail rather than hang.
  A scheduled job's or a task step's card that its run goes on without stays open longer:
  both windows are `late_approvals.card_secs(_BACKGROUND_APPROVAL_TIMEOUT_SECS)`, which is the
  run's own window for such a card (`LateApprovals`' `window`:
  [learn-cron-dashboard](learn-cron-dashboard.md), [taskrunner](taskrunner.md)) and the
  background window for every other. `test/test_dashboard_approval_denials.py::TestBackgroundApprovalDenyFast` pins the bounded background window and the unchanged interactive window.
- The Slack and dashboard windows reference `DashboardState._BACKGROUND_APPROVAL_TIMEOUT_SECS`
  / `DashboardState._APPROVAL_TIMEOUT` as the single source of truth.

### Heartbeat Tool Allowlist

Heartbeat sessions run unattended and cannot prompt a human for tool approval. `_is_heartbeat_safe_tool(event)` (`slack/gateway_runtime/tool_policy.py`) decides whether a tool is safe to auto-approve — exact-match, no verb/heuristic fallback (deny-by-default, per security-controls).

**The decision keys on the event's trusted identity, never on `event.title`.** The title is model-authored prose (`select_tool_title` can prefer the model's own `description`), so a heartbeat polling untrusted content could otherwise forge a title spelled like a safe tool over a real write. The gate reads `event.mcp_identity_trusted` (set only when `tool_name` / `mcp_server_name` came from the adapter's `_meta` channel; `False` denies outright), `event.tool_name` and `event.mcp_server_name` (empty only for a genuine host built-in or shell). A trusted pair of two empty strings — what a backend with no `_meta.kiro` support produces — is denied too: every branch needs a non-empty `tool_name`.

Four branches, one per identity shape:

| Shape | Rule |
|---|---|
| Host shell (`is_shell`, no server) | the recovered `shell_command` must pass `is_read_only_bash` and must not run `git` (`name_grant.program_names` walks every command position; a program set it cannot establish denies, and any program whose basename is `git`, any case, denies; then `is_read_only_bash`). git reads `.git/config` on invocation and `core.fsmonitor` / `core.hooksPath` name a program there that no text classifier sees; heartbeat has no human behind it to catch that. `_heartbeat_approval` then runs `name_grant.refusal_for_event`, the check every other unattended shell auto-approve runs; a refusal denies (`reason=name_grant_refused`) |
| Host built-in (no server) | `hooks._is_host_read_only_builtin` on the real `_meta.kiro.toolName` spellings (`fs_read`, `glob`, `grep`, `web_fetch`, `web_search`; kiro-cli's `read` alias included). A built-in name with a server attached is an MCP server claiming the name and is denied |
| Core MCP read | a `_HEARTBEAT_SAFE_CORE_MCP_TOOLS` name, matched only on `kirocrew-core`; the same name from another server, or with no server, is denied |
| Edition addition | the exact `@server/tool` identity a companion pinned in `SlackEnterpriseGate.heartbeat_safe_tools()`; a bare entry never matches, and an MCP tool that declares `kind="execute"` is judged here on its identity, never on command text |

Anything that matches no branch is denied and a SEL audit event (`outcome: denied`) is emitted so operators can tune the list: `reason: no_trusted_identity` when the event carries no trusted identity or an empty trusted `tool_name` -- the shape a backend with no `_meta` identity channel produces (a cache hit on empty names), so on such a backend every heartbeat tool call is denied this way, and the gateway warning says so (claude-agent-acp carries a trusted pair only for an MCP call on a server Crew placed, read by `permission_requests.claude_mcp_identity`, so a `kirocrew-core` core read is approved there and its built-ins are denied this way), `reason: not_in_heartbeat_safe_tools` otherwise; the row's `tool_name` is the trusted `server/tool` identity when the event is trusted and the redacted title otherwise. SEL failure on the approve path fails closed (denies the tool).

The heartbeat-scoped hooks (`_build_heartbeat_hooks`) set `HooksConfig.defer_reads_to_approver`, so the gate's read-only classifier tier gives no verdict for this session and every call the deny tiers let through reaches `_heartbeat_approval` (after the session's own spec PreToolUse hooks, asked first when the heartbeat key's governance lets a script hook run; see heartbeat.md, Tool Approval): the tier approves on the ACP `kind`, the title and `is_shell`, all agent-influenced, and would otherwise run an edition tool declaring `kind="read"` before the allowlist saw it.

## Dashboard Token Authentication

### `!dashboard [duration]` Command (deprecated → `/kirocrew dashboard`)

Allowed-user command (`_bang_dashboard`, `slack/handler_runtime/commands.py`) that generates a time-limited token URL for dashboard access:

1. Parses optional duration argument via `parse_duration()` — accepts `<N>h` or `<N>m` format (default: `1h`)
2. On invalid duration, replies with usage message
3. Calls `generate_token(user_id, ttl)` to create an HMAC-SHA256 signed token
4. Constructs URL using configured host from `dashboard.url`, or machine hostname for remote access, or `localhost` for local-only
5. Logs via SEL with `operation='slack.dashboard_token'`
6. DMs the URL to the user (`send_dashboard_link`); the thread only gets "Dashboard link sent via DM."

### Token Auth Middleware

`token_auth_middleware(local_only)` in `token_auth.py` — aiohttp middleware in the explicit middleware chain:

- **Auth required**: on every gated request, loopback included — loopback is not exempt (local port forwarders make remote traffic appear as 127.0.0.1)
- **Bypassed for**: static assets and a list of exact paths; [dashboard-token-auth](dashboard-token-auth.md) owns the exhaustive bypass list
- **Token sources**: `?token=` query param (first use) or `mc_token_{port}` cookie (subsequent requests)
- **First query-param use**: binds token to client IP, marks consumed, sets an `HttpOnly; SameSite=Lax; Path=/` cookie (`Secure` over HTTPS), plus a refresh cookie
- **Cookie use**: validates token + IP binding, allows repeated access
- **Rejection**: returns 403 HTML page with instructions to run `/kirocrew dashboard` in Slack; API paths get JSON error

Token format: `base64url(payload).base64url(HMAC-SHA256-signature)`, signed with a persistent secret at `<config_dir>/token_signing.key` (mode 0600). Cookie flags, refresh tokens and the signing secret are specified in [dashboard-token-auth](dashboard-token-auth.md).

### Dashboard URL Config

Single `dashboard.url` field on `KiroCrewConfig` (default: `""`), loaded from `config.json → dashboard.url`.

The public build always binds loopback: `dashboard/urls.py:is_local_only()` returns
true unless a managed proxy is detected, and there is none in the open-source build.
`KIROCREW_BIND` (env) overrides the bind address only, for containers. Token auth
applies to every gated request regardless (see [security](security.md)).

```json
{
  "dashboard": {
    "url": "http://my-host.example.com:8080"
  }
}
```

### Tunnel URL in Slack Links (`slack.use_tunnel_url`)

`SlackConfig.use_tunnel_url` (bool, default `False`) gates whether the AEA
tunnel URL is used when building dashboard links posted to Slack:

- `false` (default) — `send_dashboard_link()` ignores any active tunnel and
  builds links from `dashboard.url` (if set) or the resolved host:port.
  Disabled by default until the tunnel mechanism is scaled for general use.
- `true` — `send_dashboard_link()` prefers `get_tunnel_url()` when a tunnel is
  active, falling back to `dashboard.url`/host:port when the tunnel is down.

The same opt-in picks the origin for the other Slack-posted dashboard links — the
chat-mirror links, the Slack backfill's dashboard markers and the `send_message`
Open-session button (`urls.tunnel_origin_if_opted_in` / `urls.dashboard_link_origin`);
only `send_dashboard_link` keeps the host:port fallback.

An LTS build reads the opt-in as `false` (`urls.slack_tunnel_opt_in`, the `tunnel` row of `edition_locks.UNKEYED_LOCKS`), so it neither picks a tunnel origin nor reaches the on-demand provisioning seam below; see platform-context.md.

The setting is independent of `tunnel.enabled` (which controls whether the
tunnel itself runs). A user may run a tunnel for direct browser access while
keeping Slack links pointed at the local origin.

`--no-tunnel` overrides it. When `use_tunnel_url` is on, the box is
localhost-only and no tunnel is live, `send_dashboard_link()` offers a composed
edition an on-demand provisioning seam (`current_context().tunnel
.ensure_available()`) — a second door out that bypasses `setup_tunnel` entirely,
provisioning straight on the provider without ever constructing a
`TunnelManager`. On a process booted with `--no-tunnel` that seam is not reached
at all (`tunnel.publish_disabled()`), the refusal is SEL-audited as
`tunnel.provision_denied` / `no_tunnel_boot_flag` — the same control as the boot
refusal, so neither door's denials are missing from the trail — and the link is
composed from the local origin instead. The DM also carries a line naming
`--no-tunnel` and the `ssh -L` form: every other route to a local link can still
become reachable (the edition seam re-issues once its tunnel connects), but this
one never will, so without it the requester taps a link that times out every time
with the explanation only in the log. Without that check the flag would be a
promise the product does not keep: an instance that refused to publish at boot
would publish the first time anyone asked for a dashboard link.

**Slack connect is non-fatal** (`GatewayOrchestrator._connect_slack`): the
initial socket-mode `connect()` is wrapped so a network/proxy/timeout failure
(e.g. a stale `HTTPS_PROXY` in the launching shell — slack_sdk's web client
reads the proxy env vars itself) logs a warning and the gateway
continues in **dashboard-only mode** instead of crashing the whole process.
Only ordinary `Exception`s are swallowed; `CancelledError` (BaseException)
still propagates so real task cancellation is not masked. There is no
background retry of the initial connect — Slack DM stays disabled until a
Reconnect (`POST /api/slack/reconnect`) or the next gateway restart. The "connected to Slack" banner prints only after a
confirmed connect. An exception carrying a `status_reason` (the SOCKS proxy
error below) shows that text on the settings badge instead of its class name.

**Socket Mode proxy choice** (`slack/socket_mode_proxy.py`). websockets 15
detects a proxy itself and, for `wss://`, prefers a SOCKS entry over HTTPS. On
macOS `urllib.request.getproxies()` reads the system proxy settings, which
local proxy tools fill with HTTP, HTTPS and SOCKS together, and speaking SOCKS
needs `python-socks`, which is not a dependency. slack_sdk passes no `proxy`
to `websockets.connect`, so `ProxySelectingSocketModeClient.connect` (the
parent's body with one added argument; the SDK's reconnects call it too)
passes `select_socket_mode_proxy(url)`:

| Configured | Socket Mode connects |
|---|---|
| host on the bypass list (`NO_PROXY`, plus the system list when the route comes from the system settings; matched as bare host and as `host:port`) | directly |
| no proxy | directly |
| SOCKS, `python-socks` importable | through SOCKS |
| SOCKS without `python-socks`, plus an HTTPS or HTTP proxy | through that proxy (HTTPS first), the same entries `http_proxy.resolve_proxy` gives every other client |
| SOCKS only, without `python-socks` | not at all: `SocksProxyUnavailable` names the fix; it never routes around a configured proxy |
| any other proxy | through it |

The entries come from the environment's proxy variables, else, when it sets
none besides `NO_PROXY`, from the system settings. They are tried in websockets'
order (`wss`, SOCKS, HTTPS), so an HTTP-only proxy leaves `wss://` direct, as
websockets does.

With websockets older than 15 nothing is passed and the connect is direct, as
those releases never used a proxy.

**Web API proxy choice** (`slack/web_api.py`). slack_sdk's web client reads
`HTTPS_PROXY` and `HTTP_PROXY` itself and nothing else, so on a Windows or macOS
host whose route is in the system settings a client built with no `proxy` would
connect directly while Socket Mode uses that route. Every socket-mode client
`async_web_client` and `sync_web_client` build, and the four built beside them
(the setup wizard's two checks, the dashboard's token check and the code-channel
install probe, through `proxy_kwargs`), is therefore handed `proxy=system_proxy()`
when the caller passed none:

| Configured | The Web API client gets |
|---|---|
| any proxy variable besides `NO_PROXY` | nothing: slack_sdk reads the variables itself |
| no proxy variable, no system proxy (always so on Linux) | nothing |
| a system proxy, host on `NO_PROXY` or the system bypass list | nothing |
| a system HTTPS or HTTP proxy | that proxy (HTTPS first; a SOCKS entry copied into HTTPS does not hide the HTTP one) |
| a system SOCKS proxy only | that entry, with a warning that names it without credentials: the call fails at the proxy, never around it |

Reading the system settings blocks, so no client is built on the event loop
without a resolved proxy. A caller on the loop awaits `system_proxy_off_loop()`,
which reads them in `asyncio.to_thread`, and passes the answer as `proxy`; `""`
tells the factory the choice is made, and nothing is read again. That covers the
gateway's client (`RealSlackClient`, at boot and on reconnect), Socket Mode's and
the relay door's web client, the workspace probe, the owner claim and the
shared-access routes. The two dashboard checks run `proxy_kwargs` in
`asyncio.to_thread`. Callers that are already off the loop read inline: the setup
wizard, and `sync_web_client` in the enterprise check, which the gateway runs in
a worker thread and `kirocrew doctor` runs with no event loop. Relay mode adds nothing: the relay connection reads the proxy variables
only (`relay_client.connection.env_proxy_for`), and `system_proxy_off_loop()`
answers `""` there.

**Requests outside slack_sdk.** A plain aiohttp session reads no proxy variable. Every existing
`response_url` reply and `download_file` therefore passes
`proxy=http_proxy.resolve_proxy(url)`. A destination bypass is checked first;
otherwise the environment's HTTPS, HTTP or ALL route, else, when no proxy
variable besides `NO_PROXY` is set, the system route, is used. No configured
proxy is direct, and an unsupported configured scheme raises
a credential-redacted `ProxyUnavailable` through the caller's existing transport
failure path.

Config example (remote access via URL):
```json
{
  "dashboard": {
    "url": "http://my-host.example.com:8080"
  }
}
```

## Security

- Owner-locked via `KIROCREW_OWNER_ID` in `.env` (supports W/U prefix cross-matching)
- **Shared access** (`slack.shared_access`, off by default; `slack/shared_access.py`): the owner may list Slack member IDs that then act as the owner. The settings page adds by member ID, by email (`find_by_email`, `users.lookupByEmail`; the list and the audit keep the ID) or by profile link, and refuses every add while no owner ID is saved (`owner_unset`); the owner test runs before the verdict cache, so an ID confirmed before it became the owner's is reported as `owner`. By default (`slack.shared_access.verify_with_slack` false) a well-formed listed ID that is not the owner's (also under the W/U swap) counts with no Slack call, as reason `listed`. With the flag on, an ID counts only once `users.info` confirms it against `auth.test` (same workspace, a person, not deactivated, not the owner), and a failed call logs Slack's error code. A pass is cached 10 minutes, a refusal 1 minute, and a cached answer from the other mode is asked again. A load writes `verify_with_slack: true` into a base `config.json` whose `slack.shared_access` has `enabled: true` and no such key (`MIGRATE_SHARED_ACCESS_VERIFY`, skipped where `config.local.json` names the key); the dashboard stores `false` when it turns sharing on. The three write routes (`PUT /api/slack/shared-access`, `POST /api/slack/shared-access/users`, `DELETE /api/slack/shared-access/users/{user_id}`, `dashboard/slack_shared_access.py`) answer once the live config holds the write, 409 `not_applied` when the watcher deferred it, or 503 `config_busy` when another program held `config.json` past `replace_with_retry` (`PermissionError`): nothing was written, the list is unchanged, the refusal is audited `denied`, and a retry converges. `is_allowed_user` stays owner-only; the sites that admit a shared user ask `is_allowed_user(x) or is_shared_user(x)` on purpose (message routing, own tool prompts and review drafts, question cards, Stop, the queued re-check, linked threads, the code channel they opened, `/kirocrew conductor` and a Conductor thread), pinned by `test_only_the_named_sites_admit_a_shared_user`, so every other reader refuses shared users by default. Gates that keep shared users out test `is_shared_listed` (listed, or admitted as a shared user earlier in this process), which needs no fresh confirmation and survives a removal, so neither a confirmation ageing out nor the owner removing the person mid-message lets that message past them. Tool prompts carry their requester: a shared user answers only their own, Trust included. On a native or transport card their Trust press grants their own turns on that session only (`grant_own_trust` in `slack/handler_runtime/approvals.py`, over `session_trust.add_trusted_sender`, the grant their `!trust` makes; audited as `slack.interactive.trust_own`, or `slack.transport_tool_approval` outcome `trusted_own_turns`): no session grant and no approval-policy write, so the owner's turns, another shared user's and helper agents still ask. Where `!trust` is refused (a thread that runs a dashboard chat's or a cron's session, a Conductor thread, a channel a Channel Bot or Channel Conductor answers) or a `permission_mode` rule denies `trust`, the press approves the one tool. The card and a private notice say which (`SHARED_TRUST_ON_TEXT`, `SHARED_TRUST_ONE_TOOL_TEXT`; "this whole DM" under `slack.dm_single_session`). On a linked dashboard slot's card the press is still that chat's per-session grant, the one the owner's click makes (`slack.interactive.trust_linked`): the chat's session has no per-sender check. The owner's press is the per-session grant on every card (`slack.interactive.trust`, outcome `trusted`); a late Trust click on an answered prompt, Trust on a prompt in a Conductor thread (`handle_interaction` asks `shared_user_refused_for_slot` with no sender), YOLO and approval-mode changes stay the owner's. A prompt carries the shared user as its requester only when the transport marks child calls for that backend (`AcpEvent.child_calls_marked`, the gate `deny_override` also requires; Kiro CLI, KAS and Claude Code) and the call is not a child's (`sub_session_id`, `native_child_call`); on any other backend, and for a child's call, the prompt stays the owner's (`dashboard/chat_turn/permission_prompt.py`). Code channels stay the owner's, except one a shared user opened: its binding records them (`Binding.opener`, copied from the `Route` of their request), and `code_channels/shared_refusal.opener_admitted` admits that person there, asked at each act (`is_shared_user`) and only in that channel, never through a thread elsewhere linked to its session or a helper agent it started; Trust this channel, the approval-mode and agent pickers, the helper-agent Turn-on, its slash commands and Archive stay the owner's, and the opener answers Approve / Reject on the channel session's own tool prompts posted there (`permission_ladder.handle_interaction`, `shared_refusal.opener_answers_prompt`; Trust stays the owner's) and on its helper agents' cards (`worker_approvals`, `admit_opener`), and their turns pass the dispatch exemption's sender clause (`code_channel_exemption._sender_refusal`) under the owner's `slack.code_channel_dispatch`. A row with no opener is the owner's. A refused shared user is told so in an ephemeral only they see (`shared_refusal.tell_owner_only`): every button press in a code channel, and their messages (in a code channel, a thread linked to a code channel's session, or a code channel Slack's UI opened) at most once per person per channel every 10 minutes. Refusing the `run` and cron keywords is not containment on its own; the agent's owner-data Crew tools (listed below) are refused at the gateway instead. A shared user's Slack text marks the session it enters a turn on (`slack/turn_requester.py`: `note_slack_turn` at the native and transport turn open, `note_slack_text_for_slot` where `route_linked_thread` routes it into a linked slot, whether it opens the turn or is queued; a shared user's message never steers). A shared user's message queued behind the owner's running turn in a linked thread marks the session at once, so the rest of that running turn is refused too (fail closed). A reply under a cron job's post runs in the job's `cron:<id>` session, so a shared user's reply marks it, and for a job whose key is the same on every run its later scheduled runs are refused until the owner's own message opens a turn there. Keys are kept as `messaging.link.canonical_key` folds them (`<ts>` and `slack:<ts>` are one mark). The marks outlive the process, since a monitor, an AutoNudge loop, a restart resume or a saved queue entry a shared turn left wakes the session again with no person's text: every change is written to `$KIROCREW_HOME/routing/slack-shared-sessions.json` (`atomic_write`, off the event loop through the loop's executor; each write takes the live set under the marks lock when it runs, one at a time, so whichever write runs last writes the newest set), and the file is read before the first lookup. A missing file is an empty record; one that exists but cannot be read or parsed marks every session (fail closed), logs one warning naming the relative path, and is never written over until a load succeeds, which is asked again at each lookup; a session marked meanwhile waits in a pending set that the next good load merges in and writes. Deleting the file resets the marks only while it cannot be read, or with the gateway stopped: once loaded, the set lives in memory, survives the deletion, and the next change writes it back. A failed write (`atomic_write` raising: a full disk, a read-only data home) keeps the in-memory mark, sets the write due again under the marks lock so the next lookup or change retries it, and logs one warning until a write succeeds. While a session is marked, `dashboard/shared_turn.py` (in both the dashboard and the `--slack-only` API middleware chains) answers that session's internal requests for the owner-data Crew tools with 403 `shared_turn_owner_data_refused`, one sentence the agent relays, and a security event row: `list_sessions`, `search_chat_history` and `get_chat_session` (which read transcripts in the MCP process, so each asks `POST /api/sessions/history-access` first), `memory_recall`, the `learn_*` tools, every `artifact_*` tool and `deploy_artifact`, the `workflow_*` and `spawn_*` tools, `task_run`, and every cron tool (judged by name in `POST /api/crons/tools`). It judges only `internal_auth` requests, by `X-Session-Key` and the session a verified `X-Session-Token` names, never a browser request; the arrival layer keeps a request that arrived marked refused. A turn with no person's text (monitor, nudge, wait, other wake turns) keeps the mark. The owner's own words clear it, and only while `_session_held_elsewhere` finds nothing else that may still bring a shared user's text into the session: no live tab on the same `effective_session_key` (other than the caller's own) with a queued entry or a turn under way (`running`, admission reservation included), and, for the linked-slot and dashboard callers, whose turn has not claimed the session yet, the session's turn lease free (`DashboardState.linked_session_busy` on the key whatever its shape: a channel or cron turn, a Slack turn routed onto a `dashboard:` key whose tab is closed, another tab's turn); a state that cannot be read keeps the mark. On the native and transport paths the owner's Slack message clears it as its turn opens, which already holds the lease, with no check of the session manager's own queue (queued messages there never merge: each runs as its own turn, and a shared user's marks again when it opens); in a linked slot only an owner's message that opens the turn (slot idle, not paused) with the slot's queue empty; on both, only the owner's own typed text clears: an owner's press of an option or button the agent posted (native: `interpret_commands` off or an `action_context`, passed as `note_slack_turn(..., typed=False)`; linked: `interpret_commands` off or a `turn_context`, folded into `opens_turn`) clears nothing, and a shared user's press still marks; in the dashboard only the owner's own typed message opening a turn with the tab's queue empty (`note_dashboard_turn(state, slot, kwargs)` in `_run_chat`'s guard, before admission: a send into a channel-born tab while its Slack turn runs clears nothing, and the owner's next send does; a regenerate, a recovery, card or channel-origin turn, or a turn whose text is marked injected (`_text_injected`, such as a dashboard launch), clears nothing). The conversation tools read a transcript only when `POST /api/sessions/history-access` answered `{"ok": true}` (for a caller whose session runs on KAS it also carries `read_budget`, which `get_chat_session` fits its reply to; the refusal does not depend on it), or when no gateway answered at all (`refused`: the connection was refused) and the caller's key is the attended CLI's own (`infer_use_case(session_key) == "cli"`); a timeout, an error status, any other body, or `refused` for any other key stops the read with one error sentence. The arrival snapshot is taken only for a request the refusal judges (an owner-data route or `POST /api/crons/tools`). Still reachable in a shared user's turn: shell and file tools in any sandbox mode (they can still read what the sandbox leaves visible, such as the data home's transcripts and saved memory, and are not judged by this refusal; with the sandbox off they can also edit `config.json`, this list included; containing the shell is the sandbox's job), the Knowledge Library (`local_knowledge_search` and `knowledge_list_sources` read the knowledge store in the MCP process and `knowledge_dedup` can collapse duplicates in it there; with `knowledge.auto_add_documents` on, `knowledge_add_document` adds a document the owner's later sessions retrieve), the context built for the session (`context.py`: with `memory.inject_memory` / `memory.inject_lessons` on, the default, the opening context carries the owner's stored memory block and learned-corrections and user-profile blocks, and `memory.inject_lessons_per_turn: enforce` adds matching lessons to each message but a slim resume, a fresh session's first included), history consolidation of a thread they wrote in (it can add to saved memory), helper agents the conductor creates in a code channel a shared user opened (under the owner's `slack.code_channel_dispatch`) or in a Conductor thread a shared user writes in (under `slack.thread_conductor`), since they run in their own sessions, which only the conductor's text enters, `register_hook`, whose webhook later runs in a `hook:<id>` session of its own that no shared user's text entered (only a webhook token the owner created can fire it), `read_slack_history`, which returns the owner's message text in any tracked channel, `chat_folder_tree` (the key and title of each of the owner's live persistent sessions) and the other `chat_folder_*` and `chat_tag_*` tools, which can reshape and tag the owner's sidebar, a Bot's `memory_list` in that Bot's own chat (its own facts, experiences and lessons), and the owner's own MCP servers, connections and app tools, which run as the owner in any turn; the session-control verbs and work ledger that conductor uses are not refused. The settings warning stays a true upper bound and is unchanged. Spool replay's pass-local `SlackTransport` also admits the IDs listed at replay time (`shared_access.listed_ids`, empty while the switch is off), so a shared user still listed gets the restart notice for their own refused message in the conversation it came from; replay only sends that notice, so this admits no one to a turn.
- **A role, a name and lines per shared person** (`slack/people.py`, `slack/permission_store.py`): two records under the data home's `routing` directory, which every sandbox masks and the agent's file tools refuse. `$KIROCREW_HOME/routing/slack-people.json` holds a name and a role (`member` or `guest`) per person, `$KIROCREW_HOME/routing/slack-permissions.json` the permission lines of each person and the `everyone` lines. A person is keyed `<channel>:<sender id>` (`people.person_key`, `people.split_key`; only `slack` is wired), and `people.resolve` is the one look-up of a name and a role: it answers only for a person on the live shared list and follows an entry's `same_as` one hop. Nothing writes `same_as`. Both records fail to the strict side: no entry, an unknown role, a link that does not resolve and an unreadable file read as a nameless guest; a list over its size limit (120 characters a line; 5 lines and 500 characters a person; 5 lines and 400 characters for `everyone`) loads not at all and is never cut to fit; an unreadable file is not written over. `PUT /api/slack/shared-access/users/{user_id}` (`api_shared_access_person` in `dashboard/slack_shared_access.py`) stores one listed person's role or name under the checks of the other shared-access writes, and a change to `member` needs `confirm`. The add route writes a fresh guest entry for a person new to the list, and the remove route drops the person's entry and lines. No turn's prompt is built from either record: only `slack/` and that routes module import the two modules, and `test_nothing_outside_the_slack_setup_page_reads_the_two_records` (`test/test_slack_people_boundary.py`) holds it. The memory gate under **Memory by role** below reads a person's role, through `slack/turn_requester.py`.
- **Roles and lines changed from Slack** (`slack/permission_cards.py`, `slack/person_resolver.py`): the `kirocrew-core` tool `permissions` (`mcp_tools/permissions.py`, actions `list`, `propose` and `move`) asks the gateway for a card through `POST /api/slack/permissions` (`api_slack_permissions` in `dashboard/handlers/permissions.py`, a strict internal route for an attested session). `permission_cards.answer` passes one caller, named positively: a session whose running turn the owner's own typed Slack message opened, while the session is not marked. Each Slack door records that opening with `permission_cards.note_slack_opener`, keyed by the turn's own task, and `permission_cards.owner_turn` answers only while that task still holds the session's turn lease (the plain doors) or is the slot's running task (a linked thread). Every other caller reads `NOT_OWNER_TURN_TEXT`, with no waiting record and no post. A change is planned from the two records (`person_resolver.find` matches a mention by its ID and a plain name against stored names only; the compare step checks the line numbers the agent names against the stored lists), then posted as a card code draws: the mention and ID in a `mrkdwn` section, every stored or offered text in a `plain_text` section. The waiting record is in memory, keyed by an ID the buttons carry, at most 64 at once and 20 a turn. `permission_cards.handle_press` (`kc_permission_save`, `kc_permission_cancel`, neither one a shared user may press) stores through `people.set_role` or `permission_store.set_lines` only for the owner's press on that card's own message, once, within one hour, and only while what the card showed as stored still is and the person is still on the live list. The tool is listed only while sharing is on with somebody on the list (`advertised` in `mcp_tools/catalog/permissions.py`); the names-only tool list names it regardless, as it names a switched-off app's tools. `test_a_turn_slack_did_not_open_cannot_ask_for_a_card` (`test/test_slack_permission_cards.py`) holds the caller rule.
- **The move of old permission lessons** (`slack/permission_move.py`, `dashboard/handlers/permission_lessons.py`): the tool's action `move` takes at most 20 items, one per lesson and person, and is answered only in the owner's DM, behind the same caller rule. Code checks each item against the store, never against the agent's words: `permission_lessons.owner_lessons` reads the owner's global lesson store (`None`, and so no card, when a memory provider keeps the lessons or the store fails); `_find_lesson` takes one stored lesson by its id or whole text and skips a member's own tip (`turn_requester.stamp_person_key` reads a person key in its writer stamp, or its source is `memory_origin_gate.LESSON_SOURCE_MEMBER_TIP`), one longer than 1,500 characters and one whose text the channel display pass would change (`permission_cards._passes_channel_display`, the check every card's text gets). A lesson a helper agent saved from a listed person's words carries neither mark, so every move card says code cannot tell whose words a lesson holds. The person resolves through `person_resolver.find`; a role may only be `member` and a line passes `permission_cards.new_line_problem`. One card per person (at most 8 lessons) goes through `permission_cards._post_card`, so the per-turn limit and the channel display check hold for it too; each lesson sits as stored in a `plain_text` section of its own, which Slack does not interpret, and the message's fallback text escapes every plain section (`permission_cards._shown`, through `format.escape_mrkdwn`). A move card has three buttons: `kc_permission_save_remove`, `kc_permission_save` and `kc_permission_cancel`. `handle_press` stores the role or the lines first; only `kc_permission_save_remove` then calls `permission_move.remove_lessons`, which removes through `permission_lessons.remove_owner_lesson` only a lesson the card shows whose stored text and scope are still the card's: one row in either tier, in the vector tier by its key with `delete_semantic(..., expect_value_json=...)`, so a lesson changed between the read and the delete stays. A move card offers no Slack name to store. The pressed card keeps the removed text. The remove runs in a worker thread; `remove_lessons` sends the dashboard's one `lessons` refresh from the event loop. `test_save_and_remove_stores_first_then_removes_only_the_cards_lessons` (`test/test_slack_permission_move.py`) holds the order.
- **Memory by role** (`slack/turn_requester.py`, `dashboard/shared_turn.py`): the session mark keeps who drove the session. `mark_shared_session(session_key, sender_id)` keeps the sender's person key in memory only; `$KIROCREW_HOME/routing/slack-shared-sessions.json` keeps main's exact shape, `{"version": 1, "sessions": [...]}`, with no `senders` key. A clear drops the session's senders with its mark. Every mark loaded from disk adds `UNKNOWN_SENDER`, even when this process already holds senders for it; a sender that is no Slack member id also counts as `UNKNOWN_SENDER`. After a restart, memory stays closed in a marked session until the owner's own turn clears it. `session_all_members` is true only while every sender of a marked session resolves (`people.resolve`) to a live `member`; `running_turn_member` names the member whose own Slack message opened the session's running turn, from the requester (`turn_requester`) of every dashboard tab on the session, an idle tab naming nobody, or the router task's opener (`events_queue.router_task_opener`), and names nobody for a running turn with no opener on record, a guest's or the owner's, or more than one. `shared_turn_owner_data_middleware` lets a marked session keep three routes (`_MEMBER_ROUTES`): `GET /api/memory/recall` and `GET /api/lessons` when every marked session the request names is members-only and the `X-Session-Key` header is one of them, and `POST /api/lessons` when, besides that, one member's own message opened the running turn. It hands that member to the route as `request[MEMBER_WRITER]`. Change, remove and every other owner-data route stay refused for every marked session, and `memory_recall_open.decide` still shows no source turns to one. Every unclear case refuses: an unreadable people or marks record, a guest or a removed person among the senders, sharing switched off, a role read that raises. The lesson create route (`api_lessons_create`) stores a member's save as a tip: `written_by` is `member_stamp` (`{"id": <the sender's own key>, "kind": "human", "name": <stored name>}`; `stamp_person_key` reads it back), the source is `memory_origin_gate.LESSON_SOURCE_MEMBER_TIP` (`slack_member_tip`, so a `user_explicit` row outranks it in every dedup rule), the tier is `on_topic`, a NOT-clause is dropped, a `preference` category is stored as `knowledge`, `replaces` answers 403 `member_tip_no_replace`, no contradiction sweep runs, and one security-log row names the member's key and the session, never the lesson's text. A tip needs the vector store: on the JSONL fallback and under a memory provider that replaces Crew's store the save answers 403 `member_tip_store_unsupported`, because neither keeps a source and the fallback evicts the oldest finding at its row cap. Consolidation has one more gate on both paths, `memory_origin_gate.gate_shared_span` (`history_consolidation_pass.py`, `memory_provider/consolidation.py`), ahead of the two origin gates and with no early return for a channel session key: while sharing is on and the list is not empty, a span in which a live listed person other than the owner wrote (`turn_requester.span_has_listed_sender`) gives no lesson, no `pref.*` or `user.*` item and no preferences update; on the provider path every `facts` item is dropped because those items carry no key to distinguish personal from project facts. History notes, episodes and Crew's keyed project facts stay, and every other span is returned as it is. A row's sender is read by `turn_requester.row_sender_id`: `source_user` on a row of the Slack path, and on a linked row `meta.slack_sender.user_id` or the id in the sender line (`slack.sender_label`); places that disagree name nobody, and a linked row with the sender line and no readable id counts as a listed person's. The linked route (`_route_linked_thread`) now writes `meta.slack_sender` on every Slack message it appends, from the id it authorized and the event's team id, which `handle_message_transport`, `maybe_route_linked_thread` and `route_linked_thread` take as `team_id`; a caller's own value (a code channel's) is kept. Known limits: a pass that runs after the owner removed a person or switched sharing off learns from that person's earlier rows; a later span that holds only the owner's rows is read as the owner's; a provider that ingests raw rows gets them unfiltered; a thread reply that only rides a member's turn as context does not mark the session.
- **Enterprise Grid validation** (`slack/enterprise.py`): Two-layer defence against data exfiltration to personal/external Slack workspaces:
  1. **Startup gate**: `validate_enterprise()` calls `auth.test` with the bot token, and, when `slack.allowed_enterprise_ids` is set, verifies the workspace's `enterprise_id` (or `team_id`) is on it; with no list configured it is default-open. Caches `team_id` and `enterprise_id` in memory. Clears cache before each validation attempt so re-validation failures are fail-closed. Gateway refuses to connect if validation fails.
  2. **Per-message gate**: `check_message_origin()` compares each incoming event's `team` field against the cached `team_id`. Catches `.env` hot-swap while running. Zero-cost in-memory string comparison, no API call. Deny-by-default: empty `team` field is rejected.
  - **One list, two id spaces — Enterprise Grid needs BOTH kinds in it.** `auth.test` returns an org-level `enterprise_id` (`E…`) *and* the install workspace's `team_id` (`T…`), while each inbound event carries the child workspace `team_id` it was sent in. The startup gate checks `enterprise_id or team_id`, so on Grid the **org id** must be listed or validation refuses and Slack is disabled; the per-message gate only ever compares the event's **workspace id**, which an `E…` entry can never equal, so **every child workspace id** must be listed or its messages are denied. Supplying either kind alone fails, and the two failures look nothing alike: workspace-ids-only refuses loudly at boot, while org-id-only passes validation (`Enterprise validation OK`) and then denies every DM — armed, because any entry leaves default-open, with nothing inbound able to match. `_diagnose_allowlist_id_spaces()` warns at load time for the org-id-only case (SEL `error=allowlist_admits_no_inbound_workspace`), and the startup refusal names the missing org id for the other, so neither state is silent or points at the wrong remedy. Both are DIAGNOSTIC: admission is unchanged, because treating an `E…` entry as org-wide admission would widen the allowlist this gate exists to keep narrow.
  - **Corrupt-config fail-closed**: `KiroCrewConfig.load()` degrades a torn/corrupt `config.json` (or `config.local.json` overlay) to a defaults object rather than raising, so `slack.allowed_enterprise_ids` would come back empty. `_load_allowed_team_ids()` positively detects that degraded read (a config file that exists on disk but does not parse) and fails CLOSED -- the allowlist stays enforced and admits NO origin (not even the just-validated workspace, which would answer the allowlist's own question) so startup is refused, and the degradation is SEL-audited (`operation=slack.allowed_team_ids_load`, `error=config_load_degraded_fail_closed`) -- instead of silently reverting to default-open. A genuinely unconfigured allowlist (no config file, or a clean file listing none) stays default-open.
  - **One reader owns the allowlist**: the admitted set comes only from that validated read of `slack.allowed_enterprise_ids`. Caller-supplied `extra_ids` -- the caller's own earlier `KiroCrewConfig.load()` snapshot of the same key -- does not contribute to it. The validated read is never older than the snapshot, so ids the snapshot holds and the read does not are ids the operator REMOVED, and unioning them would undo the removal. Consequence in both directions: removing one id takes effect at validation, and emptying the list returns to default-open, matching what a restart does. `extra_ids` does not contribute on the `auth.test`-failure path either, so the validated read is the sole source on every path: that path decides fail-open vs fail-closed by asking whether a restriction is configured, and counting an older snapshot there would manufacture a restriction the file does not list. An UNREADABLE config still refuses there -- a config that cannot be honoured is not one that honestly lists no restriction -- and a configured allowlist still fails closed.
  - All validation outcomes logged to SEL (`operation=slack.enterprise_validation`)
  - `kirocrew doctor` includes workspace validation check
- **Deny-by-default**: if `KIROCREW_OWNER_ID` is unset or empty, Slack is disabled entirely at startup (`init_socket_mode` refuses to connect) and records `KIROCREW_OWNER_ID is not set` as the connect error, so System > Services says why instead of a bare "Not connected" (the Slack settings badge reads a missing owner as not configured, "Needs setup", and once both tokens are saved the page names the missing Owner Slack member ID under it). A failed enterprise workspace validation records `workspace failed enterprise validation` the same way, which both System > Services and the settings badge show. The access check in `_route_message` also rejects all messages when owner ID is missing, as a secondary guard. Saving tokens with no owner only verifies them; it does not connect, and Reconnect still answers `owner_id_missing`.
- **Owner claim (the one exception to Deny-by-default)**: an ownerless gateway stays disconnected unless a direct-local owner-claim window is open (`slack/owner_claim.py`, `POST /api/slack/owner-claim/start`, RFC `rfc-slack-owner-claim.md`). The window lasts 10 minutes and opens only when neither the gateway owner nor the saved `KIROCREW_OWNER_ID` is set (409 otherwise), both tokens are saved, `auth.test` names a `T…` workspace (an org-wide `E…` install is refused), and the enterprise gate and the `channels` policy admit Slack, the same gates boot runs (start holds `_get_config_lock()`, then the window lock, so the enterprise validation never reads a Settings save's half-committed allowlist). While it is open the gateway is connected through a Socket Mode client private to `OwnerClaim`, but admits nothing and sends nothing: `orch.slack`, `orch._socket_client` and the dashboard's `slack_client` stay unset, so no outbound path has a client, and the claim listener acknowledges every envelope and only offers `message` events. A message becomes a candidate only from an `im` channel, with no `bot_id` or `subtype`, envelope `team_id` equal to the pinned workspace, a passing `check_message_origin`, at least one of `user_team` / `users.info` `team_id` present and every present one matching (on Grid, `enterprise_user.enterprise_id` against the install's org), and a `users.info` record that is not `deleted`, `is_bot`, `is_app_user`, `is_restricted`, `is_ultra_restricted` or `is_stranger`. One sender's latest message replaces their earlier one in place; the first 3 senders are kept and a fourth is ignored (counted in `ignored`). Confirm holds `_get_config_lock()`, refuses when the gateway owner is set, and hands the credential writer a check that runs on the `.env` text under the cross-process `.env` lock (a CLI save cannot land in between): the saved owner line must be empty (one holding anything, even a reference that does not resolve, counts as an owner) and the saved tokens (`secret://` references resolved; the process environment only for a key the file lacks; a removed line counts as a change) the ones the window opened with, read the same way when it opened. Only then is `event.user` written verbatim (409 otherwise), then closes the window and runs Reconnect, and posts one welcome DM. Start also refuses (`credentials_mismatch`) when the tokens it connects with (the process environment first, as the gateway reads them) are not the saved ones it pins, so the claim client and the pin always name one workspace. The window closes on expiry, Cancel, Confirm, a Slack credential write (a Settings save, or any writer the live config watcher sees) after which the saved owner or tokens no longer match the pin, and a Reconnect that reads a saved owner, so two Socket Mode connections never share the app token. Confirm's checks, write and close hold the window lock, so a Cancel lands wholly before or after it. Window state and candidates live in memory only; the audit log records only `claim_window_opened`, `candidate_seen`, `claim_confirmed`, `claim_closed` and a hash of the member ID, and ordinary logs carry no name, handle or message text.
- **Interactive payload access check**: `interactions.dispatch()` uses deny-by-default — rejects unless the clicking user is positively confirmed as allowed. Non-allowed users receive an ephemeral message ("⛔ You are not authorized to use these buttons.") and the original buttons remain intact for the owner to click later.
- Dedup cache (`SeenCache`) prevents processing duplicate Slack events
- Bot self-message filtering via `bot_id` check
- **Trusted bot IDs** (`slack.trusted_bot_ids` in config): allows specific bot IDs to bypass the blanket `bot_id` filter, enabling multi-node mesh communication. Empty list = all bot messages dropped (default), and a bot id NOT in the list is denied exactly as with no list (fail-closed, `error=untrusted_bot`). Admission requires a positive `bot_id` match against the allowlist; the match sets `from_trusted_bot`, which lets the `bot_id` stand in as `sender_id` and grants access equivalent to an allowed user — authorization is explicit via the `trusted_bot_ids` config allowlist, not the `slack.allowed_users` list. When an admitted trusted-bot event has empty (or generic-placeholder) top-level text and the forwarded-message path recovered nothing, the gateway recovers content from its ordinary attachments (`_extract_trusted_bot_attachment_text`). It skips attachments marked `is_share` or `is_msg_unfurl` before reading their fallback or blocks, so shared and link-preview content declined by the forwarded path cannot be reclassified by trusted recovery. For each remaining attachment, the bounded `fallback` is trimmed first and used only when it remains nonblank and is not a generic Slack placeholder after that normalization; otherwise the attachment's Block Kit text is used. That Block Kit text comes from `_extract_blocks_text`, the ONE Block Kit renderer. Forwarded-message recovery uses its default `rich_text` / `section.text` / `context` behavior, while trusted ordinary attachments enable its `include_section_fields` mode so each valid `section.fields[*].text` value becomes a bounded line after any `section.text`; field handling remains inside the same renderer. `_MAX_RECOVERED_TEXT_CHARS` (16,000) is enforced at different scopes: each `_extract_blocks_text` invocation has its own hard traversal/output cap (or the smaller requested `limit`, clamped to 16,000) and stops reading blocks, elements, and inline fragments when that invocation's budget is spent. `_extract_trusted_bot_attachment_text` separately applies one 16,000-character global budget across its ordinary attachments, subtracting each `\n\n` separator and handing each renderer only the remaining budget. Forwarded-message aggregation keeps its existing scope: it does not enable the trusted-only fields mode, so field-only section blocks yield no text; it may join content from multiple `is_share` attachments, including raw `att_text` or `fallback`, and has no global 16,000-character cap across attachments. This recovery is unavailable to human or untrusted-bot events (`from_trusted_bot` is the gate), so ordinary link-unfurl previews remain excluded, and a non-list `attachments` or non-dict member is skipped rather than guessed at. All trusted-bot permission decisions emit SEL audit events (allowed decisions carry `resources="trusted_bot"` so the decision basis is traceable). Echo protection: error replies to trusted-bot messages are suppressed on both dispatch routes — the native path (`from_trusted_bot` in `handle_message`) and the default transport path (`from_trusted_bot` in `handle_message_transport`, threaded through the immediate call, both session queues, and `_dispatch_queued`; the error message is suppressed but the thread status is still cleared). Successful-reply loops are bounded by the **per-thread turn cap** (`slack.trusted_bot_turn_limit`, default 200, minimum 1): a thread that has run that many consecutive trusted-bot turns admits no more (`error=trusted_bot_turn_limit_reached`) until an allowed human posts in it, which resets the count. The first refused post since the count last started again posts one line in the thread (`_post_turn_limit_notice`) saying bot posts are paused there and asking a person to reply there and mention the bot to start the count again; later refusals retry a failed line but stay silent after a successful post until counted turns resume (`TrustedBotTurnLedger.first_refusal`), and no ephemeral goes to the refused bot — without the cap, two mutually trusted gateways would admit each other's replies as fresh turns indefinitely. Only a message that actually dispatches a turn moves the count (Slack retries, message/app_mention duplicate pairs, and activation-dropped messages do not). Review-mode channels deny trusted bots outright (`error=trusted_bot_denied_in_review_channel`): the review draft flow delivers via an ephemeral to the sender, which requires a human user id. The gateway's own bot id (cached from the startup `auth.test` that enterprise validation already performs) is never trusted even when listed (`error=own_bot_id_never_trusted`) — otherwise every reply would re-enter the handler as fresh input, a self-reply loop; when `auth.test` was unavailable the self identity is unverified and the admission FAILS CLOSED, trusting nobody (`error=trusted_bot_requires_verified_self_id`) — the same posture enterprise validation takes for a configured allowlist with unverifiable workspace identity. The (unwired) `SlackTransport.receive` inbound path and this gate call ONE owner of the admission rule, `slack.enterprise.trusted_bot_admission` — positive allow-list match, own-bot exclusion, fail-closed unverified self id, audited decisions, trust before the subtype filter — so the two Slack inbound paths cannot drift about which peer bots are admissible. What each site still owns is the READ TIMING of the allow-list it passes in: this gate passes the live config, so an operator's edit takes effect on the next event, while the transport freezes a constructor snapshot to match its `allowed_users` pattern.
- Socket Mode — no public URL exposed
- **Relay mode** (`slack.transport: relay`, default `socket`): a Shared Crew on the Kiro relay opens no Socket Mode connection and needs no Slack token. Its relay client offers the feature word `svc.slack` in `hello` in this mode only. The relay's shared Slack app checks Slack's signature, finds the Crew bound to the channel, and sends the event down the host connection as a `request` frame whose `service` field is `slack` (only the relay sets that field; the `svc:slack:<team>:<channel>` caller is a display spelling a person's id can also take, so the field, never the spelling, marks the frame). `relay_client/services.py` serves such a frame only when the connection agreed the source, it carries no access token and a handler is registered, and answers 403/503 itself otherwise; a service frame never reaches the dashboard, and a frame without the field reaches it as before. The handler, `slack/relay_inbound.py`, takes `POST /slack/events` only (an Events API envelope or a `block_actions` payload), refuses a caller that names another team or channel than the body, answers 200 at once (503 while there is no Slack client or an update restart holds new work, so the relay has Slack send it again) and then routes the envelope through `events.dispatch_envelope`, the same function the Socket Mode listener calls after its ack. Who may drive the Crew is therefore decided as in socket mode (owner, `slack.shared_access`, every channel rule). `events.prepare_slack` is the start-up both modes share (owner check, module state, code-channel store, enterprise validation); the `channels` governance gate that guards the socket connect guards the door's registration. Reconnect in relay mode answers whether the door is taking events. The relay door drops a repeated button click (same user, channel, message, action, block and `action_ts`); socket mode keeps its own click handling unchanged.
- **Relay mode answers**: every Slack Web API client is built in one place, `slack/web_api.py` (`async_web_client`, `sync_web_client`); in socket mode it is the SDK client on the given token, unchanged. In relay mode the boot installs a relay route before the first client is built, and every client calls the relay's answer door `https://slack.<suffix>/api/<method>` (the zone of the host leg `host-<suffix>`) with the serving connection's host token in `Authorization`; the Crew holds no Slack token. While no relay connection serves (before the first `ready`, while the relay client redials, after it stops) `relay_client/services.py::host_credential` is `None` and every call fails locally with `relay_not_connected`, unsent; the next `ready` lets calls out again. Arguments go in one POST body, `auth.test` and `users.info` carry a channel bound to this Crew (the latest relayed event's, else the first configured channel; the door checks and drops it), no `team_id` is sent (Enterprise Grid is not resolved in relay mode), and a 429 is waited out per `Retry-After` (two tries). A method the door does not allow fails locally with `not_available_in_relay_mode` in Slack's own error shape, so callers handle it as any Slack error; `RealSlackClient.download_file` refuses before the host token could reach Slack's file host. The door learns the bot's own identity with one `auth.test` once the first event names a bound channel, since start-up's has none.
- Credentials stored in `~/.kiro/crew/.env` with `chmod 600`

## Code-channel workspace

`slack/code_channels/workspace/` gives each Slack code channel its own git
checkout and keeps the channel's Code tab and context bar current. It writes to
Slack only through the core's `CodeChannelsClient` (`set_context_bar`,
`set_diff_view`, `remove_view`), which maps Slack's answers to
`CodeChannelApiError` and hands every refusal to the feature's latch, and it is
attached to the core's turn hooks by `workspace/core.py`'s `install()`, called
from the core's own `install()`. The core's bind
(`routing._bind_channel`) awaits `core.prepare(binding)` before the first message
is routed: the core captures a session's project when the first turn starts, so
the worktree must exist and the session must point at it by then. The wait is
bounded by git's own per-call timeout and `prepare` never raises. Each channel has
ONE bind task at a time, shielded from its caller: a caller that times out (the
core's hook timeout) or is cancelled leaves it running and the next caller joins
it. A bind that
ends on a git error is retried by later calls, three binds at most, and so is a
destination an earlier failed create left behind that is still held open (the
route's 409 `worktree_leftover`, judged before the registered-worktree adoption,
since a registration that survived the failed create would otherwise hand the
channel that half-built tree); the create runs under the route's own
per-repository lock (`git_ops.repo_lock`), since a create can now remove a
recorded leftover at the derived path and must not run beside a dashboard
create for the same repository; reasons that describe the project or host (no
project, not a repository, sensitive path, no sandbox) are not retried. Filesystem probes on the event loop's behalf run on
worker threads.

**Gate.** Every bind and refresh first asks the core's one gate,
`binding.code_channels_on(live_config())` (= `features.code_channels_enabled`):
the user's `slack.code_channels` setting is on AND the install can run code
channels (granted scopes include `code_channels:manage`, and Slack has not
answered `feature_disabled` / `missing_scope` / `not_allowed_token_type`). The
core's client hands such an answer, whichever write receives it, to
`features.latch_unavailable`, which latches the feature off for the process
until a reconnect re-probes; nothing is posted in Slack. Off for any of these reasons,
no code in this package runs (no worktree, no Slack call, no audit row) and the
gateway behaves as it does without it.

- **Worktree (bind and turn start).** When the binding's project — or, for a
  binding with none, the project its session was created with (the dashboard's
  default) — lies in a git repository, `WorkspaceService.ensure` creates a worktree through the follow-up
  card's own `_create_worktree_sync` (`dashboard/handlers/worktree.py`): branch
  `slack/<title-slug>-<hash8>` (hash over `team_id:channel_id`, so channels never
  collide and a restart re-derives the same name) cut from `origin/HEAD`, else
  `HEAD`; the branch claimed compare-and-create, the directory claimed by atomic
  `mkdir`, checkout-filter repos refused, everything OS-sandboxed with repo hooks
  off; on Windows both git runners (`git_ops.run_git` and `run_git_capped`) set
  `core.longpaths=true`, so a tracked path past 260 characters is checked out and
  read. The base sha is recorded, and the bound dashboard session is pointed at the
  worktree (or the same subdirectory of it) through the `set_project` directive's
  `_set_project`, SEL-recorded as `code_channel_session_project` — ONCE per
  session: by the bind that made the worktree, and once for a replacement session
  that later takes over the channel. A later turn start never moves a session
  again, so a project its user picks afterwards holds and no mid-conversation
  reset is armed. A channel bound before the workspace existed gets its worktree
  the same way, on its next turn start; when the dashboard does not apply the
  project change (logged as `session … kept its project`), the session keeps the
  shared checkout until an operator sets its project to the worktree from the
  dashboard's project picker.
  A project that is
  not a repository, a missing project, a sensitive path, a filter repo or a host
  with no sandbox get no worktree and no error (`worktree_skipped` says why);
  worktree decisions are SEL-recorded as `code_channel_worktree`. For a project
  git will not open, the reason is git's own, read by the follow-up card's
  classifier (`_toplevel_probe` + `_not_a_repo_refusal`): `not_a_repo` (no
  repository), `broken_gitfile`, `git_dubious_ownership`,
  `git_permission_denied` or `git_probe_failed`. Each is a settled skip,
  audited `denied` with git's line redacted, and `/create-pr` answers with that
  reason's sentence. These five are re-checked (`workspace/skips.py`): `ensure`
  asks git again at the first turn or sweep after a gateway start, then at most
  once per `RECHECK_SECS` (60 s) per channel, and binds again when git opens the
  folder and it has a commit to branch from, or when git's reason changed. So a
  folder its owner fixed gets the channel's worktree on a later turn, and the
  bound session is pointed there. A turn that starts while that bind runs waits
  for it, whatever the interval. A session whose current project is not the
  refused folder is left where it is. The other settled skips are not
  re-checked. A record lost
  across a restart is recovered by adopting the worktree the derived branch holds.
  A tree git still locks `initializing` (a `worktree add` a SIGKILL stopped, half
  checked out) is never adopted, by derived branch or remembered checkout: the bind
  settles on the route's `worktree_unfinished` refusal, so the channel runs in its
  project and nothing is removed; when git cannot list the lock, it retries.
  A `git worktree add` (or the repository probe before it) that times out or
  fails with an OS error is stored and counted like any other git error
  (`worktree_timeout` / `worktree_error`), so the three-bind cap applies to it too.
- **Channel folder and workers (conductor-led channels).** Before the core
  creates a channel's session, its bind calls `workspace.core.plan_session`,
  which cuts the worktree and creates a folder for the channel, named for it,
  under the folder the session would have been filed in (the Code channels
  default), with the worktree as the folder's `project_dir` (through the
  dashboard's one create path, `chat_folders.create_folder_record`; SEL
  `code_channel_folder`). A same-name folder is reused only when its project
  already resolves to this worktree; a twin whose project is another directory
  (including one the create path hands back as `reused`) gets a suffixed sibling
  instead, and an existing folder's project is never changed. The sibling scan
  resolves paths on a worker thread. The session is created in that folder and starts in the
  worktree. A conductor running there files its workers under
  `<that folder>/<agent>`, so they inherit the same worktree (a folder's project
  comes from its nearest ancestor that declares one). The diff and the bar track
  that one tree and its branch: a worker commits there, on the channel branch.
  Every 15 s a watcher reads, in memory, which sessions are filed anywhere under
  each channel's folder, whether a turn is running in them and how many turns
  each has started; a turn that ended (running then idle, a new turn count, or a
  session that closed mid-turn) schedules the same refresh a bound turn does, so
  a turn shorter than one pass is not missed. A pass costs one read of the state
  file on a worker thread and in-memory scans; git, `gh` and Slack run only when a
  turn ended. While only workers are
  running the channel shows Slack's working status. A clear Slack did not take
  is sent again on each pass until Slack takes it or refuses it for good; with
  the feature off a pass only clears the working statuses the watcher set. The
  tree has one writer at a
  time: workers take turns (a conductor dispatches one worker at a time into a
  channel), and two sessions running in it at once are logged. Off git, with the
  feature off, or when the folder is refused, the spec is left exactly as the
  core resolved it.
- **Context bar.** At most five unique `info` items with Slack's documented keys
  and icons: `repo` (`owner/name`, linked to the forge; the directory name when
  the remote is not a forge; `folder` for a non-git project), `branch` (linked
  once the branch exists on the remote), `pr` and, for a live PR, `ci` (linked to
  `<pr>/checks`). The remote URL is parsed strictly and rebuilt from host, owner
  and name, so a credential in it never reaches Slack. Sent at bind and after each
  turn, only when the item list changed (it is a full replacement upstream).
- **Diff (turn end).** The turn-end hook only schedules the refresh and returns,
  so the turn never waits on git, `gh` or Slack; one refresh runs per channel and
  turns ending meanwhile queue exactly one rerun. The refresh does its `gh`, git
  and Slack work without the channel lock (which a turn start's `ensure` takes)
  and holds it only to merge what it published (PR fields and the bar/diff
  digests) back into the stored record, so a reply right after a turn never
  waits on that turn's refresh. When something else published meanwhile (a turn
  start's first bar) or the channel was rebound to another worktree, the stored
  digests are not trusted and the refresh runs once more, so what Slack shows
  last is the current state. Inside one refresh pass the PR lookup, both bars,
  the Code tab and the worker rows share one read of the checkout's branch,
  `origin` URL and pushed state (`workspace/checkout_reads.py`; a pass pushes
  nothing); the branch is reused only while the checkout's `HEAD` file is
  unchanged (a stat, no process), and nothing is kept past the pass.
  `git diff --end-of-options <merge-base(HEAD, origin/HEAD) or base sha> --`
  against the working tree — committed, staged and unstaged changes in one diff,
  external diff drivers and textconv off — plus a `new file` section per untracked,
  non-ignored file (at most 500), rendered from the file itself. The gateway reads
  those files outside the sandbox, so the read is confined to the worktree against
  an agent racing it: the worktree root and every directory are walked by fd with
  `O_NOFOLLOW`, the leaf is opened relative to its directory fd with
  `O_NOFOLLOW | O_NONBLOCK`, the open fd must be the regular file the `lstat` saw,
  and a file with more than one hard link is never read (its other name can be
  anywhere), nor is a path `is_sensitive_path` names. The per-channel record that
  names the worktree is a file, so before the gateway reads under it git must
  confirm it, with an identity independent of the checked-out branch: the
  recorded branch must be one this channel derives, and git must list the
  recorded path as a registered linked worktree (never the main checkout) at
  the create step's deterministic destination for that branch, or, for a tree
  adopted elsewhere, with that branch checked out. The agent running
  `git switch` to any branch, or detaching HEAD, inside its own tree keeps it
  confirmed; a record pointing at the main checkout, another channel's tree or
  an unregistered path fails. Git is then asked from the target's side too: the path must hold a `.git` file, be its own top level and share the repository's common git directory, so a registration forged into the shared `.git`, or a directory swapped in at the path after registration, fails as well (SEL `code_channel_worktree` denied). An untracked symlink is shown as a
  link (mode `120000` and its target text), never followed; without `dir_fd`
  support (Windows) untracked files are not rendered, and the Code tab's note names
  the platform as the reason (`render_untracked` answers `UNREAD`, which
  `truncation_note` words on its own), keeping the size-limit and credential
  sentence for the cases it describes. Everything bound for Slack —
  diff body, base/head labels and context-bar labels — goes through the gateway's
  outbound redaction (`platform.context.redact_via_context`, so an installed credential policy applies: credentials and exfiltration
  URLs) before it is sized, cut and hashed. Line-level redaction alone misses a
  credential whose markers sit on lines a hunk does not carry (the middle of a
  PEM key), so every file section, tracked or untracked, is first screened
  whole: the tracked read carries whole-file context with renames off and repo
  diff config pinned (path prefixes, blank context lines, hunk merging), both
  complete versions are checked against the same policy, a file whose credential
  only the whole text reveals is withheld, one whose credentials each sit on one
  line is masked line by line, a section whose header paths do not parse or that
  `is_sensitive_path` names is withheld, and the context is then cut back to three
  lines. The read is capped at 8× the view limit; its last, incomplete section is
  never shown. All bytes are normalized to
  UTF-8 before anything is measured, and git output is capped while it is read.
  The body is cut to Slack's 1,000,000-byte `setView` limit at a file boundary
  where one fits and then opens with a plain-text truncation note; a new file too
  large to show, a withheld file, or a name that would break the diff, also triggers the note. Published with
  `base_branch`/`head_branch` labels only when its digest changed; nothing is
  published for an empty diff, and a published tab whose changes were all reverted
  is removed when the client offers `remove_view`.
- **PR and CI.** `gh pr list --repo <owner/name> --head <branch> --state all`
  through the dashboard's source-provider runner (allowlisted `gh`, pinned
  `GH_HOST`, env allowlist, output cap, SEL record; `gh` never runs in the
  worktree), preferring an open PR over the newest one. State and CI come from
  the dashboard PR chip's own `_fetch_check_status`, which reads
  `statusCheckRollup` separately so a token without Checks access still yields
  the PR. `gh` missing or signed out keeps the PR last seen and drops its CI; a
  GitHub Enterprise host must be in `dashboard.github_hosts` (that allowlist is
  loaded before it is read).
- **Slack refusals.** Channel-specific answers (`not_agent_channel`,
  `not_authorized`, `channel_not_found` and the rest of
  `service._CHANNEL_DISABLING_ERRORS`) switch publishing off for that channel (SEL
  `code_channel_publish` denied) instead of retrying every turn. The bind that
  adopts an unbound channel again (`routing._bind_channel` ->
  `commands.forget_refusals`) clears that code, the commands' own (`commands_off`),
  the refusal notices told and the digests of the bar and commands last sent, so
  both are sent once more, and the holds kept in memory on its PR and Workers tabs
  (`tabs.forget`); a channel still refused stores its code again. When the
  clear fails (a store it cannot read included), that bind is refused before its
  worktree is cut or its kickoff posted, and the next message tries again (a channel
  Kiro Crew just opened, never unbound, opens anyway). A refresh or Code tab takedown
  that began before the clear landed (`surface.adopted_since_pass`) merges no refusal
  back and tells none; one that ran while only the session was replaced keeps its
  refusal. The install-wide answers are not persisted per channel: they go to the
  feature's process latch (see Gate), which a reconnect lifts. Any other error is
  logged and retried on the next turn.
- **Archive.** The wrap-up's Archive (`wrapup.py`) hands the worktree to
  `cleanup.release_channel_workspace`, which runs under the channel lock with no
  bind in flight (`WorkspaceService.channel_quiet`) and removes it only when
  nothing can be lost (see *Wrap-up and archive* under the agent surface); a kept
  tree and its `slack/…` branch stay until removed by hand.
- **State.** The data home's `routing` directory, `slack-code-channel-workspaces.json`
  (`WORKSPACE_STORE_FILENAME`, beside the code-channel store) holds pointers and
  digests per channel, never repository content. It names the directory the
  gateway reads outside any sandbox for the diff, so it sits behind the same
  whole-directory fence as the code-channel store (agent file tools refuse it
  on read and write, the Linux namespace and macOS Seatbelt backends mask the directory at every tier, and it is
  pre-created); a record left at the earlier `slack/` location is not read, and
  the next bind re-adopts the worktree its derived branch holds. The code-channel
  binding remembers the checkout the worktree was first cut from (`repo_root`:
  the bind copies it from the record `plan_session` just stored, since the
  worktree is cut before the binding exists, `workspace.core.planned_root`; a
  replacement binding keeps it when nothing new was planned; a root equal to
  the worktree itself is never remembered); a record rebuilt while the
  session already runs in that worktree uses it, and only when the worktree
  gate confirms the top level as this channel's tree of it. That confirmed tree
  is then adopted as it stands (`git_ops.adopt_confirmed_worktree`), even
  when the agent has switched it off the channel branch, and a remembered root
  that still confirms the tree is never replaced. It is never
  inferred from git's layout, so a submodule, separate-git-dir or bare layout,
  or a user's own feature worktree, keeps the root and base it was cut from. A record is
  checked on load: a field of the wrong type falls back to its default, and a
  `base_sha` that is not a full 40- or 64-hex object id (or a `base_ref` other
  than empty or `origin/HEAD`) is dropped and the record marked repaired, so the
  next turn start rebinds and re-derives the base. Nothing malformed reaches git
  as an argument or raises mid-turn, and a rebind that re-adopts the same
  worktree keeps the channel's folder, the session already pointed and its open
  tab.

## Conductor work board

`slack/code_channels/board/` shows a conductor-led channel's work IN the channel. A
code channel's bound session is a `kirocrew-conductor` when **Always use conductor mode**
or a pick chooses it, and then splits the work and
hands each piece to its own worker session through its work ledger; the board makes
that ledger and those sessions visible without anyone reading a transcript. It is
published by the workspace's own per-channel refresh (`WorkspaceService.refresh`, which
`workspace/core.install` builds with `board.read` and `board.publish`), in the same
pass as the context bar (the channel's own work) and the Code tab (the channel's own
diff, then each worker's own commits), read
and published outside the channel lock (held only to merge the refresh's own fields back, as for any refresh), with
one coalescing worker. No store is added: the board's pointers (`board_ts`,
`board_digest`, `board_pinned`, `board_alerts`) are fields of the channel's existing
`SurfaceRecord`.

- **Data path (`board/source.py`).** `read_board(state, binding)` is the only reader.
  It asks `scope_admits` FIRST -- the board's one scope predicate: the binding the
  caller holds is still the one the channel store holds now (same session, anchor
  and team, not archived; a caller's copy kept across awaits is never trusted, so a
  channel unbound or rebound meanwhile is refused even while the old slot's Slack
  link is in place), it still names its live bound slot, AND the
  dispatch exemption's publish clauses (`code_channel_exemption._publish_clauses`:
  its `slack.code_channel_dispatch` switch, the channel's own state and ONE read of
  the slot's outbound binding naming exactly this channel) admit it; the exemption's
  sender clause judges who drove a turn, which the board's publisher is not. So with
  `slack.code_channel_dispatch` off a code channel shows no board at all (its
  conductor can keep no ledger then either). A refusal only because the channel's
  sharing is not freshly on record re-arms the board once, 10 s later (at most once
  per channel per 5 minutes), since nothing else would. Then it reads the
  ledger of `ledger_key(binding.session_key)` through
  `handlers/work_ledger_board.own_worker_records`, the existing permitted store seam
  (no new importer of `work_ledger`), as ONE snapshot under the board's own lock;
  a board whose cache is flagged dirty reads as no board, so a report the record
  rolls back is never published (or alerted on). That reader keeps an item's
  `worker_session_key` only when the worker's own binding file names this conductor
  AND this item; otherwise the row reads as not dispatched. The scope is re-checked
  after the read. Each worker's liveness is joined server-side from the conductor
  wake gate's own resolvers (`ledger_wake.worker_running` / `worker_closed`), the
  session-status verb's pending-approval answer and the slot's queue, and reduced
  to a word. The projection is bounded: every open item becomes a row, but of the
  settled ones (accepted, rejected, abandoned) only the newest 100 in the ledger
  listing's own order (the instant of `created_at`, ties by `item_id`) do; the
  board never re-sorts by the stamp's text, which an offset change reorders; older
  ones are only counted
  (`BoardSnapshot.dropped_done` / `dropped_closed`), and every total, the summary
  line and `work_aggregate` include them.
- **Published set (`board/model.py`).** Exactly: the conductor's goal (first line, at
  most 200 characters), the item title, the DERIVED state, the first line of the last
  report `summary` (at most 140 characters), `artifacts["branch"]` (only a name
  `is_valid_followup_branch` accepts), and for a worker whose
  tool approval is pending WHAT it asks for, as one phrase of a closed vocabulary
  picked by the approval's ACP tool-call kind (`model.APPROVAL_WORDS`: "a command",
  "a file edit", "a web fetch", "a sub-agent" ...; anything else "a tool"), so the
  thread reply reads "approve a command". The board row itself shows the call (owner's
  design): a working row's STEP is the worker's call in flight, read from its slot's own
  transcript rows (the newest `tool` row of the running turn, the rows the dashboard's
  live line renders), worded `Running <command>` / `Editing <path>` / `Reading <path>` /
  an MCP tool's short name; with no call in flight, a `progress` report made during
  this turn, else "thinking". A waiting row shows the call its pending approval asks
  for the same way. `model.step_text` takes host paths out first (relative to the
  worker's worktree, `~` for home (on Windows its 8.3 short spelling too, through
  `platform_compat.short_path_name`), any other absolute path as `…/<name>`, a
  native Windows one too (`C:\x`, `C:/x`, UNC `\\server\share\x`), the
  machine's own host name replaced), folds line breaks, then `clean_text` redacts the
  WHOLE line before cutting it to 70 characters and redacts again. The turn's start
  time rides along for an elapsed time. Every text field has
  its Slack mention forms defused, then `redact_for_display` over
  `redact_via_context` (so a credential split by Slack emphasis cannot reassemble on
  screen), then the cut, then the redaction once more, last. Never the acceptance
  bar, the conductor's decision, the event log or any transcript text; `WorkerRow`
  has no field that could carry one.
- **PR and CI per row (`workspace/worker_prs.py`).** A row's PR number is the one its
  worker reported (the ledger item's `pr`). Each refresh then reads, for every row
  the plan or the rows look can show, that PR (`pr.pull_request_by_number`, a URL
  built from the CHANNEL's own repository, so a number can only name a PR there) or,
  with no number, the PR of its branch (`find_pull_request`), concurrently, off the
  channel lock, cached per `(host, repo, branch, number)` for 60 s (900 s once
  merged or closed); `gh` unavailable keeps the last reading. A worker whose
  session's project folder names another repository (`origin`, cached 60 s; host and
  slug compared case-insensitively), or an `origin` the channel cannot compare (a
  nested group, a path), gets no branch, PR
  or CI on its row, the Code tab or the wrap-up. A number the forge did
  not confirm is shown without a link or CI. The row shows `PR #12` (linked when the
  URL is https and the redaction leaves it whole), its state when not open, and for
  a live PR its checks as `CI 4/6 passing · 2 running`, read from the internal
  `ciCounts` marker `chip_refresh._fetch_check_status` adds (passed/total/running,
  skipped checks not counted; stripped before the dashboard's chip cache). The
  summary line ends `· N PR(s) open` when any are. A failing forge read leaves the
  rows without PR and CI; the board still goes out. A read whose checks part did not
  answer (`ci_settled` false) leaves the row's `pr_ci` empty and its `pr_ci_settled` false.
- **Combined Code tab (`workspace/worker_diff.py`, `workspace/code_tab.py`).** With a board, the tab is the
  channel's own diff under `Channel branch <branch> (conductor)`, then one group per
  worker with commits of its own under `Helper agent <n> of <total>: <title> · branch
  <branch> · <PR> · <state>`: `merge-base(channel HEAD, worker branch) .. worker
  branch`, read from the channel checkout's object database (nothing in the worker's
  tree is opened), only for a branch name `git_ops.branch_commit` accepts and only
  when that tip is reachable from the HEAD of the worker's own tree (a branch a worker
  only claims shows nothing). Each group passes the channel diff's whole-file screen
  and the outbound redaction (`service._screen_worker`, `_worker_header`). The helper
  agents' reads share one raw budget (`_SCAN_BYTES`, as large as the channel's own
  read's, which has its own) and the view's `MAX_VIEW_BYTES`; a worker left out
  (past a budget, beyond the plan, whose read failed, or every one when git lists no
  tree) adds the truncation note.
  The tab is sent only while the board's scope admits the channel: `setView` takes a
  required `gate` that `CodeChannelsClient._call` asks last, after every await and
  right before the raw send (one that raises refuses). Refused there, the channel's
  own diff goes instead. The workspace record notes whether the tab up may carry
  helper agents (`WorkspaceRecord.diff_workers`, kept across a restart and a rebind,
  as the tab id is): set before a send built with the board (written to the store
  first; nothing is sent when that write fails), kept when that send's answer is lost
  (`maybe_applied`) or the pass is cancelled, and cleared only when a channel-only tab
  lands (sent even when its digest matches the stored one, which may predate a lost
  send), a removal is answered, or Slack refused the send (which also undoes its
  write-ahead on disk). The store's record cap never drops an owed record. A tab whose id was never learned is replaced by `code_tab.WITHDRAWN_TAB`
  (one fixed line, nothing of the channel's or any helper agent's), whose answered id is
  then removed; Slack keeps one diff tab per channel. A replacement Slack refuses keeps
  the record owed, is tried again after 60 s doubling to 30 minutes (not on every
  refresh), and tells the owner once through a dashboard notice. While the channel's
  views are off (`slack_off`) nothing can be sent: the flag stays on disk, the pass is
  not re-armed, and the first pass after the rebind that clears `slack_off` does the
  takedown. A channel set to Off or Review refuses the board but not Slack writes, so
  its owed tab comes down in the refresh that finds it so. A channel Slack no longer
  lists us as the agent of is unbound, and its owed tab is taken down just after the
  unbind (so no refresh's send gate, which reads the stored binding, admits helper
  agents' content past it), best effort: Slack may already refuse that write, and nothing retries it while the channel is unbound. While the flag is on disk and
  the board is refused (Off or Review, or an On channel whose scope refuses it), the
  watch keeps arming that pass whatever the board message or the workers do, at most
  once per 60 s doubling to 30 minutes (not while `slack_off`), so a retry chain broken
  by a restart, a timer let go or an archive is picked up again. When nothing can be built (git unavailable, or a repaired
  record with no diff base), such a tab is taken down once the scope refuses the
  board, and kept while it admits it (the pass re-armed until it builds). A tab that
  carries workers, or must replace one, and did not land (a refusal, a failed or lost
  send or removal, a build that raised) leaves the pass unsent and re-armed, with or
  without a board read. The context bar carries no worker.
- **State mapping.** `accepted` -> done; `rejected`/`abandoned` -> closed; a pending
  tool approval -> waiting on you; a turn in flight or queued -> working; an item
  the conductor asked the person about, with its `ask` record still standing (the
  store seam's `asks_person` mark, the Board's own `awaits_person` rule) -> waiting
  on you, whatever its worker last reported; a
  `blocked`/`question` report the conductor already answered (a `decide` at or after
  it, the ledger's own rule) or a `done` its evaluator failed -> idle (lost when the
  session is gone); a `blocked`/`question` report with
  reason `needs_human`/`approval` -> waiting on you, any other -> blocked; a gone
  session -> done if it last reported done, else lost; a `done` report -> done;
  otherwise idle. The overall state is done / needs you / working / stuck / idle, and
  the aggregate line names the non-zero counts, most urgent first, then the done
  count ("1 needs you · 2 working · 1 of 4 done"). Totals count every item.
- **Order.** The rows on display (the plan, the plain rows, the Workers tab) are
  listed most urgent first (`model.by_urgency`): needs you, blocked, lost, working,
  idle, done, closed, in dispatch order within a state. The snapshot itself keeps
  dispatch order.
- **Look (`board/render.py`).** A context line ("Work board · updated HH:MM UTC" and
  the lead session's dashboard link), then ONE Slack `plan` block titled with the
  aggregate (the plain-rows look shows the aggregate in bold instead): one task per
  direct worker (`task_id` = the item id; the title without a `#123: ` prefix every
  row shares), status `in_progress` (Slack's spinner) only for working, `pending`
  (the empty circle) for idle, waiting on you and the "+N more" fold, `complete`
  for done or closed, `error` for lost, blocked or rejected. Slack shows a task's
  `details` only once the task is opened, so every title leads with the row's state
  in fixed words (`render.state_word`): "Needs you: ", "Stuck: ", "Lost: ",
  "Working: ", "Idle: ", "Done: ", "Rejected: ". An idle row whose own pull request
  says what it waits on names it: "Idle, waiting on CI: " while its checks run,
  "Idle, waiting on review: " once they pass on an open one (`model.idle_wait`,
  forge facts only). A Conductor thread's row that needs the owner says what for in
  fixed words ("approve its tool call", "answer its question"), never the question
  itself. `details` the step (`Running` + the call in code style +
  `· 4m`), "approve `<call>` · Open in dashboard" for a waiting row (a link to the
  worker's session), or "Idle · 12m · <last progress note>". At most 50 tasks: 49 plus "+N more". No custom
  emoji: Slack's own spinner, empty circle, check and error are the only marks. Every edit gets
  new `block_id`s. A Slack that refuses the plan (`invalid_blocks`,
  `invalid_blocks_format`, `feature_disabled`) gets the same content as mrkdwn rows
  at once, logged once, for the rest of the process. The message `text` stays the
  plain aggregate for notifications.
- **Board message (`board/publisher.py`).** Posted once and pinned (`already_pinned`
  counts), then edited with `chat.update` when a digest of what it RENDERS (the
  "Updated" stamp left out) moved, and at least every 60 s while a row is working or
  waiting, so the stamp is never older than that. One board is edited at most once
  per 20 s (`chat.update` is Tier 3, 50+ a minute per workspace); a change inside
  the gap re-arms the channel's refresh for when it ends. A failed edit or post is
  retried through the same refresh with backoff (5 s, x3, at most 300 s, or a 429's
  `Retry-After` when longer), logged once per failure spell, and no pass edits the
  board before that wait is over (`publisher.holding`: the stamp's own re-arm and the
  watch's backstop answer `deferred` until then). Whether a failure is
  retried and how long a 429 asks to wait are `slack/retry.py`'s
  (`is_retryable_slack_error`, `_retry_after_secs`): a rate limit, a 5xx or a
  transport blip is retried. The board also retries Slack's own "try again"
  answers (`internal_error`, `fatal_error`, `request_timeout`,
  `service_unavailable`, sent as `ok: false` on a 200), a list kept in
  `board/publisher.py` so the shared rule's other callers keep theirs. Slack's
  other refusals are not retried on a timer. A
  message Slack no longer has is reposted and pinned again, and a live board's pin
  is put back every 10 minutes. The manifest's code-channels group asks for
  `pins:write` for this pin. A pin that fails (an install that has not re-approved
  the updated manifest yet) is tried again only every 10 minutes, not on each
  publish, and at once on the next publish after a scope probe records
  `pins:write` as granted. A row that newly waits on
  a person gets ONE threaded reply under the board mentioning the owner
  (`state.owner_id`): once per waiting spell of the item (`<item_id>:waiting`, kept
  only while the item waits, so a worker repeating its report pages nobody again),
  once per pending tool approval (`<item_id>:approval:<key>`, forgotten when the
  approval is answered, so the next one pages again), and never sooner than 60 s
  after that item's last page (a page held back is sent by the pass the gap
  re-arms). Every write checks the `channels` policy and the archive stamp first,
  and the Stop fence right before it (no await between). Deep links are
  `session_deep_link` over the dashboard (or opted-in tunnel) origin and NEVER carry a
  click token, because the board is in a shared channel.
- **What a Stop covers.** A Stop (native or `!stop`) stops the channel's own
  session, the running turn of every helper agent the store records for it
  (`stop_helpers.stop_helpers`: `store().workers_of`, never the crew-log tree; read
  again after the stops, so a helper born or started during the Stop is
  stopped too) and the sub-agents of each (`cancel_for_parent`, before their
  parents' turns, since a parent's hard Stop stops the ones sharing its process
  uncounted, and once more at the end), and fences the
  work in flight at the press (`surface.mark_stopped`, before any await): that
  turn's own turn-end refresh is skipped, and a board pass admitted before the
  press writes nothing more. The session and its running helpers are stopped
  together, so no helper waits out another's soft-stop budget. Each running helper gets
  `stop_slot_turn(escalate=True)` (a pending approval is rejected; a second press
  escalates) and one SEL row per stop call; one that ended meanwhile answers "not running" and
  is not counted, and one idle at its call that has started a new turn by the
  second read is stopped then (a second call, a second row); one whose compaction declined the stop is counted in the
  reply as not stopped (a second press forces it), and one whose stop was refused,
  failed or was cancelled midway is audited as `result=error` and counted in the reply as not stopped
  (so is the channel's own session when its stop raises, or `result=refused` when
  it is refused). A
  sub-agent sweep that failed is said even when a later sweep works, since it may
  have stopped some before failing. After the stops, an idle channel's status is
  set back to `active` only if its session is still idle; the channel's own
  session is stopped once, at the press, and is not read again (a turn a person's
  next message starts during the Stop is theirs). Whether it runs is read at the
  press, before any await (`stop_channel`), so a message sent after an idle
  channel's Stop is not stopped, and neither is a helper report or wake that
  starts the channel's session during the sweep. The board also watches the
  sessions filed in the channel's folder and the crew-log children its last board
  names; a running one the store does not record as a helper agent is not stopped,
  and the reply counts it as still running (`stop_helpers.left_running` over
  `BoardCache.watched_sessions`, empty when the board's scope refuses the channel,
  read right before the reply's send with no await between). After the fence,
  `routing._stop_bound` hands the rest to `stop_helpers.stop_channel` (the stops,
  the status settle, the SEL rows and the reply). The reply says how many it
  stopped ("Stopped N: this channel's session, K helper agents and M
  sub-agents.") and names none of them; with none
  stopped and nothing to report, `!stop` says "Nothing running." and the native Stop posts nothing. A
  Stop does not hold anything afterwards: a message queued for a stopped helper,
  its AutoNudge or patrol, or a send from the channel's session can start it
  again. Holding them until a person writes is the follow-up hold change. The board's
  own passes (`surface.own_pass`: every refresh and the watch's scope checks) are
  fenced by their admission alone, and the next helper-agent turn start or end,
  approval, ledger move or re-arm republishes the board and the needs-you
  replies.
- **When a board write goes out.** The board's four writes (post, edit, pin and a
  needs-you reply) are its only writes of the helper agents' content, besides the
  Code tab (gated as above) and the wrap-up's outcome lines (below). Each board write
  re-checks the board's scope and the Stop right before its raw send, with no await
  between: the publisher asks `_writable` right before the raw client's call, which
  awaits nothing before its HTTP request. `test_slack_code_channel_commit_point.py`
  lists every such writer, so a new one fails until it is gated. A board counts as
  published only once its writes reached Slack. A pass that read a board and did not
  get it out (fenced by a Stop, failed) arms exactly one re-publish (`board.settle`):
  the channel's one re-arm timer, armed in a clean context, debounced and backed off
  up to 5 minutes, kept when a re-armed pass cannot read its record, and dropped when
  the re-armed pass finds the board sent or the channel no longer admits it.
- **Sidebar field (`work_aggregate`).** Each board read also writes the conductor's
  dashboard slot field `work_aggregate` (`board.model.work_aggregate`), pushed through
  the dashboard's existing per-field `slot_patch` frame only when it changed:
  `{"state": "waiting"|"stuck"|"working"|"done"|"idle", "label": <the board's
  summary line>, "counts": {"working", "waiting", "stuck", "done", "total"}}`.
  `state` is worst first: any worker waiting on you, else any blocked or lost, else
  any working, else `done` when every item is settled, else `idle`. `None` when the
  channel has no workers or no board. The sidebar collapses the conductor's workers
  under its row with it.
- **Status.** `agents.sessions.setStatus` takes no text in a code channel (no
  `loading_messages`), so the aggregate lives in the board. Between the conductor's
  own turns the channel's status follows the workers (`WorkspaceService._worker_status`):
  `suspended` while a row waits on you, or the conductor's last turn ended waiting
  (`status.after_turn`); `processing` while a worker runs; otherwise back to what the
  conductor's turn end showed. With nothing running and that turn end `active`, a busy
  status the driver still owes a clear (`status.owes_clear`) goes back to `active` too,
  even when the watch no longer holds its own record of it (a conductor task that fired
  no turn hooks, or a turn-end `active` Slack did not take), within `_STATUS_RETRIES`
  tries per conductor turn. No reaction ladder in a code channel either
  (`binding.no_reactions`, read by the native turn, the transport renderer and the
  queued-message mark); every other channel, DM and thread keeps it.
- **Refresh triggers.** The watcher (`WorkspaceService.watch_tick`, every 15 s, started
  at gateway boot) watches every bound channel, folder or not. Besides the sessions in
  the channel's folder it watches the conductor's workers BY LINEAGE: the code-channel
  store's worker records for the bound session (`workers_of`, written at each worker's
  birth) plus every session the last board names; one level only, so a worker's own
  sessions are neither watched nor shown, and a worker in its own worktree counts the
  same. A worker's turn start (debounced), end, or closed session refreshes the board;
  a tool approval raised or answered on one (the slot's own registry and the
  coordinator's) does too, matched through the board or, before any board names it,
  through its worker record. Every ledger write (`work` fold advance) does. While a
  row is working or waiting, the watcher refreshes the board at least every 60 s;
  it stops when all is idle or done.
  The first pass after a restart reads again every board the surface record names.
- **Channel PR.** A refresh only the board triggered re-reads the channel's own PR at
  most once a minute; any turn end in the channel always re-reads it.
- **Context bar.** One **Workers** item leads the bar: the board's tally in short words
  (`board.model.bar_label`: `2 working · 1 needs you`, `3 of 3 done`), linked to the
  pinned board message (its `chat.getPermalink`, read once per board message and kept
  on the surface record). It rides only a bar sent with the channel's binding and is
  scope-checked right before that send; a refresh sends the bar again once its board is
  known (a digest match sends nothing). The bar's ONE PR slot is the channel's own PR;
  with none (and no Create PR) it shows the board's newest open or draft worker PR
  (highest number), which rides with the board and so only where its scope admits
  it. The label is counts only, so
  a worker's new report line edits the board without resending the bar.
- **Triggers.** The conductor's own turn end (the core's hooks); a session in the
  channel's folder starting or ending a turn (the workspace's own folder watcher,
  `watch_tick`: an end refreshes as it always did, a start -- idle to running, or a new
  turn generation while running -- refreshes a channel that has a board); a tool approval raised on or answered for one of its workers
  (`slot_turns.register_approval` calls `board.note_session_turn(slot.key)` on
  registration and from the approval future's done-callback, one dict lookup for any
  other session); and its ledger moving (one unkeyed crew-log
  bus subscription to `work` fold advances, made when the workspace's watcher starts,
  filtered on the bus thread and hopped to the gateway loop). A conductor not yet on
  a board is looked up in the code-channel store's in-memory bindings (a key bound to
  no channel is not looked up again for 30 s, or until a channel is next bound), so
  its first `goal`, `create` or
  `bind` posts and pins the board instead of waiting for its turn to end. A turn end -- the conductor's or a folder session's --
  refreshes with no debounce of its own and re-reads the channel's PR; a turn start,
  an approval and a ledger move arm the refresh through a 3-second debounce, which a
  rerun coalesced into a running refresh keeps, so a burst of reports costs one
  publish.
- **Sidebar.** Workers already nest under their conductor through the session tree's
  creator edge, and `session_create` files each one in the channel's own folder at
  creation; a channel whose session turned conductor mode on keeps its workers out
  of folders, as conductor mode does everywhere. The board writes no `folder_id`:
  it only reads, and it follows its workers by lineage, wherever they are filed.
- **In a Conductor thread** (the thread-conductor RFC, [#41214](https://github.com/kirodotdev/KiroCrew/pull/41214),
  part C). The same board, posted INTO the thread by `board/thread_board.py` instead of
  the workspace refresh (a thread has no folder, worktree, Code tab or context bar).
  Its records are keyed by `surface_store.room_key(binding)`: the channel id for a code
  channel, `<channel_id>:<anchor_ts>` for a thread, so a channel's threads never share a
  message. The one message is posted with `thread_ts` set to the anchor and edited with
  `chat.update`; it is NOT pinned (`pins:write` is a code-channel scope and a pin on a
  thread reply would surface in the whole channel), and no permalink, live summary, tab
  or `agents.*` call is made, so it needs no new scope. Unpinned, it would sink under
  later replies, so when the board is edited and one bounded `conversations.replies` read
  (`publisher._buried`) shows a reply newer than it, the board is posted again at the
  bottom, its new ts stored, and the old message deleted with `chat.delete`
  (`publisher._retire`; already gone counts as deleted). An old board Slack will not
  delete is edited to one pointer line (`publisher.MOVED_TEXT`), and a permanent refusal
  puts the thread in `publisher._move_refused`, so its board is edited in place for the
  rest of the process. The stamp refresh of a working or waiting board (`STALE_SECS`) is
  such an edit, so a reply that changes no row buries the board for about a minute at
  most; a board with no such row moves only when it changes. A move waits out the same
  edit gap as an edit. The look is `brief`: one row per
  worker with the title (linking the worker's dashboard chat), a one-word state, and its
  PR and CI; the plan look shows the same and an "Open in dashboard" link per task.
  `render.brief_snapshot` takes the summary, step, branch, approval wording and goal off
  every row BEFORE the render, so the thread never carries what a worker said or ran.
  The needs-you page goes into the thread (to the anchor) with the title and the link
  only. Scope is `source.scope_admits` as for a code channel, with the thread binding
  read from `thread_bindings` (an ended thread, a switch that is off, or a room that is
  not admitted shows nothing; `slack.thread_conductor` is the switch). The refresh
  triggers are the package's own (`note_ledger_write`, `note_session_turn`, which find a
  thread through the store's live `thread_bindings`); the conductor's own turn end is not
  one, as a thread's turns fire no code-channel hooks. PR and CI are read as a code
  channel's are (`WorkerPrs._fill_worker_prs`) from the conductor session's project; a
  project `gh` cannot read leaves the PR number the worker reported, with no CI.
- **A channel's Conductor work in one canvas** (`board/canvas.py`, issue
  [#44337](https://github.com/kirodotdev/KiroCrew/issues/44337)). A thread's board is
  inside its thread, and a channel has one per Conductor thread, so `board.publish`
  also calls `canvas.sync` for a thread binding, before the board message goes out.
  It runs only while the install's recorded bot scopes hold `canvases:write`
  (`features.granted_scopes()`; unknown reads as not granted), so an install without
  it makes no canvas call at all. Invariants:
  1. *Only its own canvas.* The first thread with work in progress makes one canvas
     per channel with `canvases.create` and the channel id (Slack tabs it there);
     its id and document digest go into memory as soon as Slack answers and are
     saved onto the surface record keyed by the channel id (`work_canvas_*`) before
     any further call; a failed save keeps the pointer in memory and retries on
     later passes at most once a minute, even with unchanged work and a known link,
     so a restart loses the pointer only while its save is still pending.
     Its permalink (`files.info`) is read after
     that, and asked for again on later passes, at most once a minute, while it is
     not known. Every later write is one `canvases.edit`
     `replace` of that id's whole document. No call names the channel's own canvas
     or any other canvas, and nothing is deleted. After the create the channel's
     access is set to `read` (`canvases.access.set`, best effort), and the page says
     edits are replaced. A canvas Slack no longer has (`canvas_not_found`) is made
     again by the next thread with work in progress; taking a thread out never
     makes one.
  2. *Nothing more than the thread board.* One section per Conductor (keyed by its
     session, so a Channel Conductor that moves between threads keeps one): the
     thread's permalink, the board's summary line, and a table row per task from
     `render.brief_snapshot`: name, state in the board's fixed words, PR and CI, the
     worker's dashboard link. No goal, summary, step or branch. A task name, the
     only agent-written text, is written as a code span with backticks and pipes
     replaced, so no markdown in it (an unfurl `![](...)`, a mention, a link) is
     parsed; every link is an inline `[text](url)` whose URL passed the board's own
     `_linkable` check and holds no bracket.
  3. *Only work in progress.* A thread whose rows are all settled, a thread that
     ended (`thread_board._refresh`) and a Channel Conductor turned off
     (`channel_handler`) leave the canvas; with none left it says so. A queued
     refresh of an old anchor keeps the section while a live binding in the same
     channel still names that Conductor session. A thread the
     scope stops admitting keeps its last rows, as its board message does.
  4. *Cheap writes.* The document carries no time stamp, so a stamp-only refresh
     writes nothing; a changed document is written at most once per 20 s per channel
     (`MIN_WRITE_GAP_SECS`), and a write held back rides the board's own re-arm
     (`canvas.take_retry`). The same send gate as the board message
     (`publisher._writable`: scope, Stop) is asked right before each write.
  5. *One writer per channel.* Threads of one channel write under one lock per
     channel, each replacing only its own section. `_sections` holds what the canvas
     shows: a thread's new section joins it only once its own send gate passed and
     Slack took the write, so rows a Stop or a scope change refused never ride
     another thread's write. The conductors with a section are on the record
     (`work_canvas_sessions`); after a restart the first write asks each of the
     others for its section through its own board refresh (`note_ledger_write`).
  6. *Failure is quiet.* A rate limit, a Slack-side error, `canvas_editing_locked`
     or the channel policy's own refusal waits 60 s, doubled per failure in a row up
     to an hour (or Slack's `Retry-After`), and is tried again: by the board's
     re-arm for a live thread, by a timer of its own for a thread that ended, which
     has no board refresh left. Any other refusal
     (`missing_scope`, a plan without canvases, a channel that takes no tab) turns
     the canvas off for that channel until the gateway restarts, with one warning;
     the thread board is published as before and nothing is posted to the channel.
  The board message links the canvas from its header (`render.Tabs.canvas`). A code
  channel makes none of these calls: its plan canvas and pinned board are unchanged.

## Code-channel agent surface

`slack/code_channels/surface.py` wires what a code channel's bound agent and its
people can do beyond chatting: tools (`tools.py`), runtime slash commands
(`commands.py`) and the wrap-up / archive (`wrapup.py`). Gate: the same
`binding.code_channels_on` the core uses (toggle on AND the install can run code
channels); while it is shut the tools refuse, the slash and button handlers return
"not mine" so `events._handle_slash` and `interactions.dispatch` run unchanged,
the hooks never fire, and `kirocrew-core` lists none of the tools.

- **Tools are pinned to the caller's own channel.** `code_channel_set_view`,
  `code_channel_publish_plan_canvas`, `code_channel_read_plan_canvas`,
  `code_channel_set_context_bar`, `code_channel_rename`, `code_channel_set_status`, `code_channel_wrap_up`
  (`mcp_tools/code_channels.py`) resolve the caller through
  `require_strict_session_key` (no `/proc` walk, so a sub-agent never resolves to
  its parent) and POST to the STRICT route `POST /api/slack/code-channel/tool`.
  The route refuses unless the transport attests the `X-Session-Key`
  (`session_key_is_attested`), maps it to its dashboard slot
  (`caller_access.caller_slot_key`) and takes the binding whose `session_key` is
  that slot AND whose Slack link still resolves to it (a replaced session loses
  its channel). No argument can name a channel: `channel`, `channel_id`,
  `team_id` and friends are refused before anything else; the plan tab comes only with the
  channel's own plan canvas. An archived channel, or one whose
  turn Slack's Stop silenced (`agent_sessions.fence`), is left alone. Every call
  writes one `slack.code_channel.tool` SEL row (allowed / denied / error), and
  every Slack write first passes the `channels` outbound ceiling. There is no tool to create a channel, archive one, or reach another.
- **Content rules.** Agent-authored text passes every redaction pass
  (credentials, inside URLs too), a context-bar link redaction would change
  is refused, and broadcast and user-group mentions are neutralized. HTML views are sent with no
  `csp` resource domains (self-contained only); their CSS may hold a non-empty quoted string only in
  a selector, `url()` (https: only), `@charset` or a font / grid-template-areas property, never where it can show as text
  (`content`, `quotes`, list markers, custom properties), and every string still passes the credential screen; Block Kit views are display-only (there is no canvas `set_view`)
  (an allowlist of section / header / divider / context / rich_text / markdown
  blocks, no accessories or `action_id` elements, no remote media); `set_view` type `diff`
  takes no other argument and is refused in a Conductor thread (no Code tab there): the Code tab keeps one writer, so the call runs the channel's own
  refresh pass now (`CodeTab.show_code_tab`, serialized by `schedule_refresh`, every gate a
  refresh asks) and says whether the tab holds a diff; when it does not, the agent is told to
  send the diff as an html view. The wait is bounded (`SHOW_WAIT_SECS`, under the MCP call's
  timeout): a pass still reading PRs or CI goes on alone and the agent is told to send the html view. `conversations.canvases.create`
  answered `channel_canvas_already_exists` is never retried and never adopted (a
  canvas this gateway did not create may be a shared document).
- **Plan canvas read-back (`code_channel_read_plan_canvas`).** Takes no argument (a
  channel or canvas id is refused like any other). It reads the channel's OWN recorded
  `plan_canvas_id` with `getCanvas` (open threads only) and returns the markdown (cut at
  50,000 characters), the title and the newest open comments and replies that fit 35,000 characters (at most 100), so the whole answer stays under the 100,000-character tool response cap,
  an agent that lost the plan to a restart or compaction can read it before it
  revises it. Everything passes the channel redaction and is framed as content to read,
  not instructions. Comments follow delivery's own gates: only authors who may use Kiro Crew
  (or the bot itself) are listed, and none when the workspace, `channels` or per-channel
  inbound gate refuses the channel (`comments.inbound_admitted`, shared with the read-back). No recorded canvas answers `no_plan_canvas` without calling Slack;
  `canvas_not_found` is reported as a deleted canvas. It never marks a comment seen:
  delivery stays `comments.py`'s. `has_more_comments` / `has_more_replies` (Slack drops
  all but the newest 100 threads and 100 replies each) become a note in this read and in
  each comment message the poll or turn end delivers. `setCanvasContent`'s
  `sections_changed_count` of 0 makes `code_channel_publish_plan_canvas` answer
  "unchanged" (a missing count is never read as unchanged). `agent_content_hash` is
  not sent: it only lets an agent detect human edits, and the Plan tab is
  `access_level: "comment"`, so only the agent edits the text.
- **Context bar.** The workspace is the one publisher. The agent's items
  (`<config dir>/routing/slack-code-channel-surface.json`, beside the core's
  binding record inside the already-fenced `routing` directory, written before it is adopted
  in memory, always off the event loop) are merged after its
  repo / branch / PR / CI items by `agent_bar.merge` inside
  `WorkspaceService._publish_bar` (five items, keys unique, the workspace's keys
  reserved); `republish_bar` publishes at once when the agent changes them.
  Slack keeps the FIRST five of a longer list and only warns
  (`too_many_context_bar_items`), so the workspace budgets the bar itself
  (`workspace/context_bar.py`), in priority order: **Workers** (a conductor-led
  channel), repo, branch, the **Stop** action while the bound session's turn runs
  (decided when the bar is SENT, so a refresh racing a turn start or end never sends a
  stale one; `on_turn_start` adds it from the last published state with no git read,
  the turn end's refresh drops it), then ONE PR slot: the channel's own PR with its CI
  in one label, else the **Create PR** action when there is no PR at
  all, `pr_capability` holds and the branch has commits past the Code tab's own base
  (`_fork_point`), else the newest open or draft PR a worker opened in the channel's
  own repository (`_worker_pr`, read from the board snapshot, so it is dropped with the
  board wherever the board's scope refuses; a merged or closed one drops off, the
  board keeps it). That is five at most; the agent's items and then **Open in
  dashboard** (a `session_deep_link`, never a click token; only an https one) take only
  a slot left free. Icons: **Workers** `life-ring`, **Stop** `terminal`, the PR item
  and **Create PR** `link`, repo `folder`, branch `branch`, dashboard `link`; the PR,
  Create PR and Workers icons are `context_bar.py` constants. A bar is not resent
  when it matches the last send that landed
  (kept in memory per channel, whichever publisher sent it, and stored as `bar_hash`). The agent may not use any of those keys (`agent_bar.reserved`), and its
  tool reports what the last built bar actually shows (`published_keys`). An action item
  never carries a `url` (Slack would save it as info), and `set_context_bar` refuses
  a list outside Slack's schema (five items, key 64, label 128, url 2048 https, the icon
  set) before sending. The agent's own items stay links: the actions are Kiro Crew's.
- **Actions (`actions.py`).** The manifest does not subscribe `code_channel_action`,
  because Slack's manifest editor refuses it as a bot event; `events._on_event` still
  hands any such event Slack delivers to `actions.dispatch`, and whether a click
  arrives is open question 2 of the Code channels RFC. `stop` goes first, ahead of every other gate: it builds an
  `agent_session_stopped` for the whole channel (its own de-dup key) and is asked
  exactly what Slack's own Stop event is (`session_events.admits`: the feature, or a
  bound session still running, and the workspace; then `session_events.handle_stopped`:
  the owner or an allowed user, then the code channel's stop handler, which stops the
  channel's session, its helper agents and their sub-agents; the presser is told
  "Nothing is running." privately only when none of those ran at the click). Every other
  key gets the feature gate, a redelivery check (`event_id`), the per-workspace origin
  gate, the `channels` inbound ceiling and must be in a bound code channel;
  `create-pr` runs `commands.run_command` exactly as `/create-pr` (`via=action` in its
  SEL row). A refused person gets an ephemeral; any other key is refused. SEL:
  `slack.code_channel.action`. Slack does not yet document the event body, so
  `actions.parse` reads the channel, user and key from the spellings its other events
  use, refuses a body naming two different users, and logs the first body's field
  names (never values).
- **Plan-canvas comments (`comments.py`).** Slack sends no canvas-comment event, so
  `agents.conversations.getCanvas` (open threads only) is read at each turn end of the
  bound session (one that ended normally) and by a 60 s poll over idle channels with a
  plan canvas (25 a pass, idle ones only, every skipped channel stamped so none
  starves the rest). A stopped turn's unwinding reads and publishes nothing
  (`surface.channel_stopped`, the stop fence).
  New comments and replies (never our own) become one message per commenter, redacted
  and framed as feedback, delivered through `routing._route_to_slot` like a typed
  message; a commenter who may not use Kiro Crew, or an origin that no longer admits
  the bot, is skipped and audited. Right before the route the edition message gate
  is asked for each commenter (`message_gate.turn_admitted`); a refused batch is not
  routed and is marked read, so the poll does not ask again. A comment delivered
  once is never delivered again,
  whatever a listing shows: delivered ids are stored only after the delivery
  succeeded, never pruned because Slack's listing (the newest 100 threads, 100
  replies each, no resolved threads) left them out, and bounded at 10,200 by dropping
  the oldest by Slack ts behind a floor that only rises (`canvas_floor`), so nothing
  dropped reads as new; a canvas created before read-back has its existing comments,
  and all older than them, baselined. At most 20 per read, 1,000 chars each.
- **View tabs (`views.py`).** Every tab this gateway opens is recorded on the surface
  record; that record is the only proof a view is ours. `listViews` is read from its
  `session_views` list (every view of every type; the older `views` list, html views
  only, is read only when `session_views` is absent).
  Slack counts a channel's views in two groups, and the budget follows it: up to 10
  native PR tabs (`pr-<n>`, type `pull_request`; `views.MAX_PR_TABS`), and the other
  views -- the channel's own tabs (Plan `plan`, the Code tab's diff, Workers
  `workers`), never removed to make room, and the agent's html/block_kit tabs. A PR
  tab is never removed to fit another kind of tab, and no other tab is removed to fit
  a PR tab. A `setView` refused `too_many_views` reads `listViews`, drops record
  entries Slack no longer lists (a vanished Plan tab is re-attached on the next
  publish), removes ONE listed agent tab of ours (least recently written) and sends
  the write once more. A PR tab's `setView` refused `too_many_pull_request_views`
  (another app's PR tabs count too) removes ONE listed PR tab of ours that the caller
  named -- held by no wanted PR, for an older PR, and under the same fence as the tab
  being written, so a worker's tab never gives way to the channel's own PR -- and
  sends the write once more. With nothing of ours to remove the tool says so (a PR
  tab is held for 10 minutes and logged once). The record holds up to 24 entries. The
  agent's tool refuses the reserved keys (`plan`, `workers`, `diff`, `pr-*`) and
  `type=pull_request`.
- **PR tabs and the Workers tab (`tabs.py`).** Published by the workspace refresh on
  its own snapshot, before the board. PR tabs: the channel's own PR and the board's
  worker PRs, open or draft and forge-confirmed, the newest ten by number
  (`tabs.wanted_prs`); upserted by `pr-<n>` (name `PR #<n>`, `pr_url`), removed by
  recorded view id only on evidence -- the PR seen merged/closed, or ten newer open
  PRs seen -- so a pass whose board or forge read failed removes nothing; nothing is
  sent while the record already holds the wanted set. A removal Slack refuses with
  `not_view_owner` leaves the view to its owner and drops it from the record. A tab
  the record does not hold is removed by key once its PR settles; when a view of
  another type shares the key (`ambiguous_view_key`) the PR view is taken from
  `listViews` and removed by its id. Recorded tabs are re-checked against `listViews` at most every
  15 minutes so a tab someone removed is reopened. The Workers tab: a `block_kit` view
  (`render.workers_view_blocks`) from the board's own snapshot (so its text is the
  board's redacted, de-pinged, host-scrubbed set), per worker the title, a status line
  (state, the call in flight, elapsed), the PR linked to its tab with the CI count, and
  Open in dashboard (a url button, no credential) plus Stop (outlined, confirm dialog)
  while working; settled workers fold into one line each; a board with no rows leaves
  one empty state. Written only when its blocks (minus the "Updated" stamp and the
  elapsed counts, which refresh every 5 minutes) changed, at most every 15 s; a failed
  write holds every send for its backoff (5 s x3, capped at 5 min), re-armed through
  the board's own refresh. Every tab write re-checks the archive/Stop/`channels`
  fences immediately before it is sent, the retry after making room included, and so
  does every removal the tab paths make (a stale PR tab, or a view removed to make
  room). A refusal is logged once per channel/tab/code
  and never breaks the channel: `invalid_view_type` is not asked again in the process
  for that channel and view type, `invalid_pr_url`, `unsupported_pr_host` (a PR not on
  github.com) and `not_view_owner` for that PR, `too_many_views` or
  `too_many_pull_request_views` with nothing of ours to remove after 10 minutes.
  `pr_link_failed` (the view is saved; Slack asks for the same call again) is repeated
  on the back-off five times, then not again in the process. The
  `github_not_connected` warning comes on an `ok` answer: the tab is recorded and not
  sent again, and the Code tab's diff is published beside it as always. A PR tab
  removed to fit a newer PR runs one more refresh so the board drops the link.
- **Tab deep links.** A `rich_text` `channel` element with `tab_id` = the `setView`
  `view_id` (the Code tab's static `code`), only ever from ids recorded as ours and
  shaped like Slack ids. The board (plan look) gets a `Tabs: Plan · Workers · Code` line and
  each task's `PR #n` links its PR tab (else GitHub); a board refused with the links
  is resent without them before the plan look is given up. The wrap-up links the Plan, Code
  and PR tabs and is reposted without them if refused; a later edit of it (Archive, an
  unsaved wrap-up's retirement) while the board's scope refuses the channel drops the
  whole tab line (`wrapup._shown`). Context-bar items take only a
  `url` (no tab id), so the bar keeps its GitHub links. The Plan tab's id is the
  recorded `plan_view_id`, so a channel with no Plan tab links none.
- **Stop from the Workers tab (`worker_stop.py`).** A `block_actions` click
  (`kc_cc_worker_stop`) passes `actions.admit` (one user, workspace, `channels`
  policy, bound channel -- the context bar's gates), then: the payload container's
  view id must equal the channel's recorded Workers view; the presser must pass
  `actions._may_stop` (the channel Stop's rule); the button value is an item id
  resolved on THIS channel's board via `board.source.read_board` (the scope-checked
  conductor ledger read) -- a session key in the payload is never read, and the
  container's own `view_id` is required (no fallback). Because that read awaits, the
  `channels` policy (an off-loop read) is asked again as the last await, and then a
  SYNCHRONOUS final gate runs with nothing between it and the stop (the rule
  `session_control.stop_target` follows): code channels are still on and the click's
  workspace still admitted (`actions.admit`'s in-memory gates), the channel's in-memory binding is still the
  admitted one (same session and anchor, not archived), the view is still its recorded
  Workers tab, `_may_stop` passes again, the slot is not the conductor's nor (per the
  store's worker lineage) another conductor's worker, and the session the cancel will
  address (`turn_stop._cancel_target`, the running turn's own identity) resolves back to
  that worker's slot. Then `worker_stop.stop_one_worker` stops that one helper through
  the channel Stop's own path for one helper (`stop_helpers.stop_one_helper`): its turn
  (`stop_slot_turn(..., escalate=False, cancel_key=<that key>)`, started with no await
  after the gate), then its sub-agents (`subagents.cancel_for_parent`), so it ends as the
  channel's Stop leaves a helper; nothing is held, so a queued wake can start it again
  until the hold change lands. A worker whose turn has ended at the final gate is
  answered "isn't running", and its sub-agents are still swept
  (`stop_helpers._cancel_subagents`), as the channel's Stop sweeps an idle session's.
  A repeat within 5 s is answered, not re-sent; a declined
  stop (compacting, no active turn) is said as such and may be pressed again. Every
  decision (repeat and internal error included) is audited as
  `slack.code_channel.stop`; refusals are ephemeral. `kc_cc_worker_open` is a no-op.
  A stop carried out is noted in `board/stops.py` (the clicker's Slack user id, the
  `HH:MM` UTC, and the worker slot's `_turn_generation`); the board's one read path
  (`source.read_board` -> `project(stopped_of=...)`) puts it on the row as
  `stopped_by` / `stopped_at`, so the board (plan task details, and the mrkdwn rows)
  and the Workers tab both read "Stopped by @user · HH:MM" with no Stop button, and a
  new turn generation (the worker's next turn) clears it. The refresh the stop
  schedules skips the board's and the Workers tab's edit gaps once
  (`stops.take_urgent`), so it shows within seconds. Done workers fold into plain
  `Done: <title> · PR #N · CI x/y` lines, the PR linking its tab.
- **Resource and live summary.** A channel PR sets `agent_resource`
  (`pull_request`, `github`, `<title> (#N[, merged|closed|draft])`, redacted, within
  Slack's limits), resent only when it changes. The channel-wide
  `code_channel.pr_status` (`publishing.publish_pr_status`, a `setProperties` call of
  its own) is Slack's rollup (`context_bar.pr_status_rollup`: `blocked`, `open`,
  `draft`, `merged`, `closed`, first match) over the channel's own PR and the worker
  PRs on the pass's board. A worker's PR counts by its state and checks, and only
  while the board's scope admits the channel: a value it is part of asks that scope
  again right before the send, and a channel with no board (none kept, or the scope
  refuses it for good) follows the own PR alone. A pass that could not read the board
  while the scope still admits it, or refuses it only in passing, leaves a status a
  worker's PR was part of as it is (`pr_status_hash` ends `+workers:<session key>`
  for such a value, so a channel bound to another session since holds nothing for
  the old session's workers). A worker's row carries `pr_ci_settled` (the read's
  `ci_settled`, which `pull_request_by_number` reports), and an open worker PR whose
  checks no read settled sends no status that pass, so the stored value stays. The work board message is recorded as
  `code_channel.summary_message` when it is posted (once per message), unless a current
  wrap-up is the summary.
- **Refusal notices (`notices.py`).** `not_agent_channel` / `not_authorized`, which
  switch a channel's publishing or commands off, raise one dashboard notification per
  channel and adoption; `feature_disabled` keeps its install-wide capability notification. The
  agent's tools answer each of the three with a plain sentence.
- **Status.** `code_channel_set_status("suspended")` holds through the turn end
  (`status.hold_after_turn`); the next turn start clears it. A tool approval raised on
  the bound session (`slot_turns.register_approval` -> `status.note_approval`) shows
  `suspended` until the last pending one is answered, then `processing` again while
  the turn still runs (Slack's lifecycle: a session waiting on a person is suspended).
- **Commands.** At each turn start (off the turn's path) `commands.sync_commands`
  registers `/summarize` and `/wrap-up`, plus `/create-pr` only while
  `pr_capability` holds (a worktree, a GitHub remote this install may reach, `gh`
  signed in for that host, checked through the source-provider runner and cached),
  sending `agents.conversations.setCommands` only when the set changed. A
  disabling answer (`no_actions_url`, `missing_scope`, `not_agent_channel`...)
  stops registration for the channel. An invocation arrives over Socket Mode
  (`slash_commands`); a repeat of the same `trigger_id` is dropped; the sender is
  authorized like a message in the channel (allowed user, origin still admits the
  bot) after the `channels` inbound ceiling; then the edition message gate is asked
  (`message_gate.turn_admitted`, also for the Create PR button; a refusal arms and
  replies nothing); each command becomes a prompt delivered through
  `routing.deliver_directed`, and a `/wrap-up` that never
  reached the session is disarmed. SEL: `slack.code_channel.command`.
- **Wrap-up and archive.** `code_channel_wrap_up` (asked for by `/wrap-up`, or by
  the turn-end fallback when that turn ends without the call) posts the summary,
  the facts the gateway knows (branch, PR, CI, changes, uncommitted work; in a
  conductor-led channel one outcome line per helper agent, `board.outcome_lines`:
  `• Fix login: PR #12 merged`, `rejected, PR #9 closed`, `lost, no PR`, read from
  the board this process published for this conductor or a fresh scope-checked
  read filled as a refresh fills it, at most 1,800 characters then `+N more`, and
  left out when the board's scope refuses the channel at the post or at any re-send
  of the message) and an
  **Archive channel** button, records it as `code_channel.summary_message`, sets
  `Binding.wrapped_up_at`; an older wrap-up's button goes stale. A click is
  authorized like a message (allowed user, origin admits the bot) and must come
  from the CURRENT wrap-up; under a per-channel lock the button is retired first,
  then `agents.conversations.archive(summary_message_ts=…)` (an
  `already_archived` answer counts as done), then
  `cleanup.release_channel_workspace`, under the workspace's channel lock with
  no bind in flight: the workspace record is first checked against the gateway's
  own facts (`git_ops.is_channel_worktree`, the sealed binding's repository, no
  sensitive path), the tree is kept when it holds uncommitted, untracked or
  ignored files or is off its channel branch, the removal is a non-forced
  `git worktree remove`, and the branch is deleted only when its tip is already
  on the repository's default branch (resolved from the repository, never the
  record), so commits always stay reachable. A kept tree is reported to the
  dashboard. An archived channel's turns fire no hooks. A second click finds the channel archived
  and archives nothing. SEL: `slack.code_channel.wrap_up`,
  `slack.code_channel.archive`.
- **Approval cards.** A code channel's own session posts its tool-approval card
  top-level in the channel, where its replies go: `_run_chat` takes the card's
  thread from `binding.mirror_post_thread`, the mirror's own rule, so every other
  linked thread keeps threading. Such a card adds a secondary **Trust this
  channel** button (Approve stays the one primary). A click is routed by
  `interactions.dispatch` after its owner check and the `channels` inbound
  ceiling to `approval_picker.handle_trust_call`, which accepts only a card the
  channel's own session posted, applies the code-channel command gates (bound
  workspace, owner, channel and origin admit the bot, not archived), then puts
  the session on Trust through `apply_approval_mode` -- the dashboard picker's
  mutation, its sweep approving the waiting call and its `mode_change:trust` row
  naming `slack-code-channels:<user>` -- and posts one warning line in the
  channel. No approval store of its own. SEL: `slack.code_channel.approval_mode`.
- **Approval mode from the channel.** `agent_picker.kickoff_blocks` draws an
  **Approval mode** `static_select` (Normal / Reads / Trust, the dashboard's names) below the agent picker,
  preselected with `approval_picker.current_mode` of the session (the configured
  starting mode at bind; the kickoff is re-drawn when the session did not take it),
  with a context line (`approval_picker.MODES_NOTE`) saying what each mode does. The
  select carries no `confirm` (Block Kit confirms a select as a whole and could not
  name the pick): a pick of Reads or Trust that changes the mode only posts the owner
  an ephemeral (`approval_picker.confirm_blocks`) whose button names the mode; its
  value pins the mode, the channel's session and the time asked
  (`CONFIRM_TTL_SECS`), and `approval_picker.handle_confirm` refuses a stale one.
  Normal applies straight from the select.
  A pick (`approval_picker.handle_select`, then `handle_confirm`, both routed through
  `worker_approvals.dispatch_card_click`) and `/kirocrew approval [normal|reads|trust]` (a
  `commands.handle_slash` sub-command beside `agent`; bare shows the mode; outside a
  code channel it is not a sub-command and falls to the help text) both pass `agent_picker.authorize` and run
  `approval_picker.set_channel_mode`, i.e. `apply_approval_mode`; the kickoff is
  re-drawn with who set it and Trust posts the warning line. While the YOLO override is
  on, a pick is never answered as unchanged (Normal must reach `apply_approval_mode` to end
  it), the reply says when it ended, and the kickoff carries a YOLO line.
- **Worker approvals.** A prompt raised in a session the channel's CURRENT session
  created (`_created_by`, resolved back through `surface.binding_for_slot`; not
  Slack-linked itself; feature on; channel not archived) is relayed by
  `worker_approvals.relay` from `_run_chat`, top-level in the channel, headed with
  the worker's redacted, mrkdwn-escaped title; the tool and arguments take the same
  outbound redaction as every card. Approve / Reject / Trust this channel are its own
  action ids, routed by `interactions.dispatch` after its owner check and the
  `channels` inbound ceiling and the per-channel policy (`allowed_channel_ids`, via
  `worker_approvals.dispatch_card_click`) to `worker_approvals.handle_click`, which
  re-checks the lineage live, applies the code-channel gates and resolves the
  worker's own future with `state.resolve_slot_approval` pinned to the future the
  card was posted for (never a state-wide id lookup). A raise reaches workers only
  through the channel session's own grant: `apply_approval_mode`'s creator-mode
  cascade (`approval_inheritance`) decides which inheriting workers follow and sweeps
  their prompts; `set_channel_mode` raises no worker itself. A channel mode change
  (from either card, the kickoff select or the command) then only LOWERS: each of
  `worker_approvals.live_workers` (the same `_created_by` lineage, direct children
  only, not Slack-linked) still above the new mode, audited per worker
  (`result=worker_set`), and every deeper session in the `_created_by` tree
  (`worker_approvals.descendants`, linked ones included, audited `depth=deeper`),
  which inherited the grant at creation; the reply names any worker it could not
  change (the kickoff select says so ephemerally). Known limit: the walk follows live
  `_created_by` links, so a session whose creator already closed is orphaned from the
  tree and keeps its mode. Every Slack control applies the per-channel policy
  (`allowed_channel_ids`): at dispatch, in `agent_picker.authorize` (refused
  silently, so nothing is written into a refused channel) and again at each commit in
  `agent_picker._sync_gates`. Any change but to Normal needs the channel open
  (`_channel_open`: feature on, not fenced, no stored archive stamp) and re-runs
  `agent_picker`'s owner gates (`_still_admitted` after the lock, `_sync_gates` at
  each grant's commit), Trust to Reads included, since a slot put on Reads cascades
  Reads onto inheriting sessions on Normal; only Normal never waits on them. Every
  slot's transcript window is loaded off the loop (`agent_picker._load_window`)
  before its grant, as the agent switch does, and a raise whose descendant window
  cannot be loaded changes nothing. Each grant is fenced right before the mutation: the
  channel not archived here, the feature on, the same channel session, the same
  worker object; a worker card is relayed only where the channel's own prompt would
  post (mirror not paused, channel and origin admit the bot, no Slack Stop); a raise to Trust answers their pending prompts and the
  channel's own through that call's slot-scoped sweep, and the cards are re-written in
  place ("Ran under Trust"; the channel's own are kept from `_run_chat`'s delete via
  `approval_picker.keep_card`). Only a card whose exact future (captured before any
  await) was still waiting at the grant's last fence, and is approved after it, says
  it ran under Trust, and only those are kept from the runner's delete (added after
  the sweep, never before the await); a channel card answered another way meanwhile
  is deleted as usual. A claimed worker card answered elsewhere says only what
  happened (`worker_approvals.CLAIMED_ENDED`), and one its own click answered keeps
  that click's line. Every
  rewrite sends replacement blocks (`approval_picker.settled_blocks`), since
  `chat.update` keeps a message's buttons when no blocks are sent. `ask_question` cards wait in `_question_futures`,
  which no sweep reads, so they are never answered. A Trust click on either card changes no mode unless the
  card's prompt is still waiting right before the mutation. `_run_chat` starts the
  relay as a task (no await between the future's registration and its `try`) and its
  `finally` calls `worker_approvals.finish`, which updates the card in place
  (approved / declined in the dashboard, timed out, or ended by the host) unless a
  click already did. Code-channel cards escape mrkdwn entities in the footer and the
  tool arguments, and show a JSON input's `command` once (its own code block, the
  other arguments as JSON only when there are any, and no command in the lock line).
  SEL: `slack.code_channel.worker_approval`.

  **Conductor threads** (the thread-conductor RFC, part D). The same runtime serves a Conductor
  thread (a binding in the store's `thread_bindings`) with no code-channel scope: every site
  that holds a binding asks `thread_runtime.room_runtime_on` (the code-channel gate for a
  channel binding, `slack.thread_conductor` for a thread binding) instead of `code_channels_on`;
  a site that runs before its binding is known asks `thread_runtime.any_runtime_on`, then
  `room_runtime_on` once it has one. A thread's room reading (private, not shared out) expires
  after five minutes and the gates cannot await, so a card's relay and an owner's click first
  read the room again, bounded (`thread_runtime.prime_room`); an unreadable room refuses.
  A worker's card is posted INTO the thread (`thread_ts` is the anchor) with "Trust this
  thread", only while the thread is open (`thread_runtime.thread_open`: switch on, stored row
  still this session's and not ended, room still private or opted in and not shared out); a
  card answers only for the room it was posted for (`WorkerCard.room`). Approve, Reject and
  Trust are owner-only by identity (`approval_picker.authorize`), so a shared user or another
  member changes nothing, and the Trust mutation is the same `set_channel_mode` on the
  conductor's slot (its lock and intent are keyed by room id), so a worker never runs above
  the thread. The conductor's own card in its thread (`thread_runtime.conductor_thread_of`
  names the binding) carries the same "Trust this thread" (`TRUST_THREAD_CONFIRM`);
  `approval_picker.handle_trust_call` finds the binding from the card's `thread_ts` and runs
  the same gates and mutation as a code channel's card. `!stop` in the thread is decided in `routing._inbound_gate` before the
  code-channel gate (`thread_stop_gate`), whatever the channel's activation. The owner and the
  thread's opener (`shared_refusal.opener_admitted`, asked at the press, so a removed opener is
  refused) are admitted; their pure `!stop` in a live thread passes `_route_message`'s
  activation-off and mention drops (`thread_stop_gate.is_owner_stop`), since Stop only removes
  work. Either one's Stop is the same Stop: it stops the conductor's turn whoever started it, its
  recorded workers and their sub-agents (`stop_helpers.stop_channel`, replying in the thread),
  and fences the stopped turn's dispatch (`stop_helpers.fence_thread_dispatch`: the turn is
  narrowed and the slot is marked stopped in the exemption, which refuses its further `create`
  and `send` until the owner, or the person on record as having stopped it, writes in the thread
  again; the recorded Slack authors are kept). An owner's Stop always puts the owner on record;
  an opener's Stop puts the opener on record only when no owner's Stop of that slot is, so the
  opener's next message never lifts a fence the owner set
  (`code_channel_exemption.fence_stopped_turn`). Before any await it also marks the Stop fence
  under the thread's room id (`surface.mark_stopped(room_key(binding))`), so a board refresh
  the thread admitted before the press edits or posts nothing more, while the channel's other
  threads keep writing; anyone else gets nothing, and with the
  switch off it still stops a conductor that is running. `resume.resume_after_restart` walks
  live thread bindings too, keyed by room id (`channel:anchor`): one automatic resume per
  interrupted turn, then a held notice with an owner-only Resume, both posted in the thread;
  an ended thread is not resumed. The Workers-tab Stop (`worker_stop`) stays code-channel only
  (a thread has no Workers tab). Not done for a thread: the channel-wide Stop fence and the
  status settle (both keyed by channel, which holds other threads), and the
  "other sessions still running" count.

## Dependencies

Versions are owned by `setup.cfg` `install_requires`.

| Package | Purpose |
|---|---|
| `slack_sdk` | Socket Mode + Web API |
| `aiohttp` | Dashboard HTTP server |
| `websockets` | Socket Mode transport |
| `croniter` | Cron expression matching |
| `snowballstemmer` | Snowball stemming for semantic KV keyword scoring |
| `pysqlite3-binary` | FTS5/UPSERT compat (Linux x86_64 before Python 3.14) |
