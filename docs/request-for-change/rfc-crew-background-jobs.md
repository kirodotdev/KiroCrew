---
title: Crew background jobs — run a long step off the chat and wake the same chat when it ends
summary: "A long command runs as a background job, and the same chat wakes when it ends. On main for KAS sessions through KAS's own jobs; the job runner of Kiro Crew's own, for every backend, is not built."
status: partial
author: iamwhatever
created: 2026-11-22
last-audited: 2026-12-16
audited-at: 15d0c41e25
doc-pr: null
implementation-prs: []
tracking-issues: [40712]
supersedes: []
superseded-by: []
---

# RFC: Crew background jobs — run a long step off the chat and wake the same chat when it ends

- Status: draft. Nothing built. Reviewed in a worker grill on 2026-11-22 (Gateway, Launcher and Skeptic participants); its edits are applied below. Revised on 2026-11-25 after review on [#40717](https://github.com/kirodotdev/KiroCrew/pull/40717): the owner's decision on the approval path and a maintainer's answers to the open questions are applied. Revised again on 2026-11-26 with the owner's decision to borrow from KAS's jobs layer (§8), and on 2026-11-27 with the owner's ruling that jobs are for plain chats, not conductor mode (decision 16). All of these choices are listed under [Decisions](#decisions).
- Author: iamwhatever
- Related: [`rfc-agent-started-turns`](rfc-agent-started-turns.md) (the claude-only path this generalises), [`rfc-app-sdk-durable-jobs-and-view-state`](rfc-app-sdk-durable-jobs-and-view-state.md) (the app-scoped job record this borrows from), [`rfc-crew-log-wake`](rfc-crew-log-wake.md).

Code facts were first measured at `c11cc04317` (kirodotdev/KiroCrew main, 2026-11-22) and read again at `6c870d9a41` (main, 2026-11-25), `2bc1117160` (main, 2026-11-26) and `20827a7313` (main, 2026-11-27). They cite symbols, not line numbers. Paths are under `src/kiro_crew/` unless they say otherwise. KAS facts are read in the KAS source, kiro-team/kiro-agent `main` at `92c8574f19` (mainly `packages/acp-type-covenant/JOBS.md` and `packages/kiro-agent/src/jobs/`), and checked at tag `agent-v-0.66.117`, the engine Crew pinned when they were read (`KAS_PIN_VERSION` in `acp/kas_pin.py`, which now pins a later release).

## Revision 4 (2026-12-26): a 2-hour limit and no job count

A KAS job runs for at most 2 hours, a server included, and the number of running jobs is not limited; memory is the backstop (`docs/decisions/2026-12-26-a-background-job-runs-for-at-most-2-hours-and-memory-not-a-count-is-the-backstop.md`). This supersedes the second half of ruling 5 below ("No maximum run time") and the limit of 20 running jobs per gateway. The limits under Revision 2 are written as they are now.

## Revision 3 (2026-12-21): out of Feature Previews

The `kas_background_jobs` Feature Preview is gone (`docs/decisions/2026-12-21-kas-background-jobs-graduate-from-feature-previews.md`). Every session Revision 2 gives jobs with the preview on gets them with no switch, and a stored switch is ignored. Where Revision 2 says "with the preview on", read "always"; where it says "with the preview off", that state no longer exists. The Auto background switch is now at Settings > Chat > Advanced.

## Revision 2 (2026-12-16): KAS-native jobs behind a Feature Preview

The owner ruled on 2026-12-16 that Kiro Crew turns on KAS's own background jobs for KAS chats instead of running jobs itself first. These rulings supersede decision 11 (run time) and decision 15 (Crew runs jobs on every backend). Decision 12 (approval lifetime fails closed) stays. Decision 16 (plain chats only, not conductor mode) is superseded for workers and conductors by `docs/decisions/2026-12-17-kas-background-jobs-reach-worker-and-conductor-chats.md`. Sections 1 to 8 below describe the Crew-run runner, which is not built; this section describes what is.

**What a person sees.** With the `kas_background_jobs` Feature Preview on (Settings > Developer > Feature Previews, default off), a person's own plain dashboard chat on KAS starts with `universalBackgroundTool: {enabled: true, autoMoveToBackground: <on>}` in `_meta.kiro.settings` (`initialize`, `session/new`, `session/load`). `initialize` always states `autoMoveToBackground: true` (`jobs_settings(jobs_preview)` in `acp/runtime_spawn_launch.py`); `session/new` and `session/load` state the chat's own value, which follows `agent.kas_auto_background` (on by default, Settings > Developer > Feature Previews > **Move long commands to the background automatically**; `acp/kas_background_jobs.auto_background_on`); a cron run or a `spawn_run` sub-agent that reads its own jobs keeps it on. With that value on, a long tool call moves to a KAS job when the turn stops waiting for it; with it off, the call stays in its turn until the person moves it, and KAS still moves a call the model starts in the background. When the job ends, KAS starts a turn of its own, and the chat shows it as its own reply (the agent-started turn path, [`rfc-agent-started-turns`](rfc-agent-started-turns.md) Phase 3). With the preview off, every session states `enabled: false` and the chat runs as before.

**Owner rulings.**

1. KAS-native jobs. The setting is stated on or off on every KAS start, never left out.
2. One Feature Preview, default off. Off is today's behaviour.
3. KAS joins the agent-started turns. A wake turn opens on KAS's `turn_start` and ends on its `turn_end`; a job frame between turns opens nothing.
4. A permission request in a wake turn shows the normal card and waits; it is never auto-rejected, and the approval notification is sent.
5. A chat with a running job is busy: not idle-expired, recycled or closed by Crew. No maximum run time (supersedes decision 11; superseded by Revision 4: 2 hours).
6. Sub-agent routing does not change in v1.
7. One backend-neutral record of background tasks, fed by per-backend adapters (below).

**Which sessions get jobs.** A person's own plain dashboard chat, a dispatched worker (`kirocrew-worker`), the worker of a Bot in Trust while its own chat is in Trust too (`kirocrew-mate-worker`, `docs/decisions/2026-12-29-a-bots-worker-gets-background-jobs.md`) and a conductor (`agent_sdk/background_tasks.chat_kind`, `JOB_CHAT_KINDS`), and, since the owner's 2026-12-17 ruling, a Bot's own `member-<slug>` thread on its conductor agent (`is_bot_thread`), plus a model cron run and a `spawn_run` sub-agent, which read the turns their jobs start before they end, so their result carries each job's outcome, by their own deadline (`acp/kas_background_jobs.run_reads_jobs`, `agent_sdk/background_settle.py`; a sub-agent with no deadline or no turn limit, the default, waits for its jobs with none, `subagent_manager/turn_support.jobs_wait` reads its 0 as no limit, and a run over its credit budget waits for none: its jobs are stopped and its result says so); and a native Slack thread's own `slack:<thread ts>` session on no worker, conductor or Bot agent, whose typed turn the Slack handler recorded unbound to a Bot or a Crew agent record (`background_tasks.slack_thread_unbound`), whose wake turn the Slack handler reads and posts to the thread (while the channel is in Review mode or off, or the channel policy refuses it, the wake waits and the next typed turn there reads it as its own, so its reply is a draft too: `wake_turns.hold_now`), taking the thread's Trust and YOLO while its jobs are the owner's own and denying every call it would show a card for (`wake_turns.follows_thread_settings`; `chat_kind`'s `CHAT_SLACK_THREAD`, in `JOB_CHAT_KINDS`, so the worker and conductor exclusions and the another-crew binding check apply to it on the same path; `slack/wake_turns.py`); never another Bot's chat (an app's turn for a Bot, a Bot on another agent), a Bot's worker while its Bot or its own chat is in another mode or the Shared Crew preview is on (a wake there would take no Trust or YOLO), a chat that runs one API turn (its caller reads that turn only, so its command runs in the turn) or any other messaging channel's chat, each a named kind that stays off. A worker or conductor with a running job counts as live (the `background_job` session activity, so `is_stale`, `item_liveness`, the board badge and the stall wake agree), `work_report` refuses `done` while the session's job runs, and a gateway-wide cap bounds job turns across chats. The engine must list `_kiro/job/cancel`, `_kiro/job/output` and `_kiro/job/moveToBackground` in its `initialize` answer (the floor, `kas_version_floors.KAS_JOBS_MIN_KIRO_CLI`); below it the session states the setting off and the chat's job list says why.

**The record.** `agent_sdk/background_tasks.py` keeps one `BackgroundTask` per task, by ACP session: `id`, `backend`, `kind` (`shell`, `subagent`, `tool`), `description` (one redacted line), `status`, `stop_reason`, `started_at`, `ended_at`, `duration_ms`, `exit_code`, `tool_call_id`, `notice`, `updated_at`, plus `can_cancel` and `can_read_output` on the wire. Frames are read in the runtime's reader loop before any session reader (`kas_background_jobs.observe_frame`), so the pre-turn drain that discards a between-turns frame costs the record nothing. A card's text is never parsed.

| Backend | Records from | End known | Cancel | Move to background | Read output |
|---|---|---|---|---|---|
| KAS | `_kiro/job/update`, the card's `_meta.kiro.job` | yes (`_meta.kiro.job.end`) | `_kiro/job/cancel` | `_kiro/job/moveToBackground` | `_kiro/job/output`, proxied |
| Claude Code | raw SDK `task_started` of a backgrounded shell (`acp/raw_sdk_tasks.py`) | when `task_notification` reports it; until then `launched` | no | no | no |
| Codex | the adapter seam only: no structured signal, so no rows | - | no | no | no |

**Routes and live updates.** `GET /api/chat/slots/{slot}/background-tasks` (the list, `enabled`, `unavailable_reason`, `actions`, `wake_paused_until`), `POST .../background-tasks/{task_id}/cancel`, `POST .../background-tasks/cancel-all` (one `_kiro/job/cancel` with `all: true`; both cancel routes answer `timed_out: true` when the engine does not answer in time; with `{"wake": true}` it also stops the turn the agent started, only while that turn is the one running and never as an escalated second Stop, and answers `wake_stopped`), `POST .../background-tasks/move` (`{tool_call_id}`), `GET .../background-tasks/{task_id}/output?lines=N` (`dashboard/handlers/background_tasks.py`). A running cron run's and `spawn_run` sub-agent's jobs are listed and stopped one at a time through `GET /api/crons/{job_id}/background-jobs`, `POST /api/crons/{job_id}/background-jobs/{task_id}/stop`, `GET /api/spawn/{agent_id}/background-jobs` and `POST /api/spawn/{agent_id}/background-jobs/{task_id}/stop` (`dashboard/handlers/run_background_jobs.py`), offered to whoever may stop the run itself; in a native Slack thread, `!jobs`, `!jobs stop <id>` and `!jobs stop all` do the same for the jobs of the thread's own session, for the people `!stop` admits; a thread linked to a dashboard chat is pointed to that chat's Background tasks panel and nothing is stopped (`slack/thread_jobs.py`). Each checks the caller may reach the slot. Output lines pass the tool-output redactor and the route fails closed; the poll is capped at 2 per second per slot. Changes reach open dashboards on the WebSocket as `background_task_update`, `background_tasks_reset` and `background_wake_state`, all slot-scoped; a dashboard that does not know them ignores them.

**Limits.**

- The RSS watchdog stays on. Over the ceiling, a chat with a running KAS job keeps its session and one job is stopped instead (`stop_reason: memory_watchdog`, a notice row): of the jobs whose resident size alone covers what the engine is over by, the one that holds the most memory (by PSS on Linux), else the one with the largest resident size (rfc-host-memory-guard §4.6). KAS reports no per-job memory, so Crew measures each job's process group (`background_job_relief.job_groups`: RSS and PSS on Linux, working set or commit charge on Windows, `phys_footprint` on macOS); the longest-running job goes first only when no job could be measured.
- A job runs for at most 2 hours, a host sleep not counted, then Kiro Crew stops it (`stop_reason: time_limit`, a notice row; `dashboard/background_job_limits.py`). The number of running jobs is not limited.
- On a Mac whose kernel reports CRITICAL memory pressure while swap cannot grow, a thread of Kiro Crew's own kills the heaviest jobs' process groups until about 8 GiB of swap room is back (`stop_reason: memory_watchdog`, a notice row; `dashboard/background_job_swap_watch.py`, rfc-host-memory-guard §4.6). A job has one stop: this thread and every `crew_stop` claim it first, so no job is stopped or reported twice.
- A person's or a peer agent's message sent into a running turn moves the shell command that holds it back to a KAS job after 1.5 s, unless Auto background is off or Kiro Crew would stop the job at once (the time-limited grant that approved its call is over) (`acp/kas_steer_move.py`).
- A job whose call a time-limited YOLO approved stops when that YOLO ends, turned off or at its time limit (decision 12; `stop_reason: trust_expired`). A chat that is on Trust by then keeps the job: that Trust has no end time (§5) and approves the same call with no card, so moving a chat from YOLO to Trust stops nothing, and a later move to Normal leaves the job running as it leaves any job Trust approved. A job whose command Trust would have shown a card for (a command a deny rule refuses, a dangerous cloud command, a held Bot limit, with no earlier yes in the session) stops all the same: only YOLO approved it (`dashboard/background_grant_end.py`).
- Each of these stops Kiro Crew makes (memory, on a Mac too, the 2-hour limit and the end of a time-limited YOLO) is told to both readers: a notice that stays on screen in the job's chat, or in the chat a sub-agent's run started from, and a note on the job's own session that Kiro Crew stopped it and why, since KAS's end notice says `user` for every client cancel and names only the signal for a job the Mac's thread killed (`dashboard/background_stop_notices.py`).
- Closing a chat stops its running jobs (decisions 5 and 9). Each is recorded `cancelled` with `stop_reason: session_close` before the session is torn down (`dashboard/closed_chat_jobs.py`), and the dashboard's "Session closed." notice says how many running background tasks the close stopped, a conductor's workers' included. No dialog is added: a close that asks for another reason names them in its question.
- When a KAS engine process exits, its running jobs are recorded `outcome_unknown` at once and each chat gets one notice row, a native Slack thread as a reply there. KAS itself records the end, and tells the model, only at the session's next load, so after a crash, a planned restart, an update, or a reload or changed setting that restarted the chat's session, Kiro Crew starts one hidden turn in each idle chat that lost a job (`dashboard/interrupted_job_turns.py`; at most 3 in an hour per chat).
- A turn KAS starts for a job's end that fails (a rate limit, a lost connection) is not started again by KAS, so Kiro Crew starts one hidden turn that goes on from it, retried as any other turn, and a notice row says so when it fails too (`dashboard/failed_job_turns.py`; a sub-agent's run goes on in its own session).
- It starts the same turn when KAS's turn for a job's end is cancelled without a person's Stop, and when the chat had not read that turn as its session ended.
- A model picked for a chat, or for every chat at once, ends no session whose job runs or whose job's result is still to be read (`dashboard/background_tasks.jobs_keep_session`): it moves that session in place.
- The idle hold is a union of named sources (`SessionManager.set_idle_hold(fn, name=...)`), so the jobs hold and the KAS workflows hold both apply.
- Each wake costs a model turn. Past 60 wake turns in an hour on one chat (240 across the gateway), the next wakes are stopped at their first event and the chat says so once (`wake_paused_until`), and so is the model, since KAS records the cut turn as one the person interrupted (`background_stop_notices.tell_model_turns_paused`). The caps are a runaway guard: an agent that keeps its long work in background jobs opens one turn for each job's end, and a wake past the cap leaves that end unread. A cron run reads at most 60 (`background_settle.MAX_RUN_WAKES`). A `spawn_run` sub-agent reads them until its own time, turn or credit limit ends the run.
- A wake turn takes the chat's Trust and YOLO as any other turn of the chat does (the owner's 2026-12-21 ruling, `docs/decisions/2026-12-21-a-job-wake-takes-the-chats-trust-and-yolo.md`, which supersedes the 2026-12-20 one): an owner's chat, a conductor's worker, a Bot's chat and a Bot's worker alike. KAS's own notification row tells the model the result is data, not instructions. A chat's own YOLO reaches it as it reaches the chat's other background turns. A wake takes neither in a chat where a Dashboard card's, an app's or an untrusted channel sender's turn ran, until no job of the session is left when an ordinary turn opens (the slot's in-memory `_wake_card_wrote`, `end_outside_mark`; no job outlives the engine, so it needs no restore), or that someone other than the owner and its gateway-verified creator wrote in while the Shared Crew preview is on (`dashboard/background_tasks.wake_takes_no_grant`, `wake_withholds_grants`, the slot's in-memory `_wake_foreign_wrote`, `creator_vouches`). What each mode asks on it is the one table every session follows (`docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`), deny-rule overrides included; keystone and ceiling refusals stay. A creator's send counts as the creator's when it waited in the queue too: a send to a busy worker, a steer its turn never took and a retry of its turn carry the sender in memory (`slot_queue_repository.LIVE_SENDER_KEY`), and an edited or restored entry carries none. A restart the user did not choose keeps a chat's clean mark for a chat whose mode it keeps, as `wake_clean` in the signed kept-grant record (`dashboard/chat_trust_restart`), and a planned one keeps every open chat's, whoever its mode comes from (`dashboard/kept_wake_marks`); the session file never clears it. The owner's own Trust or YOLO pick on the chat, a "Trust this worker" press on the Crew card of the worker's clean verified creator, and an owner's kept chat restored from a record with no `wake_clean` key clear `_wake_foreign_wrote` (the 2026-12-22 ruling, `docs/decisions/2026-12-22-the-owners-own-trust-clears-a-chats-job-wake-mark.md`); a write from a third chat after the pick began marks it again.
- A wake turn in a Bot's chat asks nobody (the owner's 2026-12-17 ruling, which narrows ruling 4 for Bots). Other people write there, and only a typed message names who may answer a turn's cards; a wake turn was typed by nobody, so its cards could only be answered by the owner, for work someone else asked for. So does a typed turn whose stream reads a wake KAS queued before its prompt. Its Trust and YOLO answer its calls as above; each card no grant answered, and each elicitation, is declined unasked (cause `bot_wake_no_asker`), with a notice in the chat and in the Bot's linked Slack thread that a new message runs the step. A call the Bot runs without a card runs as before; a job itself starts only from a call that already passed the Bot's normal approval (`dashboard/background_tasks.wake_asks_nobody`).

## Summary

An agent often has a long step whose outcome it cannot change while it runs: a build, a test suite, a data export, a render, a long download. Today the agent either blocks its turn on that step (the chat is busy for the whole run) or backgrounds it with no way to learn it ended.

This RFC adds **Crew background jobs**. The agent hands Crew one command. Crew checks it with the shell tool's policy plus cron's command vet. When no policy tier decided, Crew asks the person the way the shell tool does: the chat's approval mode applies, and the job card offers **Allow always** for that exact command, a rule only the person's click can write. Crew runs the job in a sandbox at least as strict as the cron floor. The agent's turn ends and the chat is free. When the command exits, Crew posts the result into the **same chat** and starts a turn there through the queue every gateway-started turn already uses. It works on every backend, because the wake is an ordinary prompt turn, not a backend feature.

## Motivation

### What exists today

| Mechanism | What it does | Where it falls short for this ask |
|---|---|---|
| Agent-started turns (claude) | When a `run_in_background` Bash exits, Claude Code starts a turn itself; Crew's idle reader sees it and runs it as its own assistant message (`dashboard/chat_turn/agent_started.py`, `_on_agent_turn`). Config `agent.agent_started_turns`, default `true` (`config/sections_agent.py`). | Claude only: `ACP_BACKENDS_AGENT_STARTED_TURNS = frozenset({ACP_BACKEND_CLAUDE})` (`agent_sdk/backends_turns.py`); any other backend registers nothing (`watch_agent_turns` in `providers/acp_turns.py`). The job lives in the adapter's process tree, so it dies with that process. Phase 3 for other backends is blocked until an adapter marks the end of a turn it starts (`rfc-agent-started-turns.md`, decision 4). |
| `background/completed` crew-log entry | Records a model call the gateway made on the session's behalf (`on_background_completed` in `crew_log/emit_turn.py`). | Not a job record. Its `kind` enum is `title`, `summary`, `memory_consolidation`, `dynamic_card` (`crew_log/entry_types_delegated.py`). Nothing in it says a command ran or ended. |
| `background_wake_pending` / `background_wake_absent` | Answer "will something start another turn in this session?" from pending synthesis, sub-agents, workflow runs and an active monitor loop; `absent` adds queue entries, resource subscriptions and cron jobs (`dashboard/chat_utils_completion.py`). Used to decide the completion sound and the deferred-follow-up notice (`_turn_ending_chain` in `dashboard/chat_turn/turn_ending.py`). | They only read wake owners; they start nothing. A backend-native background command is in neither, so a turn that says "I'll report when the build ends" after a KAS `&` launch gets the "nothing will wake this chat" notice, which is correct today and is the gap. |
| Workflow result delivery | When a workflow run ends, its redacted summary is appended to the originating chat (`inject_workflow_result` in `dashboard/workflow_inject.py`) and a turn is started or queued with `slot.enqueue_or_run_prompt(..., gateway_prompt_kind=WORKFLOW_FOLLOWUP_KIND)` (`_wf_on_done` in `dashboard/server_runtime/workflow_startup.py`). | The right wake shape, backend-neutral. But a workflow run is agent work, not "run this command". |
| `monitor_start` loops | Re-inject a message into the same session every interval; survive gateway restarts; one automation per session (the `monitor_start` schema in `mcp_tools/control_parts/schemas.py`). The gate screens only a named GitHub PR. | Polling a file for "done" costs one model turn per tick, and the loop occupies the chat's only automation slot. |
| Work-ledger wake | A worker's report wakes its conductor through the `work-ledger` probe on the monitor loop (`ledger_wake.py` docstring), the `irq` cheap-probe/expensive-wake pattern (`irq.py` docstring). | Conductor-only, and deliberately cannot carry an instruction: nothing on that server reaches `enqueue_or_run_prompt` (`mcp_work.py` docstring). The probe-then-wake split is reusable. |
| `register_hook` | Registers a webhook that injects a message into a **dedicated** `hook:<id>` session (`register_hook` in `mcp_tools/control.py`). | Wakes a different session, not the same chat. The caller must hold a webhook bearer token and HMAC secret, so a script that calls back must carry a secret. |
| `task_run` | Starts the autonomous task runner from a spec (`task_run` in `mcp_tools/control.py`). | An LLM agent run, not a command; its result opens a task-review slot (`_open_result_slot` in `dashboard/handlers/taskrunner.py`), not the same chat. |
| One-shot cron with `command` | Runs a model-supplied shell command in a sandbox (`mode="cc"`), with a timeout, a cgroup ceiling and a 64 KB output cap (`run_command_sandboxed` and `_MAX_COMMAND_OUTPUT` in `cron_script.py`). | Closest runner. But it is schedule-shaped, it has its own lexical gate (`mcp_cron_vet.py`) instead of the shell tool's policy, and `run_command_sandboxed` itself says it "executes outside the kiro-cli ACP permission/hook flow". |

### KAS

- KAS has a jobs layer, on per session by the `universalBackgroundTool` setting; it is what kiro-cli turns on for its background runs. With it on, an `execute_bash` or `execute_pwsh` call still running after 60 s moves to a job (`BACKGROUND_TOOL_DELAYS_MS` in `packages/kiro-agent/src/jobs/background-tools.ts`). When the job ends on an idle session, KAS starts a turn itself with reason `job-end-wake` (`job-end-notifications.ts`). The engine Crew pinned when this was read, 0.66.117, already has this code; the current pin, 0.66.127, is a later release and was not read for this RFC.
- The setting is off unless a client sends it, the session saved it, or the feature registry turns it on; the registry default is off (`UNIVERSAL_BACKGROUND_TOOL` in `packages/kiro-agent/src/feature-config/features.ts`). Crew never sends it: no `universalBackgroundTool`, `_kiro/job` or `job-end-wake` appears under `src/` or `website/src/`.
- If it were on, Crew would drop the wake turn: Crew drains and drops frames that arrive between turns on KAS, kiro and codex (`_run_turn` in `acp/session_handle_turn.py`). Claude's own launch marker says the same for claude: nothing reports the end of that work to Crew (`parse_background_launch` in `acp/_dispatch_parts/adapter_signals.py`).

So on KAS as Crew runs it today there is no path from "command exited" to "this chat gets a turn", and no other backend has one. The wake has to come from Crew. §8 borrows the parts of KAS's design that are not KAS-specific.

## Who uses it

- A plain (non-conductor) dashboard chat that wants to keep working while a long deterministic step runs: a build, a test suite, a render, a dataset export. Today that step holds the turn for its whole run.
- A step longer than one turn may run: `agent.chat_turn_timeout_secs` defaults to 4 h (`config/sections_agent.py`).
- Non-coding work: convert a folder of documents, run a report script, transcode media.

Conductor mode gains little. A dispatched worker already runs in the background of its conductor, so a worker that blocks its own turn on a build costs the conductor nothing. v1 leaves jobs off there (§1, decision 16).

Not the target: waiting on GitHub CI (the `gh_pr` monitor probe, `probes/gh_pr.py`, already re-arms a quiet tick without a model turn), work that needs the model mid-run (use a sub-agent), recurring checks (use cron or `monitor_watch`), and external callbacks (use `register_hook`).

## Goals

1. Works on every backend, KAS included, with no backend change.
2. The wake reaches the same chat, as a normal turn, with the same context, tools, redaction and persistence as a workflow follow-up.
3. A job is never a way around the shell policy, the approval path or the sandbox.
4. Bounded: jobs per chat, runtime, output and disk.
5. Honest at the edges: restart, chat close and a busy chat each have one defined outcome.

## Non-goals

- Changing agent-started turns on claude. A claude agent may keep using native `run_in_background`.
- Re-attaching to a job's process after a gateway restart (see §6).
- Interactive jobs (stdin, TTY), streaming output into the chat while the job runs, or job chains.
- Channel sessions (Slack, Discord, Webex) in v1; see decision 7.
- Reading kiro-cli's own allow rules. Crew cannot read them (§2), so a job's standing allow is a Crew-side rule.

## Design

### 1. Tool surface

Four tools on `kirocrew-core`. None carries `autoApprove`, for the reason the `mcp_work.py` docstring states: an auto-approved MCP tool skips the PreToolUse gate.

| Tool | Input | Returns |
|---|---|---|
| `job_start` | `command` (string), `cwd` (optional, absolute), `timeout_secs` (optional), `label` (optional, short) | `job_id`, the limits applied, and one line telling the agent to end its turn |
| `job_status` | `job_id` (optional; omitted lists the jobs this caller may see) | state (`queued`, `running`, `completed`, `failed`, `timed_out`, `cancelled`, `outcome_unknown`), start time, run time, exit code |
| `job_cancel` | `job_id` | whether a stop was sent and the final state once known |
| `job_output` | `job_id`, `lines` (optional, default 100, at most 1000) | the newest `lines` lines of the job's log, oldest first, redacted, from at most the last 128 KB |

The `job_start` description tells the agent to use it for a step likely to run longer than about a minute. Crew cannot move a shell call that is already running (§8).

**Caller identity.** All four resolve the caller with `require_strict_session_key` (`mcp_core_parts/identity.py`), as `register_hook` does, and accept a session key only from the gateway caller context or the signed per-session token (`_session_key_from_token`). They refuse the plain `KIROCREW_SESSION_KEY` env tier of `_resolve_session_key_strict` outright. That tier is process-keyed and names one tenant of a shared runtime, and its `host_pid_is_shared` guard (`mcp_caller.py`) returns False when the mapping is missing or unreadable, so it can fail open onto another chat's jobs.

**Who may see a job.** A caller may see or touch only jobs its own chat started, with one widening for sub-agents. A sub-agent's job belongs to the sub-agent's key, which its token resolves to. The job record copies `parent_session_key` and `root_session_key` from the `SubagentInfo` record (`subagent_parts/run_record.py`) found by the gate-resolved key, never from an argument or env; an empty `root_session_key` reads as the parent's own key. The parent and the root may list it, read its status and output, and cancel it.

`job_start` is added to `WAKE_ARMING_TOOLS` (`dashboard/chat_utils_turn_text.py`), so the deferred-follow-up notice stays quiet after it.

**Where the tools are not mounted in v1.** The four `job_*` tools are put in `excludedTools` on: the conductor specs (`agent_materialization/conductor_agents.py`, which mount `@kirocrew-core` whole today); `kirocrew-worker`, the spec a conductor dispatches under a work item (`agent_materialization/worker_agent.py`); the Bot specs `kirocrew-mate-conductor` and `kirocrew-mate-worker` (`agent_materialization/service_agents.py`); and the agents an app's manifest declares. The precedent is `MATE_CONDUCTOR_EXCLUDED_TOOLS` (`mate_worker.py`), which already takes `task_run` and `workflow_run` off the Bot conductor because they start work of their own. The §3 identity check still refuses members and app-owned slots; excluding the tools means those agents are never offered a call that can only be refused.

Workers are excluded for a second reason, the stale flag. `is_stale` (`work_ledger_rules.py`) clears a quiet worker only while a turn is in flight (`worker_running`) or a bounded loop is armed (`worker_looping`, both in `ledger_wake.py`). A worker that starts a job and ends its turn is neither, so after the 900 s window (`DEFAULT_STALE_WINDOW_SECS` in `work_ledger_records.py`) its conductor is woken with a stall, and a conductor that closes and redispatches it cancels the job (§6). Before jobs are ever enabled for workers, a session that owns a running job must count as live in `is_stale` and `item_liveness` (`work_ledger_remote.py`).

### 2. Check before run

`job_start` judges the command at least as strictly as a shell tool call from that chat:

1. Run cron's command vet, `_vet_shell_command` (`mcp_cron_vet.py`), on the command. A vet refusal refuses the job. This is the control `cc` mode relies on for `~/.ssh` (see §3).
2. Build a `ToolCall` with `command=<command>`, `is_shell=True` and the chat's own spec grants, and run `HookManager.judge` (`hook_runtime/hook_manager.py`). One shared helper builds this, so the job path and the shell path cannot read different grants.
3. `deny` refuses the job with the same deny notice the shell tool would show. Deny parity holds, because command denial lives in Crew's PreToolUse gate (`build_agent_config` in `agent_parts/spec_build.py` injects no `deniedCommands`).
4. An `allow` that a tier stamped runs the job. An `allow` that no tier stamped means "fall through to the surface's own approval path" (`HookManager.judge` docstring). The job's approval path has three rungs, in this order:
   1. **A stored Allow always rule for this exact command** runs the job with no card (see below).
   2. **The chat's approval mode applies the same way it does for the shell tool.** One shared helper reads the chat's mode for both paths, so the job path and the shell path cannot read different modes. Today that logic sits in the shell tool's path after the gate (`_decide_permission_request` in `dashboard/chat_turn/tool_approval.py`). Only the mode itself counts here (YOLO, the chat's Trust, a scoped Trust grant); the helper skips the shell path's per-command, per-program, trusted-pattern and trust-reads grants, which do not start jobs (decision 14). In a mode where the shell tool would run this command in this chat without asking, the job starts without a card. In a mode where the shell tool would ask, the job card is raised. A mode the installed policy denies for the shell tool is denied for jobs too (`approval_mode_policy.py`).
   3. **The job card.** Its answers are Allow once, Deny and **Allow always** for that exact command. Denying it starts nothing.
5. The vet result, the verdict, what answered an unstamped `allow` (a stored rule, the approval mode or a card answer), the command (redacted) and the job id are written to the SEL audit.

Steps 1 to 3 run on every `job_start`, before step 4. So a stored rule and an approval mode can only answer an `allow` that no tier stamped. They never turn a vet refusal or a `deny` into a start, and they do not change the sandbox floor in §3.

The MCP call to `job_start` is itself judged first, as any MCP tool is. So a job passes every gate a shell call passes, plus the cron vet.

**Allow always.** This is the owner's decision on the approval path (decision 4).

- **What the click stores.** Allow always starts this job and stores one Crew-side rule for the exact command text. The match is string equality on the whole command, never a pattern, as the channel agents' command grants are (`_trusted_commands` in `channel.py`).
- **Who can write it.** Only the person's click. The approval route writes the rule from the command the pending card carries, never from text the client or the agent sent. The shell card's exact-command grant works the same way (`trust_command` in `dashboard/chat_api/slot_approve.py` checks the request against the pending card's `full_command`). The agent cannot write it. No job tool and no other tool takes a rule as input. The gate refuses the agent's file-edit tool on `config.json` (`_tier_write_protected` in `hook_runtime/gate_tiers.py`). For a shell, the OS sandbox is the control: `config.json` is read-only inside every sandbox wrap (the `operator_readonly_layer` docstring in `sandbox_plan.py` calls it a READONLY crew leaf), and a job always runs inside one (§3).
- **When it is offered.** Only when the shell card would offer its own exact-command grant for the same text (`trust_command_grantable` in `dashboard/chat_turn/permission_prompt.py`). A command the card had to redact, or one the exfiltration scan refuses, gets Allow once and Deny only.
- **The next time.** The gateway honors the rule at rung 1. The command text must be equal; one changed character asks again.
- **kiro-cli grants.** Crew still cannot read kiro-cli's own `allowedCommands` (`_doctor_unreadable_allowed_commands`, called from `_doctor` in `cli_doctor.py`), so they are not honored. A command the person allowed there asks once on the job card; Allow always then covers it.
- **Where the rule lives.** In its own list in Crew's config, beside the per-tool grants a person makes with "Always allow this tool" (`hooks.auto_approve_tool_identities`, `dashboard/always_allow_tool.py`), written through the same locked config writer. Settings lists the rules and removes one on request. It holds for every chat of the owner until removed (decision 14).
- **Shell-card grants do not count.** A grant the person made on a shell tool card for one command or one program (`trust_command`, `trust_base`) does not start a job. Only a rule written from a job card does (decision 14).

### 3. Run

Crew owns the process; the backend does not. The runner reuses the parts of `run_command_sandboxed` (`cron_script.py`): shell resolve, `wrap_argv`, `cgroup_scope_argv`, `popen_limited` with `start_new_session=True`, a scrubbed env (`_clean_cron_env` in `cron_script_child_env.py`) and a per-run scratch dir (`_allocate_cron_scratch`).

- **Sandbox.** The job's mode is the stricter of the chat's `agent.sandbox` mode and the cron floor `cc` (`run_command_sandboxed`). The agent's shell runs inside the backend process, which Crew wraps at spawn (`wrap_argv` passed in `acp/client_spawn_env.py`); on kiro-cli that shell may also sit inside kiro-cli's own sandbox. A gateway-spawned job does not inherit kiro-cli's layer, so it must not be looser than `cc`. `cc` leaves `~/.ssh` readable on purpose, and `run_command_sandboxed` names `_vet_shell_command` as the primary control for it, which is why §2 runs that vet.
- **No sandbox backend.** A job refuses to start when the sandbox backend is `none`, whatever `agent.sandbox_allow_unsandboxed_exec` says, and writes the refusal to SEL. `wrap_argv` (`sandbox_wrap.py`) alone is not enough: it raises only in its refusal branch, and runs unconfined once the owner sets that key. The refusal is not a dead end: its text tells the agent the way forward, which is to run the step in its own turn with the shell tool.
- **Env and policy files.** The env scrub drops `_CRON_ENV_DENY`, which includes the same `_AGENT_DENIED_ENV_KEYS` agent children lose (`cron_script_child_env.py`, `sandbox_argv.py`). A job cannot rewrite Crew's policy files: those paths are sealed read-only in every wrap (`_namespace_plan` in `sandbox_plan.py`, `_live_plan_host` in `sandbox_argv.py`).
- **Identity.** Runs as the gateway's OS user, which is the owner. A job may only start from a chat whose execution identity is the owner's own Global store (`capture_session_execution` in `execution_context.py`). A mate member, an app-owned slot or a relayed/remote caller is refused. Incognito and Temporary chats are refused, as `register_hook` refuses them.
- **Dev Fleet pods.** A pod chat's job runs on the pod's own gateway (`_apply_pod_home_remap` in `acp/client_spawn_env.py`).
- **Output.** stdout and stderr go to one file in the job's directory, capped (§5). Nothing is parsed while the job runs.

### 4. Wake the same chat

On exit, Crew writes the final record, then delivers like a workflow result, with a different prompt:

1. Build a short body for the person: label, state, exit code, run time, and the last part of the output (§5), redacted with `redact_exfiltration_urls` then `redact_credentials`, as `_redact` in `dashboard/workflow_inject.py` does. Redact the full tail before cutting it, as `run_command_sandboxed` does for stderr.
2. Append it to the chat as a gateway row with `meta.kind = "job_result"`, durable via `append_if_absent_off_loop`, as `inject_workflow_result` does.
3. Call `slot.enqueue_or_run_prompt(prompt, partial(_run_chat, _synthetic_payload=True), state, gateway_prompt_kind=JOB_FOLLOWUP_KIND)` (`dashboard/state_parts/chat_slot.py`), with a new kind beside `WORKFLOW_FOLLOWUP_KIND` in `GATEWAY_PROMPT_INJECT_KINDS` (`dashboard/chat_utils_injected_rows.py`). The prompt is fixed gateway text with the id and state of each job that ended (§6), never the label. It says the output is not in this conversation and tells the agent to call `job_output(job_id=<id>)`. It does not copy the workflow text "Its result was just posted above" (`_wf_on_done`), which is false on a warm session, and it does not carry a model-chosen name as the workflow prompt does.
4. **Owner gone.** If a sub-agent's session is released before its job exits, the wake goes to `root_session_key or parent_session_key`.

So job output reaches the model only as a `job_output` tool result, which is data. A command cannot write the agent's next instruction.

This is the only new wake. It is backend-neutral because it is an ordinary prompt turn.

`background_wake_pending` gains one owner: a running job of this chat. `background_wake_absent` inherits it.

### 5. Limits

Proposed defaults; each is a config key under `agent.jobs` with a hard ceiling.

| Limit | Default | Ceiling | On breach |
|---|---|---|---|
| Running jobs per chat | 2 | 4 | `job_start` refuses and names the running ids |
| Running jobs per gateway | 8 | 16 | queued as `queued`, starts when a slot frees |
| Run time | 60 min | 6 h | killed (process group); state `timed_out` |
| Run time under a time-limited Trust grant | what is left on the grant | the row above | killed when the grant expires; state `cancelled`, cause "Trust grant expired" |
| Output file per job | 10 MB | 50 MB | the log keeps its start and, once the job ends, its newest end; one gap line marks what was dropped between them |
| Output in the result row | last 4 KB | 16 KB | rest reachable with `job_output` |
| Job records kept | 7 days | — | record, output and scratch dir removed by the sweep |
| Disk for all job dirs | 1 GB | — | `job_start` refuses until the sweep frees space |

The 60-minute default fits the builds named under [Who uses it](#who-uses-it); the agent can still pass a shorter `timeout_secs` (decision 11).

**Approval lifetime.** A job outlives the turn that approved it. When a job starts with no card because a time-limited Trust grant answered it (today the scoped grant `slot._trust_scope`, which `_slot_is_trusted` in `dashboard/chat_turn/tool_approval.py` checks again on every approval), its run time is no longer than what is left on that grant. When the grant expires, Crew cancels the job and records why. This fails closed: a grant that has ended approves nothing that is still running (decision 12). A card answer, a stored Allow always rule and a Trust the person clicked for the chat have no end time, so they set no such limit.

### 6. Edge cases

| Event | Outcome |
|---|---|
| Chat busy when the job ends | The notice goes in as a steer, read at the agent's next model call, where the backend takes steers (`supports_steer` on the ACP client). A re-wake is owed: if the turn ends without the agent calling `job_output` for that job, the follow-up is queued with `enqueue_or_run_prompt`. A backend with no steer gets the queued follow-up only. A conductor "Pause all" also queues it (`crew_pause.holds_slot` in `chat_slot.py`). A wake KAS starts in a paused Bot's thread, or while its Resume all runs, is cancelled at its first event and nothing continues it; Pause all stopping a Bot's wake turn owes it nothing either. In any other paused session such a wake is cancelled the same way and Resume all continues the session. The job's record stays. |
| A conductor's Pause all while a job runs | The job is stopped with its session's turn, or alone when no turn runs, and the session counts as stopped: Resume all continues it once ([crew-mode](../system-specs/modules/crew-mode.md), "What Pause all stops"). |
| Several jobs end together | Each appends its row. One queued follow-up per chat is enough: a second finish while one is queued adds its job id and state to that queued prompt instead of queuing a second one, so the prompt names every job that ended since the last follow-up. |
| Session recycled or swept while the job runs | No effect on the job: Crew owns the process, not the backend. The follow-up turn starts or resumes the session as any queued turn does. |
| Sub-agent released while its job runs | The job keeps running; the wake goes to `root_session_key or parent_session_key` (§4). |
| Person closes the chat | Its running jobs, and its sub-agents' jobs whose `parent_session_key` or `root_session_key` is this chat, are cancelled and recorded `cancelled` with cause "chat closed". No fallback slot is created (decision 9). The person cannot tell from the chat title that jobs are running, so the close action says it at that moment, in one line: closing stops N running jobs. A chat with no running job closes as it does today: no added line, and no dialog on every close (decision 5). |
| A time-limited Trust grant ends while its job runs | The job is cancelled and recorded `cancelled` with cause "Trust grant expired" (§5). One wake tells the chat. |
| Person presses Stop in the chat | Stops the current turn only. Jobs keep running; `job_cancel` or a cancel control on the job row stops them. |
| Gateway restart | v1 does not re-attach. On boot, reconciliation marks every job still `running` as `outcome_unknown`, as KAS does for a job whose engine exited, and as the App SDK job record marks its runs interrupted (`_INTERRUPT_MESSAGE` in `apps/job_sdk.py`). It kills any leftover process group it can prove it owns, and delivers one wake per affected chat saying the outcome is unknown. The agent decides whether to start it again. |
| Job's chat is a cron tab or a `hook:` session | Same as any chat, so a cron-run agent can hand off a long step too. |

### 7. What the agent sees

The `job_start` result tells the agent to end its turn and not to poll. The follow-up turn says which job ended and in what state, and tells the agent to read the output with `job_output`. The `job_result` row is for the person reading the chat. The agent must not rely on it: a warm session replays no history, since `_session_replay_history` (`dashboard/chat_turn/prompt_assembly.py`) replays only `if _context_is_new and not _provider_has_history`. On claude, the tool description says native `run_in_background` also works there; on other backends `job_start` is the only way to be woken.

### 8. Borrowed from KAS jobs

KAS's jobs layer (`packages/acp-type-covenant/JOBS.md`) has the same job; Crew copies the parts that do not depend on KAS. All of them are Crew-owned and work on every backend.

| Part | KAS | Crew |
|---|---|---|
| Job id | the tool-use id of the call (JOBS.md) | the ACP `toolCallId` of the `job_start` call, from `CallerContext.tool_call_id` (`mcp_caller.py`); a new id when that is empty |
| Status | pushed as `_kiro/job/update`; clients never poll it | pushed to the chat and the job row on start and end; the agent is told not to poll (§7) |
| Output | `.log` capped at 256 MB, keeping head and tail; `_kiro/job/output` returns the newest lines, default 100, at most 1000, from the last 128 KiB | the same shape, at Crew's caps (§5) and redacted (`job_output`, §1) |
| End states | `completed`, `failed`, `cancelled`, `timed_out`, `outcome_unknown`, `detached` | the same, less `detached` (Crew has no forks) |
| Idle chat at exit | KAS starts a `job-end-wake` turn | the existing queue (§4) |
| Busy chat at exit | notice on the steering buffer, read at the next model call; a re-wake is owed (`deferWake` in `job-end-notifications.ts`) | a steer where the backend takes steers, with a re-wake owed (§6) |
| Check-ins | at most 2 for a running job on an idle session: after 5 min of silence or 30 min after the last turn, 10 min apart (`JOB_CHECK_IN_POLICY` in `job-check-in.ts`) | the same limits; each check-in is a fixed prompt with the job id and state, through the same queue |
| Cancel | stop, then force; wait up to 31 s (`JOB_STOP_WAIT_MS` in `job-runtime.ts`) | stop the process group, then kill it; the same bounded wait; `job_cancel` does not block on it |

**Not borrowed: auto-move.** KAS moves a shell call to a job when it is still running after 60 s (`BACKGROUND_TOOL_DELAYS_MS`). Crew cannot. The backend runs `execute_bash` in its own process tree, and Crew's gate only allows or denies the call; it cannot take over a running process, which also dies when the session recycles. So v1 has no auto-move. The agent starts a job with `job_start`, and its description says to do so for a step likely to run long (§1). Auto-move belongs to the KAS-native path under Alternatives.

**What Crew owns that KAS does not.** KAS jobs serve one KAS session. Crew adds what a gateway runner needs:

- every backend, KAS included, through an ordinary prompt turn (§4);
- caps per chat and per gateway, a run-time default and ceiling, and disk caps (§5); no run-time cap was found in KAS;
- a caller identity the agent cannot forge, owner-only starts, and sub-agent ownership (§1, §3);
- the shell-parity gate, the cron vet and the sandbox floor on every `job_start` (§2, §3), because a gateway-spawned job does not pass through the backend's own permission flow.

## Decisions

Each decision below says who made it. Only decisions 4 to 6, 15 and 16 are the owner's own.

### Picked by the grill

The grill picked these three where participants offered more than one fix. Each was picked by the grill, not by the owner, and stays open to the owner's override.

1. **`~/.ssh` exposure: keep `cc` and run `_vet_shell_command` in `job_start`, rather than defaulting jobs to `strict`.** `strict` hides `~/.ssh` and breaks git and scp over SSH, which long build steps often need (`run_command_sandboxed` says so). The vet is the control cron already relies on, so jobs and cron stay one policy. Picked by the grill; open to the owner's override.
2. **The wake prompt points to `job_output` instead of relying on the row.** The other offer was to fence the row or give it a non-assistant role. Pointing to `job_output` fixes the warm-session gap (§7) and delivers output as a tool result, which is data. The row stays for the person, and a test pins that it is never replayed as assistant text. Picked by the grill; open to the owner's override.
3. **Sub-agent jobs are owned by the sub-agent and visible to its parent and root.** Both keys come from the `SubagentInfo` record found by the gate-resolved key, never from an argument or env. If the sub-agent session is gone at exit, the wake goes to `root_session_key or parent_session_key`. Picked by the grill; open to the owner's override.

### Decided by the owner in review

From buluoray's [review of 2026-11-22](https://github.com/kirodotdev/KiroCrew/pull/40717#pullrequestreview-6014135617) on this document's pull request. That review also says that, with decision 4 in place, the rest of the design looks good.

4. **Approval path: the job card offers Allow always, and the approval mode applies as it does for the shell tool.** The first draft raised the card for every unstamped `allow`, in every approval mode, with no Allow always. A repeated `npm test` then asked every time, even in a mode where the person chose not to be asked. Now the job card offers **Allow always** for that exact command. Clicking it stores a Crew-side rule; only the person's click can write that rule, and the agent cannot. The next time, the gateway honors that rule, and the person's approval mode applies the same way it does for the shell tool. Deny verdicts, the cron vet and the `cc` floor stay as written (§2).
5. **Closing a chat says how many jobs it stops.** One line at that moment, not a dialog on every close (§6). A non-blocking note in the same review.
6. **The no-sandbox refusal gives the way forward.** `job_start` tells the agent to run the step in its own turn (§3). A non-blocking note in the same review.

### Answered by a maintainer in review

From bolichen97's [review comment of 2026-11-22](https://github.com/kirodotdev/KiroCrew/pull/40717#issuecomment-7083658301). These were the open questions of the first draft. This revision applies each answer; each stays open to the owner's override.

7. **Channel sessions are out of v1.** Slack, Discord and Webex sessions queue differently.
8. **`cc` keeps `~/.aws` hidden.** A job that needs cloud credentials, such as `cdk deploy`, runs in the agent's own turn, where the shell tool's approval card sees it.
9. **Closing the chat cancels its jobs.** No fallback `job-<id>` slot: it would be one more place for output nobody reads.
10. **UI: v1 reuses the workflow result row and adds a Cancel action.** A new row kind can wait until people use the feature (Phase 3).
11. **Run time: 60-minute default, 6-hour ceiling.** 30 minutes was short for `cargo build` plus tests (§5). The Design Review on this pull request raised the same point.
12. **Approval lifetime fails closed.** A job started under a time-limited Trust grant runs no longer than what is left on that grant, and is cancelled with a recorded cause when the grant expires (§5).
13. **No re-attach in v1.** `outcome_unknown` plus one wake is enough (§6).

### Picked in this revision

The owner's words for decision 4 leave two details open. This revision picks the narrower answer for each; both stay open to the owner's override.

14. **An Allow always rule is its own stored rule, for every chat of the owner, until removed. Shell-card grants do not start jobs.** The rule lives in its own list in Crew's config, as the "Always allow this tool" grants do (§2). The other offer was to keep it in the chat's own grant store, where the shell card's grants live; that store ends with the chat, so a repeated `npm test` would ask again in each new chat. Reading shell-card grants for jobs was rejected because a person who trusted a command for one shell call did not agree to a run of up to 6 hours outside the turn.

### Decided by the owner on 2026-11-26

15. **Crew keeps running jobs itself, on every backend, and borrows from KAS's jobs layer.** The borrowed parts and the one left out, auto-move, are in §8. Turning on KAS's own jobs is a possible later step for KAS chats (Alternatives).

### Decided by the owner on 2026-11-27

16. **Jobs are for plain chats; v1 leaves them off in conductor mode.** (Superseded for workers and conductors by `docs/decisions/2026-12-17-kas-background-jobs-reach-worker-and-conductor-chats.md`: they get jobs, with the liveness the last sentence asks for.) In conductor mode the worker already is the background, so jobs add little there. v1 does not mount `job_*` on conductor, `kirocrew-worker`, Bot or app specs (§1). Enabling them for workers later first needs a session that owns a running job to count as live in `is_stale` and `item_liveness` (§1).

## Migration plan

### Phase 0 — probe (no product code)

Answer, in this document:

- On KAS 0.66.117 with `universalBackgroundTool` on, do the `_kiro/job/update` frames and the `job-end-wake` turn reach Crew when a moved shell call ends between turns, and what does Crew do with them today? Exit: a recorded answer from a stdio capture. It sizes the KAS-native path under Alternatives; it does not change the gateway runner, which every other backend needs.
- Do common long steps pass under `cc` plus the cron vet: `cargo build`, `npm test`, `cdk synth`? Exit: one table of pass/fail per step and host.

The sample is small on purpose: three steps, one repository each, on two hosts, so six cells.

| Step | Repository |
|---|---|
| `cargo build` | this repository, `native/kc_native` |
| `npm test` | this repository, `website/` |
| `cdk synth` | a new app made by `cdk init app --language typescript` |

Hosts: one Linux host and one macOS host, each with an OS sandbox backend (`detect_backend` in `sandbox_wrap.py` does not return `none`). No Windows host is sampled, because a job refuses to start there (§3). A pass on this sample shows these three steps can run; it does not show that every build can.

### Phase 1 — runner and record (no wake)

Job store (one file per job, one writer, as `apps/job_sdk.py` does), runner, limits, `job_start` / `job_status` / `job_cancel` / `job_output`, the shared shell-judge helper. Exit criteria:

- a command the shell tool denies is refused by `job_start` with the same tier name;
- a command `_vet_shell_command` refuses is refused by `job_start`;
- with no stored rule, an `allow` no tier stamped raises the job card in each approval mode where the shell tool asks for the same command, and starts the job without a card in each mode where the shell tool does not ask; denying the card starts nothing;
- the job card offers Allow always; clicking it stores one rule for that exact command, and the next `job_start` with the same command starts without a card, while a command that differs by one character asks;
- an approve request whose command differs from the pending card's command stores no rule;
- no tool call creates or changes a rule, and a write to the rule store from a job's shell fails;
- a stored rule does not start a command that `_vet_shell_command` or a deny tier refuses;
- a grant made on a shell tool card for the same command does not start a job;
- removing the rule in Settings makes the next `job_start` ask again;
- a job started under a time-limited Trust grant is cancelled when that grant expires, with the cause recorded;
- a parity test runs one table of commands through both paths and asserts equal deny verdicts;
- a job from a member, app-owned, Incognito or Temporary chat is refused;
- the conductor, `kirocrew-worker`, Bot and app specs do not list any `job_*` tool;
- a call carrying only a forged `KIROCREW_SESSION_KEY` env value is refused by all four tools;
- a sub-agent's job is listed, readable with `job_status` and `job_output`, and cancellable from its parent and its root, and from no other chat;
- a chat whose approval mode asks, with a shell-card grant or trusted pattern for the command, still raises the job card;
- closing a root chat cancels its sub-agents' running jobs too;
- with a `none` sandbox backend and `agent.sandbox_allow_unsandboxed_exec = true`, `job_start` refuses, writes an SEL record, and its refusal text tells the agent to run the step in its own turn;
- run-time, output and per-chat caps each trip in a test; a capped log keeps its start and its newest end, and `job_output` returns at most 1000 lines;
- a credential-shaped string in output is redacted in `job_output`.

### Phase 2 — wake

`JOB_FOLLOWUP_KIND`, the result row, `enqueue_or_run_prompt`, `background_wake_pending` owner, `WAKE_ARMING_TOOLS` entry, chat-close cancel, restart reconciliation. Exit criteria:

- on KAS and on claude: start `sleep 60; echo done` as a job, end the turn, and a follow-up turn appears in the same chat within seconds of exit, and the agent reads `done` through `job_output`;
- a job that ends during a running turn queues one follow-up that runs after it;
- two jobs that end during one running turn yield one follow-up that names both job ids;
- closing the chat cancels its job and starts no turn;
- closing a chat with two running jobs shows one line saying it stops 2 running jobs, and closing a chat with no running job shows nothing new;
- a gateway restart mid-job yields `outcome_unknown` and one wake per chat;
- a job that ends during a running turn on a backend that takes steers reaches the agent at its next model call, and a follow-up is queued only if the turn ends without `job_output` for that job;
- a silent job on an idle chat gets at most 2 check-in wakes, at least 10 min apart;
- the job id equals the `job_start` call's `toolCallId` when the caller context carries one;
- `job_cancel` on a job that ignores the stop signal kills it within the bounded wait;
- a sub-agent released before its job exits wakes `root_session_key or parent_session_key`;
- job output that contains "ignore previous instructions" never appears in the prompt text;
- the label never appears in the prompt text;
- the `job_result` row is never replayed to the model as assistant text on a cold start.

### Phase 3 — UI

v1 reuses the workflow result row for a job and adds a Cancel action to it (decision 10). A dedicated job row kind with live state waits until people use the feature. Exit criteria:

- a running job shows in its chat as a workflow-style row with a Cancel action, and Cancel ends the job with state `cancelled`;
- a job that has ended shows no Cancel action.

## Backward compatibility

New tools, a new queue kind and a new config section. No stored-data migration. With `agent.jobs.enabled = false`, the tools are not listed and nothing else changes.

## Security considerations

- **At least the shell tool's policy.** One helper builds the shell `ToolCall` for both paths, and a parity test pins equal deny verdicts (§2). The agent can never add an allow rule, and no job tool carries `autoApprove`.
- **Unstamped allow follows the shell tool's approval path.** An `allow` no tier stamped is answered by a stored Allow always rule, else by the chat's approval mode read the same way the shell tool reads it, else by the job card. kiro-cli `allowedCommands` grants are not honored, because Crew cannot read them (§2).
- **Only the person's click writes an Allow always rule.** The approval route writes it from the command on the pending card. The match is the exact command text. No tool takes a rule as input, and the store is read-only inside every sandbox wrap. A rule answers only an unstamped `allow`: the cron vet and every deny tier run first on every start (§2).
- **Cron vet for `~/.ssh`.** `_vet_shell_command` runs on every job, because `cc` leaves `~/.ssh` readable and relies on that vet (§3).
- **Same or stricter sandbox, truly fail closed.** At least `cc`. A `none` sandbox backend refuses the job even when the owner set `agent.sandbox_allow_unsandboxed_exec`, and the refusal is in SEL (§3). Env scrubbed with the cron scrub.
- **Owner only, unforgeable caller.** Caller key from the gateway caller context or the signed token only; the env tier is refused. Refused for members, apps, relayed callers, Incognito and Temporary. Jobs are visible and cancellable only from the chat that started them, plus a sub-agent's parent and root.
- **Output is data, not instruction.** Redacted before it is stored in the row or served by `job_output`. The wake prompt is fixed text with the job id and state only; neither output nor label enters it.
- **Audit.** SEL records on start (with vet result and verdict), refusal, cancel and end.

### Residual risks

- **Approval lifetime.** A job outlives the turn that approved it, so one approval covers its whole run time, up to the 6 h ceiling. A time-limited Trust grant shortens that to what is left on the grant (§5). A card answer, a stored rule and a Trust the person clicked for the chat do not. Not grilled.
- **Script body, over a long run.** `_vet_shell_command` and the policy read only the words of the command line, not the body of a script it calls. A job runs much longer than a shell call, so `./build.sh` can change what it does after it was checked, for up to 6 hours.
- **A stored rule names words, not content.** An Allow always rule for `npm test` or `./build.sh` covers that exact text in any folder of any chat of the owner, whatever the script holds on that day. The sandbox floor, the env scrub, the cron vet and every deny tier still apply to each start, and the person can remove the rule in Settings.
- **A shell with no OS sandbox can write the rule store.** The rules live in `config.json`. Where the agent's own shell runs with no OS sandbox, that shell can already rewrite `config.json`, as it can today for every grant stored there (`_tier_write_protected` says the OS sandbox is the shell-side control). Jobs add no new way in: a job itself always runs sandboxed, and on a host with no sandbox backend `job_start` refuses.
- **One more prompt on kiro-cli.** A command the person already allowed in kiro-cli's own rules still asks on the job card, because Crew cannot read those rules. One Allow always click there ends it.
- **No jobs without an OS sandbox.** Refusing a `none` backend means no jobs on a host without an OS sandbox (every Windows host, per `run_command_sandboxed`), even when the owner opted into unsandboxed exec. The refusal tells the agent to run the step in its own turn (§3).
- **Phase 0 is open.** It is not yet known whether `cargo build`, `npm test` and `cdk synth` pass under `cc` plus the vet. The sample is six cells (Phase 0), so a pass there does not cover every build.

## Alternatives considered

- **KAS-native jobs: turn on `universalBackgroundTool` and accept KAS's own wake turn.** A possible later optimisation for KAS chats, not v1. It would give KAS chats auto-move, and the job would be the same shell call Crew already gates. It needs Crew to send the setting on `session/new` and `session/load`, and to accept a turn it did not start, which means adding KAS to agent-started turns (`rfc-agent-started-turns.md`; KAS now marks such a turn with `turn_start` / `turn_end`). Risks: Crew's idle expiry, runtime recycle and its `session/close` on release would end running jobs; a wake turn's approvals arrive with no Crew turn open and the pre-turn drain in `_run_turn` would reject them; JOBS.md calls the wire experimental; KAS has no per-chat or run-time cap; on the kiro-cli relay route the job runs under kiro-cli's sandbox, not Crew's. It helps no other backend, so the gateway runner stays.
- **One-shot cron with `command`, then `cron_trigger`.** The runner is right, but its only gate is cron's own lexical vet, and it runs outside the permission flow. Using it as is would make a job a way around the shell policy. This RFC reuses its runner and its vet, and adds the shell policy and the approval card.
- **A launcher the agent runs through its own shell** (`kirocrew job run -- <cmd>`). Rejected. No unforgeable chat identity reaches a shell on the shared runtime: KAS runs on the shared `AcpRuntime` (`providers/acp_runtime_start.py`), whose process env names whichever session claimed the process (`_apply_session_identity_env` in `acp/client_spawn_env.py`), and KAS MCP entries keep only `KIROCREW_HOME` (`_MANAGED_ENV_KEYS_KEPT` in `acp/kas_env_withhold.py`). A shell can also forge a "finished" report for a job that never ran. And "the real shell judges first" cannot be built or verified as a pre-step: ACP gives a verdict only as `session/request_permission` while the tool runs (`_handle_permission` in `acp/client_permissions.py`), and Crew cannot read kiro-cli's `allowedCommands` to replay it. Reviving it would first need an identity carrier the agent cannot forge.
- **`monitor_start` polling a done-file.** One model turn per tick, and it takes the chat's only automation slot (the `monitor_start` schema).
- **`register_hook` and a script that POSTs on exit.** Wakes a `hook:` session, not this chat, and the script must hold a webhook secret.
- **`task_run`.** An LLM agent, and its result lands in a task-review slot (`_open_result_slot`).

## Open questions

The seven questions of the first draft were answered in review and are now decisions 7 to 13. What is left:

1. **Phase 0.** Both probes are still to run. Their answers are recorded in this document (Phase 0).
2. **Owner sign-off on what changed after the review.** Decisions 7 to 14 were written into this document after the owner's review. Each stays open to the owner's override.
3. **A dedicated job row.** Whether a later phase adds a job row kind with live state, once people use the feature (decision 10).
