# Kiro Workflows on Kiro Agent (`kas_workflows`)

Kiro Crew drives the workflow engine Kiro Agent (KAS) brings, over KAS's
`_kiro/workflow/*` extension methods. KAS owns recipes, runs and their history.
Kiro Crew keeps an in-memory mirror of the run rows, holds every step question and
plan approval for a person, answers a step's tool approvals under the approval mode
of the chat that owns its run, and finds each run's chat from the run's parent
session, so after a restart it can ask KAS for its runs and reconnect them. It
keeps no record of its runs on disk. The code is `src/kiro_crew/kas_workflows/`
plus the seams in the ACP layer named below. Kiro Crew's own engine, which runs
`ctx` scripts on every harness, is a different subsystem:
[workflows.md](workflows.md).

## The gate

- `engine.engine_for(backend)` answers `ENGINE_KAS` when the backend's capabilities
  carry `native_workflows` (the backends in `ACP_BACKENDS_NATIVE_WORKFLOWS`, which
  is Kiro Agent only), else `ENGINE_CREW`. Every branch between the two engines
  reads it, never a backend id.
- `engine.kas_workflows_enabled(config)` is the single gate for every Kiro
  Workflows surface: the backend brings the engine and the operator turned on
  `agent.kas_workflows` (default off). An unreadable config reads as off.
- `chat.chat_workflows_enabled()` is that gate plus `chat.dashboard_wired()`: the
  dashboard has installed the router's turn starter (`router.install_turn_starter`).
  Without the turn starter nothing could answer a run's steps or read its end, so
  the switch turns nothing on.

The dashboard calls the router's entry points (`KasWorkflowRouter.launch_request`
and `start_in_session`, `router.reconnect_from_turn`,
`router.observe_from_turn`, `KasWorkflowRouter.recover_on_boot`,
`router.install_turn_starter` and `router.install_dashboard_hooks`) and the chat
helpers `chat.rewind_refusal`, `chat.runs_since`, `chat.has_kas_workflows` and
`chat.AUTHOR_REDIRECT` ("The dashboard", below). Its workflow startup installs the turn starter and the
dashboard hooks on every gateway, so the switch alone decides whether a dashboard
chat gets the workflow surface. A worker thread imports their modules after the bind
and the install runs before the workflow routes open
(`workflow_startup._install_kas_workflow_hooks`), so the gateway prints
`KIROCREW_READY` without waiting for it. With the switch off, what runs is the runtime sink,
which folds run notifications into the mirror instead of fanning them out to every
session on the process, and the reader loop's fail-closed answer to a step request
nobody claimed. A step request the router claims is refused
(`router_gate._run_refusal`), so no step's call is approved, under Trust or
otherwise; a request held before the switch went off stays held until Stop, and so
does a new one whose last switch read, under the write lock right before its approval
is written, finds it off.
The switch is read again once the tool gate returns, before a grant, an approval
mode or a hold, so a request whose PreToolUse hooks were running when it went off
is refused too. Every approval of a step's request reads the switch once more under
the runtime's stdin write lock, in the check that runs right before the frame is
written (`router_answers._send`'s `withdrawal_check`): from
`router_answers._send_allow` for Trust, Trust reads, YOLO, a step grant and the mode
sweep, and from `router._answer` for a person's allow, so a switch turned off while
an approval waits for that lock stops it too. Read off there, nothing is sent and the
claim stays owed: a held request keeps waiting, a person's allow leaves it on the
waiting list, and a new one is held. A held request whose re-check
reads the switch off (`SWITCHED_OFF_REFUSAL`) is not refused either: the person's
allow shows that the switch is off, the sweep skips it, and it waits for its Stop,
which answers it cancelled. The security log keeps the approval row written just
before that read, and a `withheld` row right after it names the same request: the
approval row's request id, run, step and tool, with the reason "Kiro Workflows is
turned off". It is written best effort, since nothing is sent either way.

## Modules

| Module | What it owns |
|---|---|
| `src/kiro_crew/kas_workflows/wire.py` | The one place a `_kiro/workflow/*` method, notification or payload field is spelled or parsed; the run-row control rules (`run_controls`). |
| `src/kiro_crew/kas_workflows/mirror.py` | `RunMirror`, the pure reducer that folds list rows, `load`/`inspect` answers and notifications into bounded run rows. |
| `src/kiro_crew/kas_workflows/engine.py` | The gate above. |
| `src/kiro_crew/kas_workflows/chat.py` | Which sessions get KAS's model-facing surface, the workflow tool allowlist, the rewind guard. |
| `src/kiro_crew/kas_workflows/chat_switch.py` | The `agent.kas_workflows` switch, sent as `session/set_config_option` to each running chat's Kiro Agent session for its next turn, and sent again before a turn whose session missed it. |
| `src/kiro_crew/kas_workflows/launch_setting.py` | A dashboard chat's "Use workflows" option (`workflowLaunch`): reading it, the person's remembered pick for new chats, and setting it on a session a start brings up ("Use workflows, per chat", below). |
| `src/kiro_crew/kas_workflows/router.py` | `KasWorkflowRouter`, the one gateway-wide router, its sinks, step admission, held approvals and questions, reconnect and observe turns, `reattach`, the redaction sites. |
| `src/kiro_crew/kas_workflows/router_base.py` | The router's types, limits and pure helpers (`WorkflowLaunch`, `PendingApproval`, `DashboardHooks`, `session_binding`). |
| `src/kiro_crew/kas_workflows/router_dashboard_hooks.py` | The `DashboardHooks` a dashboard state gives the router (`dashboard_hooks`, re-exported by `router.py`). |
| `src/kiro_crew/kas_workflows/recipe_steps.py` | A recipe definition's steps with their agent and raw prompt, in plan order (`definition_steps`), which `router.py`'s recipe detail redacts and caps. |
| `src/kiro_crew/kas_workflows/router_gate.py` | The judgement on a step's request: one identity event, the chat turn's checks, the mode-change sweep `recheck_pending`; the stop of a run a Dashboard card's turn started. |
| `src/kiro_crew/kas_workflows/router_answers.py` | Exactly one answer per step request, and no allow after the step's Stop. |
| `src/kiro_crew/kas_workflows/router_launch.py` | A launch: its bounds, the run's creation and start, and the launches whose outcome is unknown. |
| `src/kiro_crew/kas_workflows/router_reads.py` | Reads: run rows, recipes, a project's runs, a chat's runs, a run's project, a step transcript. |
| `src/kiro_crew/kas_workflows/router_controls.py` | Run and step controls on the process that drives the run. |
| `src/kiro_crew/kas_workflows/router_recovery.py` | Which chat a run belongs to, reconnects and boot recovery. |
| `src/kiro_crew/kas_workflows/chat_sessions.py` | The session map's copy of each dashboard chat's Kiro Agent sessions, earlier ones included, and its folder. |
| `src/kiro_crew/kas_workflows/asks.py` | Step questions in both of KAS's shapes, and the plan view of a plan approval. |
| `src/kiro_crew/kas_workflows/policy.py` | The deny-rule screen and the tool gate on a step's request. |
| `src/kiro_crew/agent_sdk/turn_pre_tool_block.py` | The PreToolUse hooks one turn of an agent fires, with a second agent's spec hooks in the same fire when asked, built and run on one permission request; the step gate's only hook call. |
| `src/kiro_crew/kas_workflows/step_transcripts.py` | Each step session's conversation and the model and effort level it runs on, kept in memory from the frames its process sends. |
| `src/kiro_crew/kas_workflows/project_root.py` | Which project directories a request may name. |
| `src/kiro_crew/kas_workflows/step_identity.py` | Re-exports the step identity caches and `with_chat_session_rules` (a step's event with what the chat's session stamps on its agent's requests) from `src/kiro_crew/agent_sdk/kas_step_identity.py`. |
| `src/kiro_crew/agent_sdk/kas_workflows_driver.py` | The ACP pieces the package needs, behind the agent SDK boundary (`scripts/check_agent_sdk_boundary.py`): the query process, reject option, permission event, the question's no-answer reply, `bind_waiting_sinks` and `existing_router` from `acp.workflow_sink`, and re-exports of the ACP names the step transcripts and the turn-end check read (`turn_boundary`, `KIND_TURN_END`, `KIND_USER_MESSAGE_ID_ASSIGNED`, `kiro_meta` and seven `UPDATE_*` kinds), and of the names the `agent.kas_workflows` switch reads (`KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION`, `engine_switches_workflows`, `engine_version_text`, `routes_runs`, `AcpTimeoutError`). |
| `src/kiro_crew/acp/workflow_sink.py` | The seam a runtime hands the frames its session demux cannot place through. |
| `src/kiro_crew/messaging/workflow_markers.py` | The human line a linked channel thread shows for a workflow marker row or event row. |
| `src/kiro_crew/person_ask.py` | The calls no rule may approve on its own; a plan handoff is one of its four sources (`PLAN_TERM`, `plan_handoff`), for every approval path outside this package that a plan reaches, and, with a first use of the AWS access tool, one every approval mode answers (`held_past_trust`). |
| `website/src/components/workflows/kas/` | The dashboard's client of the Kiro Workflows routes and its views ("The dashboard client" and "The dashboard UI", below). |

## Wire and mirror

`wire.py` parses every payload the same way: a payload missing a required field
(an id, a name, a known status) parses to `None` and is dropped, an unknown or
malformed optional field is dropped and the rest kept, and unknown extra fields are
ignored. So an additive KAS change cannot break Kiro Crew, and a row Kiro Crew
cannot identify is never shown. `run_controls` gives each row one primary action
(open to resolve, then pause, then resume), Stop in its own slot, "Pausing" while a
pause is pending, and nothing on a terminal run. A live row needs a person
(`needsAttention`) while a step waits on an approval or an answer, while the router
holds an ask of the run for a person (a plan handoff, a step's permission request or
a step's question; Kiro Agent's row does not list a running run's plan, nor a step's
permission request that follows the person's reply), and while the run is paused for
anything but the person's own pause or stop. The rows that need a person sort first.

The mirror is memory only; KAS is the only durable store of runs. Each input moves
only what it carries, so inputs may arrive in any order. Its bounds: 500 live runs
(`MAX_LIVE_RUNS`, a new live run past it is not recorded), 200 terminal runs
(`MAX_TERMINAL_RUNS`, oldest dropped first), 2,000 node instances per run, 64
remembered project scopes, 1,000 characters per kept string, 20,000 values per
payload. What a cap cuts is counted on `RunMirror.dropped` and logged at debug
level, one line per input that lost any: on most loads the value cut is an entry of
the run's `originalUserMessages`, which no view shows.

The steps a plan update queues (`steps_queued`, a plan handoff included) show as the
run's queued steps until Kiro Agent resolves the update; once it is applied they
replace the plan's steps that have not started. The applied frame's `pendingSteps`
is the queue as it then stands, empty, so the steps applied are the ones the queue
frame carried.

## The runtime seam

Every runtime whose backend is in `ACP_BACKENDS_NATIVE_WORKFLOWS` gets a sink at
construction (`workflow_sink.sink_for`), bound to the router; a runtime on any other
backend has none and its reader loop is unchanged. A runtime started while no router
exists gets a stand-in (`_SinkUntilRouter`) that builds none: a switched-on chat's
session start on the runtime, or its first `_kiro/workflow/*` notification, builds
the router and binds it (`_SinkUntilRouter.bind_router`), and a router built
first by anything else binds every waiting stand-in (`bind_waiting_sinks`), so a
runtime's start builds no router and turning the switch on finds every process. A
router module another thread is still importing counts as no router
(`workflow_sink.existing_router`). A session start offers the workflow tools only
to a switched-on dashboard chat, and only on a runtime whose sink routes runs
(`workflow_sink.routes_runs`): not with no sink, and not with a stand-in whose
router cannot be imported or built at that start, which is logged and tried again
at the next one. With the switch off or on another harness no runtime start,
session start, ordinary chat turn or workflow route builds the router: a route's
switched-off answer reads `workflow_sink.existing_router`, since a router nothing
built holds no run. A reconnect or observe marker answered there, and a stand-in's
first `_kiro/workflow/*` notification, still build it. A router build that fails
is logged at warning once per stand-in and at debug after that. The router is kept only once its turn starter and hooks are set, and a
runtime the router gives no sink stays waiting. The reader loop
(`src/kiro_crew/acp/runtime_reader_loop.py`) offers the sink three kinds of frame:

- Run notifications (`wire.NOTIFICATION_METHODS`) are claimed: they go to the router
  and never to the session demux, because they name a run, not a session.
- `session/update` and `_kiro/session/notify` are watched: the router sees them and
  the demux still routes them. A step session's `session/update` frames feed its
  transcript and its tool identity caches; a step's note to its run's parent
  becomes a notice row and may start an observe turn.
- `session/request_permission` and `_kiro/userInput` on a step session (one KAS
  opened itself, registered nowhere) are claimed only when the router knows the
  step's process, the step's run, and a mode reader for the run's chat
  (`KasWorkflowRouter.note_chat_session`). A claimed request is the router's to
  answer exactly once; a replay of one it still owes (a `session/load`) is skipped.
  An unclaimed request gets the reader loop's fail-closed answer. A question whose
  handler raised is answered "no person could answer", because KAS reads a
  `cancelled` question as yes.

Every sink method is synchronous and returns at once, since it runs on the one
stdout demux of every session on that process.

## Which sessions get the surface

KAS gives a session `run_workflow`, `inspect_workflow`, `update_workflow`, the
`/workflow-*` commands, the `wf-*` step agents and its orchestrator steering only
while the session's workflows value is on: `session/new` or `session/load` sets it
with `_meta.kiro.settings.workflows.enabled` (`chat.workflow_settings`), and
`session/set_config_option` with `configId: "workflows"` changes it on an open
top-level session from its next turn (kiro-team/kiro-agent #6255). Kiro Crew states
it for a dashboard chat only (`chat.workflow_start`, a `dashboard` session key), and
states on only for a runtime with a sink and only while `chat_workflows_enabled()` holds. The
start records what the session got once KAS accepted it, after the agent's tool
list check, the engine version check and the sink check (`chat.note_accepted_start`:
`chat.note_workflow_chat` for on, `chat.note_switchable_chat` for off with the tool
names, each keyed by the session id's digest and naming its chat), and
`chat.has_kas_workflows` reads the entry of the chat's live Kiro Agent session. The
record is by session because one chat can have two starts under way: picking a
project right after the chat opens starts a second session, and KAS may accept the
one the chat does not keep last. A chat whose router could not
be built at its start is recorded without the tools, so Kiro Crew's authoring
routes take its request and its turns name no chat while the switch is off. Asking
changes no record; only a start, a load or a switch call KAS accepted does, so an
MCP re-inject that keeps the running session keeps the record, and the switch
still reaches that session. A warm
pool session starts under no chat's key, so it gets no tools, and a chat that
claims one answers no, since the record never names that session.
A chat's session that starts while the gateway start still installs the turn
starter waits for that install first (`chat.note_dashboard_wiring`), so it gets what
a later one gets. Sub-agents, cron turns and task-runner steps never get it: KAS's steering
tells the model to hand work to workflows, and a headless worker would start runs
nobody watches.

- The active agent's `tools` allowlist filters KAS's own tools too, so the copy of
  the agent sent with that session gains `chat.WORKFLOW_CHAT_TOOLS`
  (`run_workflow`, `inspect_workflow`, `update_workflow`,
  `save_workflow_definition`, `validate_workflow`, `send_message`; a `"*"` list is
  left alone). `send_message` is KAS's own tool, with which the chat reaches a
  session of its own run, such as a step waiting on its question. Kiro Crew's own
  `@kirocrew-core/send_message` notifies the person. KAS names an MCP tool
  `mcp_<server>_<tool>` in front of the model, so the model sees the two as
  `mcp_kirocrew_core_send_message` and `send_message`.
- Only a chat agent whose own tools allow what a run's steps do gets the surface
  (`chat.agent_allows_workflows`): a `"*"` list, a list matching `run_workflow`, or
  one matching both the shell and a write tool, with no `excludedTools` entry
  matching the shell or `run_workflow` and at least one write tool still left after
  `excludedTools`, since Kiro Agent's filter removes only the tools an exclusion
  matches (`"*"` excluding `delete_file` keeps workflows; excluding `write` or all
  four write tools takes them away). The check reads the projected
  list Kiro Agent filters its tools with, so an entry matches exactly as Kiro
  Agent's `matchesPattern`, in Kiro Agent's tool filter, has it: an id (`execute_bash`
  also matches `execute_pwsh`, and the reverse), a tag (`shell`, `write`,
  `@builtin`), or a `*` or `?` pattern over ids and tags. The shell counted is the
  one Kiro Agent mounts on this platform, `execute_bash` on Linux and macOS and
  `execute_pwsh` on Windows; an exact id of either shell matches it, while a `*` or
  `?` pattern meets only the mounted one, so on Linux `execute_p*` plus a write
  tool gets no workflows and an exclusion of `execute_p*` takes none away. The write tools are the
  file writers Kiro Agent tags `write`: `fs_write`, `str_replace`, `fs_append` and
  `delete_file`. Kiro Agent tags `code` `write` too, but mounts it only while code
  intelligence is on, so `code` is not counted: an agent whose only write tool is
  `code` (`"*"` excluding `fs_write`, which the projection turns into the four
  file writers) gets no workflows, whether code intelligence is on or off.
  `builtin`, `filesystem`, `all`, `@builtin/` and
  `@builtin/*` match no tool there, so a list of only those gets no workflows and an
  exclusion of them takes none away. A run's steps
  run as Kiro Agent's own step agents unless its plan names another, each with
  that agent's own tools, which carry the shell and writes. Any other chat's start
  and load say `enabled: false` and add no tool: an agent with no tools (`[]`, the
  guest, lite and knowledge agents, an agent with no list), read tools only (a blank
  agent's `fs_read`, `grep` and `glob`, the Bot Dashboard manager), or a custom list
  missing the shell or writes. The default agent, the team lead and a Bot's chat
  keep it, unless the chat's session runs in a remote workspace: there every
  built-in is replaced by the workspace's tools before this check
  (`runtime_remote_workspace._remote_workspace_agents`, which also drops a bare
  `run_workflow`), so no chat agent's list reaches the shell, writes or
  `run_workflow` and the chat gets no workflows, because a step's own shell
  and writes would act on this machine, outside the workspace's fence. A step's
  call is still judged by the chat's approval mode, the deny
  rules, the chat agent file's limits, governance and the hooks ("A step's
  request", below). A load that says `enabled: false` with no tool names for the
  session its chat was recorded on drops that record (`chat.forget_workflow_chat`),
  so Kiro Crew's own workflow routes stop redirecting the chat to a `run_workflow`
  it no longer has.
- The tool names are sent to every dashboard chat whose agent allows workflows on an
  engine at Kiro Crew's minimum, whatever the switch (`chat.workflow_start`). KAS
  places a workflow tool only while the session's value is on, so a chat started
  with the switch off shows the model none, and the switch can give them to it from
  its next turn. The minimum is
  `kas_engine_features.KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION`, 0.66.187, the first
  kiro-agent release that can carry #6255, checked at a session start, a load and
  the switch call; an unknown version counts as older. An older engine keeps a
  loaded session's saved message 0, so its tools and its instructions would
  disagree: below the minimum a chat starts with workflows off and no tool names,
  and one warning line per engine process names both versions. The Workflows tab and
  its routes keep their own gate.
- Every `session/new` and `session/load` of a dashboard chat on Kiro Agent states
  the value, `enabled: true` or `enabled: false`. KAS saves it on the session record,
  keeps it on a load that states none, and applies a stated value over the saved
  one, rebuilding message 0 with or without its workflows instructions. So a chat
  whose process ended, or every chat after a gateway restart, gets the switch at
  its next load and does not restart for it. Other sessions carry no workflow key.
- The switch reaches a running chat at its next turn, on the same session and
  process (`kas_workflows/chat_switch.py`). When `agent.kas_workflows` changes, the
  config watch's `agent.kas_workflows` applier schedules `follow_switch`, which
  sends `session/set_config_option` `{configId: "workflows", value: "on" | "off"}`
  once to each open chat's live session (deduplicated by `effective_session_key`),
  with the value it reads under that chat's `slot_switch_session_lock`, so a flip
  and a flip back while a turn holds the lock send no stale value, to a session
  that is a dashboard chat's Kiro
  Agent session holding its runtime lease (`runtime_ownership.holds_runtime_lease`)
  on a runtime the lease table counts live (`leases_on_runtime`) and an engine at
  the minimum, whose agent list
  was sent the tool names (`chat.takes_workflow_switch`) and whose record differs
  from the switch; `on` also needs `workflow_sink.routes_runs`. KAS applies a set on
  an idle session at once and holds a set that arrives during a turn to that turn's
  end, a stopped turn included: the running turn keeps its tools and message 0 and
  can still start a run, and the next user, channel or background job turn runs
  with the new value. Each change costs one cold prompt-cache start; switching back
  reuses the earlier message 0. On KAS's answer the record follows
  (`note_workflow_chat` for on, `note_switchable_chat` for off), except an `on` taken
  while the chat's turn holds the session (`SessionManager.is_busy`): that turn has no
  workflow tool, so the record stays off and unsettled until the next turn's own set, and
  the turn can still start a workflow of Kiro Crew's own. A call that fails
  is logged with the chat's key and changes no record; the chat's next turn sends it
  again before its claim whenever the record and the switch disagree (row 4 of "On
  the live session before the claim", below), and when that fails too the turn runs
  with the old value and the log says so. A failed call also marks the session
  unsettled (`chat.note_unsettled_switch`), because KAS may have applied a set whose
  answer did not come in time: an unsettled session is sent the switch at the next
  flip or turn even where its record agrees, until a start, a load or an answered
  set records it again, and a second call that gets no answer logs that the turn's
  value is not known. Nothing is shown in the chat. A chat with
  no running process gets no call, only its next load's stated value (above). No
  sub-agent's or step's session is sent the option.
- Runs already going when the switch goes off continue: their notices still reach
  the chat, the router refuses their steps' requests while it is off, and the
  person's Stop and reads stay open while Pause, Resume and Retry answer the held-run
  409 (`handlers/kas_workflows._refusal`). The chat's model loses the tools that
  inspect, update or message them at its next turn.
- On every other harness the session request is the one it would be without
  workflows (harness-parity H13, [harness-parity.md](harness-parity.md)).

## Use workflows, per chat

KAS offers a session started with the surface on a `workflowLaunch` select, which
says how readily the model hands work to a run: `when-asked` (a new session's
value), `large-tasks` or `delegate-all`. A session in a mode the workflows gate
leaves out, a step session and one saved before the option existed are offered
none. KAS applies a change from the session's next prompt and saves it with the
session, so a `session/load` restores it. `launch_setting.py` owns the option for
dashboard chats; Kiro Crew sends nothing for it in `session/new` or `session/load`.

- The chat's value is the option as its live session reports it in the
  `configOptions` the session keeps (`offered_option`, matched by id or by a
  `category` of that name): the `session/new` and `session/load` answers, the
  `session/set_config_option` answer and the agent's `config_option_update`
  notifications, each for that session only. `GET .../selection-capabilities`
  carries it as `workflow_launch` `{value, options: [{value, name}]}` only while
  the chat offers it (`capability`, positive on `ACP_BACKENDS_NATIVE_WORKFLOWS`).
  A dashboard chat with no session yet offers it while `chat_workflows_enabled()`
  holds, at the value its first session will be set to, over the three known
  values without names, since only a live session knows the agent's. A chat whose
  saved session is not loaded (`resumes_saved_session`) keeps that session's own value,
  not the one new chats start on: with no pick of its own its `value` is `""`, unknown
  until the session is loaded, once anyone has picked at all.
- `POST /api/chat/slots/{slot}/workflow-launch` `{value}`
  (`dashboard/handlers/chat_workflow_launch.py`) is the dashboard owner's alone
  (an app token, or an agent's internal credential, gets 403). It takes the
  session switches' locks (`slot_effort._write_session_switch`) and refuses, with
  nothing changed, a value the chat does not offer (400 `invalid_value`), a chat
  that offers no option (409 `workflow_launch_not_offered`) and a turn in flight
  or another holder of the session's turn lease (409 `turn_in_flight`). A live
  session is written with `session/set_config_option {sessionId, configId, value}`
  through the session's generic `set_config_option`, and the answer is the agent's
  read-back; a refusal answers 502 `workflow_launch_refused` and the chat keeps its
  value. A write that gets no reply (a timeout, a dead process) answers 502
  `workflow_launch_unconfirmed`, whose text says that the chat's value could not be
  confirmed, since Kiro Agent may have taken it; nothing is kept or remembered. A chat
  with no session running keeps the pick for its next session, with no await between
  looking the session up and keeping it; a session a background start registers during
  the reads before that is written to like any live one. When the file write fails after
  either, the answer is still that 200, with `not_saved: true` beside it: the chat keeps
  the pick, as it keeps its model, and new chats start on the earlier value.
- Only the person's pick is kept, by that route alone, and in two places. A value the
  agent reports or restores is written to neither.
  - The chat's own pick is a setting of its slot (`_ChatSlot.workflow_launch`), saved on
    the chat's metadata line and restored with it as the model is, so it has no cap of
    its own and outlives a gateway restart. The line is agent-writable: a restore takes
    only a value id (`valid_value`), and the value says no more than how readily the
    model starts runs. A live pick is kept only when the agent's read-back is the picked
    value.
  - The value new chats start on is `workflow_launch_pick.json` in the data home's
    `pinned-order` directory, which only the gateway reads and writes and the sandbox
    masks (`sandbox_leaves`), so an agent cannot rewrite it. Each pick takes its place
    as it arrives (`accept_pick`), and `remember_pick` writes the file under
    `_PICK_LOCK`, skipping a pick that arrived before the one the file holds. So the
    last pick made is the one kept, also when an earlier one waited longer for its
    chat's session.
- The value new chats start on is one file per gateway, not per person: on a
  shared crew every teammate who passes the owner gate writes it, so the last pick
  made by anyone is where every person's next new chat starts. Per-person storage
  is not built.
- Every new session of a dashboard chat started with the surface on
  (`runtime_session_create._finish_create_session`, while the session is still
  unclaimed) runs `apply_pick`: when the session offers the option and the chat's
  own pick, else the remembered one, is an offered value other than the session's,
  it is sent, so the first prompt waits for it. A refusal is logged and the session
  keeps the agent's value, which the dashboard then reads. A `session/load`
  (`runtime_session_load.load_session`) runs it for the chat's own pick alone, which
  may be newer than the value the session was saved with; a chat with none keeps the
  restored value. A late start adopted by the start collector applies nothing. The start
  reads the chat's own pick through the reader the dashboard installs at boot
  (`install_own_picks`).
- A session the switch turned workflows on in offers the option only from then on, or from
  the end of the turn it was in, at KAS's default. So `chat_switch` runs `apply_pick` for
  the chat's own pick after the switch's call and before each of the chat's turns
  (`_put_own_pick`); it sends nothing while the two agree.
- A pick made while a background start brings the chat's session up is part of what that
  start checks when it ends (`eager_spawn._slot_binding`), as a model or effort pick is:
  the session read the older pick, so it is removed, and the chat's next start takes
  the new one.

## The router

`router.get_router()` creates the one router on first use, such as a Kiro Agent chat
turn with the switch on, a workflow route or a runtime's first workflow notification. It holds the mirror and, in memory, which process
drives each run and each step session, which chat each parent ACP session belongs
to, each chat's approval-mode reader, `(agent, app, session key)` reader, turn reader,
card turn reader, unattended reader, job wake reader, session binding and session provider
(all from `note_chat_session`, which every caller must
give the `(agent, app, session key)` reader), whose work each run does (`RunOrigin`, step 8
of "A step's request"), the held approvals and questions, and two counters every
surface reads as its change key: `revision` (moved on every change a surface would
render; each move calls `DashboardHooks.changed`, which must return at once) and
`recipes_revision` (moved on `recipes_changed`).

Every run has a visible parent, the chat it belongs to:

- **Launch.** `launch_request` checks a launch against its bounds (the source
  against `MAX_DEFINITION_BYTES`, each field against `_MAX_LAUNCH_FIELD_CHARS`, the inputs
  against `MAX_LAUNCH_INPUTS`) and returns a `WorkflowLaunch`, or refuses with a
  `KasWorkflowError` whose text is safe to show. `start_in_session` sends
  `_kiro/workflow/new` and `invoke` for it on the chat's own process, naming the
  chat's ACP session as `parentSessionId`. The router stores no launch and writes
  no marker message, and no model prompt is sent for the launch. The dashboard's
  launch route calls both at once on the chat's live session, beside a turn the
  chat may be running; a chat with no session gets one the route claims itself,
  the way a turn does. It refuses with a 409 when Pause all holds the chat, no
  session comes up or the session is not on Kiro Agent, and writes the chat one
  Started row once the run starts ("The dashboard", below). Nothing waits in the
  chat's queue and nothing is kept for later.
  Before `new` goes out, the route marks the chat's session as holding engine state
  (`kas_record_retirement.mark_holds_engine_state`), so a reset, close or delete of
  a chat where nobody typed, or a gateway stop, keeps the record of the run's parent.
- **Adoption.** A run the chat's model starts with `run_workflow` belongs to that
  chat through its `parentSessionId`, like a launched one: the turn named the
  chat's session before the model could start the run ("Which chat a run belongs
  to", below). A run's parent is fixed once known.
- **A run a Dashboard card's turn starts.** Kiro Agent asks no permission for
  `run_workflow`, so a card's turn can start a run. A run first seen while a
  Dashboard card's turn runs on its chat's session (`card_send.page_turn_running`,
  read through the reader the turn hands `note_chat_session`) is stopped at once
  with the Stop button's cancel (`router_gate._stop_card_run`), and every request
  of its steps, a question included, is refused unasked. Its end writes one row in
  place of the plain stopped row, of type `card_turn_stopped`: "Workflow {name} was
  stopped because a Dashboard card or an app started it. To run it yourself,
  ask for it in this chat." The chat never
  folds that row with the turn's steps (`TurnBlock.tsx`, `isAlwaysVisible`). Kiro Agent
  starts the run's first step before the router reads its `run_start`, so a step's
  call that needs no permission request can run before the stop lands, as the
  card's own turn can make such a call. The record is in memory, as a run's origin
  is: a run recovered after a gateway restart has none.
  A run is also kept as a card's when the chat's session reports a completed
  `run_workflow` call naming it while a card's turn runs
  (`router_gate._note_card_run_call`), unless the mirror holds that run under
  another session, which leaves another chat's run alone. Kiro Agent sends that frame before
  `run_start`, so a runs list read in between, the card's turn ending before
  `run_start` is read, or a mirror full of live runs does not hide the run; its
  stop is sent once a notification routes it (`router_gate._send_card_stop`). A run
  with neither sighting, such as a person's run Kiro Agent resumes during a card's
  turn, is not stopped.
  The router also decides once per turn of the chat's session whether it is a
  card's, at the turn's first frame (`router_gate._note_turn_boundary`), and every
  frame up to its `turn_end` is that turn's: a prompt's turn by the card mark when
  Kiro Agent reports the prompt stored (`user_message_id_assigned`), a turn Kiro
  Agent starts on its own (`turn_start` with no prompt) by whether a card run's end
  or waking note was read for the session since its last boundary
  (`router_gate._note_card_wake`) or an observe turn for one is pending. A call or
  first sight read in a card's turn stops its run as the card mark does, so a Stop
  that ends the card's turn after its prompt-stored report was read and before the
  call's frames are, or the turn Kiro Agent wakes for a stopped card run's end
  starting a run at once, still stops it. A Stop that ends the card's turn before
  the router reads that report leaves the turn a person's.
  Replayed boundaries decide nothing. The two records are in memory, bounded like
  the run routes, and leave with the chat's session.
  A call whose `toolCallId` is over `asks.MAX_ID_CHARS` keeps no record, as a call
  with no id does.
  A call whose first frame (`tool_call`) was read
  while no card's turn ran, and no observe turn for a card run's end was pending
  on its session (`router_gate._card_end_unread`), stays that turn's: its run is
  not stopped when the
  call's completion or the run's `run_start` is read during a later card's turn.
  A call whose first frame is itself read during a card's turn is taken for that
  turn's, which a person's call can be when a Stop's cancel goes unanswered past
  its grace: the person's turn then ends while Kiro Agent goes on
  (`session_handle_dispatch`). The observe turn for a card run's end is a card's
  turn (`router.observe_from_card`; the dashboard's starter runs it with the card
  mark): its calls get no approval the card's own turn would not, and a run its
  model starts is stopped the same way. Its row carries the card mark
  (`card_send.CARD_ORIGIN_META_KEY`), so a person's Continue after it is a card's
  turn too.
  The observe turn for a waking note of a card run's step is a card's turn as well.
  A card run's end or note that arrives while the chat runs a turn gets no observe
  turn: Kiro Agent folds it into that turn, which keeps its own origin.
  Once the machine's owner presses Run again, Retry or Resume on a run stopped as a
  card's, it is no longer one (`router_gate._note_directed`): its origin is `OUTSIDE`, so
  each call of its steps waits for a person, and its next end writes the plain row. The
  same press by anyone else keeps every request of its steps refused, with no second stop
  sent, and its next end is read by a card's turn as well.
  A local app grant's turn holds the same mark as a Dashboard card's
  (`chat_runner`'s card mark), so a run it starts is stopped with the same row.
  An untrusted sender's turn (`session_deliver.Origin.untrusted`: a chat app message from
  someone not on the list, a server's event, a program's webhook) holds that mark too, with
  `_outside_sender`, and its run is not stopped: it is `OUTSIDE` ("A step's request", below),
  so each call waits for a person. The queue, a retry, the turn that passes a late approval
  on (`approval_opener.OpenerMarks`), Continue and Regenerate keep `_outside_sender` in memory
  only, the last two by the id of the row that opened the turn (`card_send.note_sender_row`):
  after a gateway restart or an edit of the waiting message, its turn's run is stopped
  as a card's. One card's words in a batch, or in the request a Continue carries on, make
  the whole turn a card's.
- **Observe.** When a run ends, KAS wakes its parent with a model turn no client
  prompted. On a terminal `run_complete`, or a step's `info`, `warning` or `error`
  note to its parent (`wire.WAKING_NOTE_SEVERITIES`), the router sends the chat an
  observe marker (`[Workflow ... <status>] ... (observe <token>)`, once per run end,
  at most 32 pending). Its turn sends nothing and reads the engine's turn through
  the chat-turn pipeline (`AcpSessionHandle.observe_turn`,
  `AcpSessionProvider.stream_observe`), so the reply shows and its approvals follow
  the chat's mode. The observed turn ends on the engine's own `turn_end` after its
  `turn_start`, or with a synthetic `end_turn` when neither a `turn_start` nor a
  permission request arrives within 20 s. `observe_from_turn` refuses a token that
  is spent, foreign or expired, and a chat whose claimed session is not the one KAS
  woke or was started afresh for this turn. The observe turn inherits the origin
  the router kept for its run (step 8 of "A step's request"): the token carries it
  (`prepare_observe`'s `origin`, `observe_from_channel`, read before the token
  is spent), and for a run that is not the chat's own, one with no kept origin included,
  the turn carries the slot's `_turn_run_from_channel` mark, so neither its own
  calls nor the steps of a run its model starts take the `gateway --approval yolo`
  grant. The end of a run no mode answers for (`RunOrigin.OUTSIDE`) also counts as that
  someone's text steered into the turn (`_turn_foreign_steered`), so a run the turn's model
  starts is theirs too. Only the grant's reach (`yolo_reaches`), the origin reader of a run the
  turn's model starts, `grant_answers` (`grant_answering`, `override_answered_by`,
  `yolo_would_answer`), `deny_override.spawned_child_follows_chat_mode` and
  the YOLO sweep's override check (`slot_approval._sweep_pending_approvals`)
  read that mark: on that
  turn neither a live YOLO nor the chat's Trust answers a deny-rules
  override or a confirm-only MCP ask, which wait for the owner's click, and a
  sub-agent it spawns or steers follows no mode past a deny rule; one an earlier turn
  spawned keeps its pass. Setting the mark also sets the chat's `_wake_card_wrote`, so
  the wakes of its background jobs take neither mode until none of them is left
  (`background_tasks.wake_withholds_grants`, `end_outside_mark`), and `_others_wrote`, read only under the
  Shared Crew preview. Nothing
  else about the turn changes (a quiet end, a directive's producer, the guide
  routes, the offer of the deny-rules override and approve-for-me's owner check
  read the channel marks of a channel message or steer only). The turn's start and end
  clear it. A chat whose turn runs when the run ends gets no observe turn: Kiro
  Agent folds the end into that turn, so the observe turn starter
  (`handlers/kas_workflows.observe_turn_starter`, `_mark_running_turn`) gives the
  running turn the same marks before the token is
  dropped. A chat that Pause all holds or a send has reserved, with no turn
  running, gets the two chat marks too, since Kiro Agent's own turn reads the end
  in its session. A step's note from a run that is not the chat's own, one with no kept
  origin included, that queues no observe turn (a `success`
  note, or no turn starter) sets the open chat's `_others_wrote` and
  `_wake_foreign_wrote` (`DashboardHooks.mark_others_wrote`), since its row is
  all that carries it; both are read only under the Shared Crew preview, and the note
  leaves `_wake_card_wrote` as it was. A run a dashboard turn
  or the launch route started leaves the turn as it was. A
  first claim of a session whose process
  drives a run under it (`KasWorkflowRouter.drives_a_run_under`) is not started
  afresh: the launch route starts a run on a chat's session without its first claim, so
  the observe turn reads that session, and as a turn that sends no prompt it leaves
  the session-start context (the history replay, the member's reinjection) to the
  chat's next turn. It runs the session's agentSpawn hooks, as a first claim does,
  and the chat's next prompt sends their kept output once: on a fresh session by
  the session's `agent_spawn_context_owed` mark, which stays set until the provider
  keeps a prompt that sent it, and on a resumed one by the reinjection its claim
  sets. A reconnect marker, or an observe turn refused on a new session, ends before
  the hooks would run, as a refused slash command does, so that session runs none.
  Every observe turn leaves that turn what a turn tells the model
  once, too: how a change card ended, an Undo of a Bot's change to itself, the
  memories sent into a Bot, and the work a person's message interrupted.
- **Rows in the chat.** Each run end and each step note to the parent writes one
  `notice` row in the chat (`DashboardHooks.append_marker`), and each held ask
  posts one critical bell note (`DashboardHooks.notify`) that is marked read once
  the ask is gone. A linked channel thread echoes the reconnect and observe
  markers, any launch row (`Start workflow ... (launch <token>)`) a transcript
  still holds, and the notice rows as plain English lines
  (`workflow_markers.mirror_line`, `workflow_markers.event_line`), never with the
  token or the working directory.

### A step's request

The router answers a claimed step request in this order. Where it would judge or
hold one (step 6, and a question at steps 2 and 5), it first refuses every request
of a run a Dashboard card's turn started (`CARD_RUN_REFUSAL`) and every request
while the switch is off, read off the loop each time (`SWITCHED_OFF_REFUSAL`,
"Kiro Workflows is turned off" in the security log), a question with the
no-answer reply (`router_gate._run_refusal`).

1. A request id over 256 characters is refused at once.
2. A `_kiro/userInput` question is held for a person; with no run owning the step
   it is answered with the no-answer reply.
3. A request on a step no mirrored run owns is rejected.
4. A command the request names (`policy.resolve_step_command`) is screened by
   `policy.deny_reason`: the effective deny set (Settings > Security opt-outs
   honoured, governance pins re-added, the rules the mode that answers the step
   passes left out: `answering_mode.Answer.waivers`, step 6), the sensitive-path check and the
   exfiltration audit, as the cron `command` field is screened. A match is
   rejected and never shown as a card.
5. A request with no option is rejected. A question on KAS's legacy permission
   bridge is held.
6. `router_gate` builds one identity event the way a chat turn builds it for the
   same engine: the step's `tool_call` frames, seen before its request, are parsed
   by the chat path's own parser into `StepToolCalls` caches, and the request is
   built into an event by the chat path's own builder. A request with no trusted
   identity is refused. The event then meets the chat turn's checks: the tool-name
   check its gate and every approving rung run (`chat_utils._validate_tool_name`: a
   title that cleans to nothing, or an unnamed non-shell call's title over the cap,
   is refused), the title and tool-input screen (`llm_helpers_parts.tool_approval.tool_input_screen`, which
   `policy.step_input_denial` shares with the chat path), the tool gate
   (`HookManager.on_tool_call`), the PreToolUse hooks and a moved Bot's held rules
   (`policy.step_gate`), all under the session key the chat's turns run on
   (`dashboard:<slot>`, or a linked channel's own key), and with the limits of the
   chat agent's file that only Kiro Crew's gate applies, stamped by the chat's own
   session as on its turn's requests (`kas_step_identity.with_chat_session_rules`). The tool gate and the held rules judge the call as the
   chat's turn would and, when a profile is bound to the step's agent, again as
   that agent ("The step gate's inputs", below). The PreToolUse hooks are the ones a Kiro Agent turn of the
   step's agent fires on the chat's session, built and fired by one function,
   `agent_sdk.turn_pre_tool_block.turn_pre_tool_block`: the Hooks page's saved
   hooks, the user's `~/.kiro/hooks` files and the step agent's own spec hooks
   (none for Kiro Agent's own agents; the agent file's when the step runs the
   chat's agent or another Kiro Crew agent; a folder agent's after Turn on), with
   the call's own arguments and the step's ACP session as the spec hooks'
   session. When the step runs another agent than the chat's, the chat agent's own
   spec hooks join the same fire (the agent the chat's Kiro Agent session runs,
   `kas_projected_agent`, else the chat's agent; `policy._chat_hooks_agent`), so
   either agent's block refuses, as the gate and the held rules judge the call as
   both. Each hook runs once: the Hooks page's hooks fire from their own list, and
   a chat agent's hook whose event, command and matcher the step agent's set
   already holds is left out, so the user's files and a hook both agent files name
   run once. A turned-on folder's own `.kiro/hooks` files are part of each agent's
   spec hooks, as on the chat's own turn, and run once too. A chat
   agent whose spec cannot be read refuses the step, as it refuses the chat's own
   calls. A step whose plan names the chat's agent by the id Kiro Agent registered
   it under (`<id>-crewmate` for a reserved id) meets that agent's hooks this way. The step's agent is the one the run's plan names
   (`RunMirror.step_agent`), and the chat's session is the provider its latest
   turn named (`note_chat_session`); before any turn named one, only the Hooks
   page's hooks fire. A step whose plan names no agent is refused, and so is one
   whose hooks cannot be read. A refusal is rejected; a held rule keeps the request for a
   person unless the chat's YOLO answers it or, under Trust, the owner already allowed
   that limit in the chat's session (a person's allow on the step's card is such a yes
   when the card said so: drawn under Trust, each allow it offers names the limits in
   `grant.sessionLimits`, and `once` reads `session`);
   and so does, under the chat's Trust, a cloud command that cannot be undone
   (`security.soft_confirm`) of a CLI and service the owner has not allowed in the chat's
   session: `aws ec2` once, then `aws s3` once. The chat's own turn and its steps read and
   write one record of those yeses (`dashboard.session_approvals`), and the step's card names
   the services (`aws ec2`) in `grant.sessionServices`. The record is in memory. A
   planned restart keeps it
   ([2026-12-28](../../decisions/2026-12-28-a-planned-restart-keeps-a-sessions-yeses.md)),
   and after any other gateway restart the first such command asks again. A yes also answers the parallel steps
   that wait on nothing but what it covers (`recheck_pending`'s `covered`). A run
   reads and adds to the session's record only where the chat's Trust answers for it
   (`router_gate._answer`): the chat's own runs, those a monitor's or loop's wake started
   included. Any other run whose ordinary calls that Trust answers (a listed channel
   sender's, whose own turn may not use the session's yeses either; one read again after a
   gateway restart, whose start no record names; a run in an attended app's chat or in one
   a teammate may steer) keeps a record of its own (`router_gate._yes_record`): it asks
   once per CLI and service for that run, the card names them in `grant.runServices` with
   the scope `run` in place of `once`, and the session's record stays as it was. That
   record goes when the run's origin is noted again. YOLO asks nothing here, and neither
   does an app's chat no person has opened (`slot.unattended`), whose own turn does not ask
   (`router_gate._asks_cloud`).
   In every other mode the step's own request is the question. In each mode its card says
   that the command cannot be undone (`irreversible` of the approval,
   `policy.StepGate.irreversible`) and offers no "always"; the route takes one (step 7)
   from a client that sends it. The audit row is written at admission in every case.
   Held too is a call no rule may approve
   (`person_ask`, as the chat turn asks it: an organization's `ask` on a Kiro Agent web
   term, and in a chat on neither Trust nor YOLO a first use of the AWS access tool). An
   app's chat has no mode here, nor has a chat a teammate may steer
   (`deny_override.others_may_steer`), nor any chat for a run that is not its own (step 8;
   `router_gate._answer`, which hands the gate the
   chat's `answering_mode.Answer`): its steps meet every deny rule, held rule and first
   AWS use, and step 8 still decides an ordinary call. Under Trust a deny rule the owner
   set to ask only below Trust, or allowed in the chat's session, passes; any other
   refuses the step with no card. A mode passes a deny rule only for a shell command whose
   bytes the transport delivered unredacted (`deny_override.call_may_override`), as on every
   surface: a rule that matches another tool's call refuses it in every mode. A plan handoff (`_meta.kiro.toolId` `update_workflow`, no command) that
   passes these checks is held for a person whatever the chat's mode.
7. A person's earlier "Always" in this step session (`_step_grant_key`, at most 64
   per step and 512 step sessions) allows it once.
8. The chat's approval mode decides the rest: Trust (or a process-wide override)
   allows, Trust reads allows only a read-only shell command that runs no git, and
   Normal holds. An unknown chat or an unreadable mode holds. One reading of the mode
   decides the whole request: what step 6 lets it answer, whether step 7's grant applies
   and this step's approval. When the mode moved while the PreToolUse hooks ran, either
   way, the request is judged again under the new one and its hooks do not fire a second
   time; a mode that moves at each of `MAX_MODE_READS` readings approves nothing and a
   person is asked (`router_gate._step_refusal`). What the mode answers depends
   on whose work the run does (`router_base.RunOrigin`), which the router keeps for the
   run's whole life:

   | Whose | Which runs | An ordinary call | A deny rule, a held limit, a first AWS use |
   |---|---|---|---|
   | `CHAT` | one the launch route started for the machine's owner, one the chat's model started on a turn that follows the chat's mode (a Shared Crew teammate's in a session included, while they are admitted), one an app's chat started on its own turn | the chat's mode | the chat's mode, in no app's chat (step 6) |
   | `CHANNEL` | one a channel message's turn started, or a turn such a message was steered into; one on a turn with no named author (a listed sender's, a cron delivery while the Shared Crew preview is on); one first seen while no turn runs; one with no record (read first from Kiro Agent: a reattach, boot recovery, a list) | the chat's Trust and a YOLO turned on in Settings; never the `gateway --approval yolo` grant or the chat's own YOLO | none |
   | `OUTSIDE` | one a Dashboard card's, an untrusted channel sender's, an app's, a teammate's in a Bot's chat, or a revoked teammate's turn started, a job's wake one of those may stand behind, or a turn that took such text later (`kas_step_mode._turn_works_for_another`); a card's run is stopped too ("A run a Dashboard card's turn starts", above); one the launch route started for a teammate; one a teammate directs | none: each call waits for a person | none |

   The router reads it from the turn that runs when the run's first notification arrives
   (`_kas_turn_channel_reader`, `router_gate._note_first_sight`), or when the first frame of
   that turn's `run_workflow` call does, if it was read (`_note_card_run_call`).
   A job's wake that takes no Trust or YOLO (`background_tasks.wake_withholds_grants`) is
   also read off the chat's KAS session (`_kas_turn_job_wake_reader`): it runs from the
   `turn_start` the job store took as a job's wake (`kas_background_jobs.observe_frame`) to
   Kiro Agent's `turn_end` (`BackgroundTaskStore.in_wake_turn`), so a run it starts before
   the chat's turn marks the wake, or after a Stop ended that turn, is `OUTSIDE` too.
   The record is in memory; past `MAX_ROUTED_RUNS` records, only those of runs the mirror no
   longer holds are dropped, oldest first, so a live run keeps its own. A chat's own run was judged
   then, so the turn that runs when a step asks changes nothing
   (`answering_mode.chat_mode`'s *granted*); a channel's run takes what a channel's turn
   takes when it asks (`yolo_reaches`, [cli.md](cli.md)). The turn that reads a
   run's end inherits the run's origin ("Observe", above), so a run its model
   starts there is recorded as the ended run was. A `CHAT` or `CHANNEL` run whose turn ran
   a Shared Crew teammate's words when the run was first seen (the sender, or one who had steered
   it) is kept with them (`router_base.HeldOrigin`): each read of its origin asks whether
   they are all still admitted, and the first that finds one revoked makes the run
   `OUTSIDE` for good, a later invite included (`router_gate._run_origin`,
   `_note_outside`), so the next step waits for a person.
   The turn that reads such a run's end, an observe turn or the turn Kiro Agent folds
   the end into (`_mark_running_turn`), takes them as its contributors
   (`observe_senders`), checked at each of its calls. An auto-approval
   selects the request's allow-once option only and is written to the security event
   log first; a write that fails holds the request instead. One under Trust reads, and
   a step's own "Always", also pass the name-grant check, as the chat turn's two tiers
   that approve a command for the program it names do. Trust and YOLO approve any
   program (`bash -c`, `python3 -c`, `env`), so neither runs it, as on a chat turn.
9. A held request waits on a card, at most 64 at once; past that it is rejected. A
   command the router cannot read is held too, and no mode answers it.

A request of a Shared Crew teammate's, or one through a relayed remote-crew pane, that says what a run does next (a step reply, a
question's answer, resume, `retry`, `restart`, `grant`, ending a step) makes the run
`OUTSIDE` from then on and drops each "Always" given in its steps
(`router_gate._note_outside`), once the router's own checks pass and before Kiro Agent gets
the frame. The routes ask `deny_override.steer_keeps_following`, as the sub-agent routes do.
A pause, a stop, a delete, a dismissed question, a model change and a reconnect say nothing
of it. A relayed pane's allow covers the one call, whatever the card says of the session.

A person's allow meets every admission check again before it is sent, so a rule
added while the step waited still refuses it. "Always" on a tool is sent to KAS as
allow-once and recorded as the step grant above, so no rule persists in KAS that
would skip Kiro Crew's screen. On a plan the option the person chose is sent to KAS
unchanged and with no `_meta.kiro.consent` scope, so KAS saves an "Always allow"
as a session rule on the step session, which ends with the step. When a chat's mode
changes, `recheck_pending` judges its held tool approvals again, and one a rule now
refuses is rejected. It approves a held step only where the change approves the
chat's own held calls: the mode set to Trust or YOLO (`apply_approval_mode`'s sweep,
for the chats that sweep reaches), with the step's chat now reading Trust. A change
to Trust reads, and a Trust, Trust reads or YOLO press on one of the chat's
permission requests, answer that one request and leave a held step waiting, as they
leave the chat's own. A request a held rule or the question before a cloud command covers,
or a first AWS use, is judged in the
chat's mode as it is now, so it is approved when that mode answers it. Plans, unreadable
commands and requests a person is answering are left alone, and with the switch off every
request keeps waiting.

`router_answers` keeps one claim per request from the moment the reader reads it.
Every answer is written through that claim with a check that runs under the
runtime's stdin write lock, so a request is written at most once. A person's answer
is logged before its send; when its frame is never written (refused at the write, the
claim withdrawn, the session gone) a second row on the same request id says
`not_delivered`, and a frame the pipe took whose drain then failed counts as answered,
is never sent again, and gets a `delivery_unconfirmed` row
(`router_answers._audit_delivery`). A Stop marks its
step stopped before its `session/cancel` is queued: every open claim of that step is
answered `cancelled` (one security log row each) and no allow is written for it
later, including a request read after the Stop.
A re-drive sent over the Stop (resume, `retry`, `restart`, `grant`, a reply) ends it
at its successful answer in frame order: a request read after that answer, the
resumed turn's first, is presented, one read before it stays withdrawn, an error
answer ends nothing, and a newer Stop stays.

An ask Kiro Agent ends itself is withdrawn the same way, at one frame: the
`turn_end` (a `session_info_update` whose `_meta.kiro.kind` is `turn_end`) that
Kiro Agent sends on a step session whenever the step's turn stops, at the step's
end and when a pause, a Stop or a failure cuts the turn. A step asks only from
inside its turn, so every ask of that session from that process goes then, a tool
approval, a plan handoff or a question, held or still being admitted
(`router_answers._end_turn_asks`); a `turn_end` that a `session/load` replays
(`_meta.kiro.replay`) ends nothing. Its card leaves every surface at once; its
`cancelled` answer follows with its security log row. The one ask Kiro Agent makes
outside a turn is a plan approval it asks again after an agent restart
(`router_recovery._reask_plans`): when the person stops that run instead of
answering, its card stays until the person answers it, and Kiro Agent ignores that
answer.

What the screen reaches: KAS already evaluates every step call against the policy
of the chat that launched the run as well as the step's own, which carries the
`permissions` block Kiro Crew projects into the chat's agent. The router's screen is
a second gate on the requests KAS sends. A call KAS allows by its own policy (a
workspace read, a read-only shell command, a rule in the operator's KAS permission
files) never becomes a request, so neither `policy.deny_reason` nor the tool gate
sees it. A chat's own calls have the same limit.

#### The step gate's inputs

The chat turn judges a call with two `HookManager.on_tool_call` calls on
`run_in_tool_gate_pool` (the first judgement, and the second one of an overridden
deny, once per rule passed) and one `mate_held_rules.held_for` call, all in
`dashboard/chat_turn/tool_approval.py`. Each input they pass, and what
`policy.step_gate` passes for it:

| Input | Chat turn | Step gate |
|---|---|---|
| The gate call | on the tool-gate pool; a full queue refuses unjudged (`hook_gate_busy`) | `permission_floor.refusal_for` on its own thread, with a gate built from the same config; one that cannot be built or consulted refuses |
| Title, `hook_gate_kwargs(event)`, `session_key` | the call's, under the turn's key (`effective_session_key(slot)`: `dashboard:<slot>`, or a linked channel's own key) | the same, under the same key, from the reader the chat's turn gave `note_chat_session`, read when the step asks; the slot name keys only the router's own maps |
| The agent file's limits only Kiro Crew's gate applies (`spec_shell_allowlist`, `spec_shell_readonly`, `spec_write_allowlist`, `spec_write_cwd`, `spec_unjudged_denies`, `spec_parent_limits`, `spec_denied_grant`) and the agent's grants | stamped by the chat's session handle on every request of its agent (`_build_permission_event`) | the same stamps by the handle's own stamping functions (`session_handle_permissions.stamp_session_agent_rules`), from the chat's session the router holds (`note_chat_session`'s provider), on a copy of the step's event before each judgement, so a re-check reads the session as it is then (`kas_step_identity.with_chat_session_rules`); the grants are inert, since the step gate acts on a deny only. With no chat session recorded nothing is stamped, as the step's hooks then read none |
| `agent`, `app` | the chat's agent alias and app (`slot.agent`, `slot._app`) | the same, from the reader the chat's turn gave `note_chat_session`; then, only when a profile is bound to the step's agent itself, that agent with no app |
| `resolved_agent`, `trust_reads`, `pre_tool_hooks_fire` | the agent that served the turn, the chat's Reads mode, true | none: each only lets the gate grant (the owner app of a first-party MCP grant, the read-only tier, a grant a hook held) and never refuses; a step is auto-approved only by the router's own Trust and Trust reads rungs |
| `deny_waivers` | the keys a person overrode for the session, then those an override passes | the keys the chat's mode passes, else none; none for a run that is not the chat's own, nor for a call no override may reach (step 6): a step is never offered the override card |
| `unattended_turn` | only on a monitor wake | always: a governance check that cannot be evaluated refuses |
| `held_for` | the turn's key and `agent=slot.agent` | the chat's session key with the chat's agent, then, only when a profile is bound to the step's agent, with that agent; held when either holds, unless the chat's YOLO answers it, which it never does for a run that is not the chat's own |
| `_operator_confirms_call` | read by the own-child verbs rung and approve-for-me only | not read: a step has neither rung, and the gate's own confirm match only withholds grants |
| The tool-name check (`chat_utils._validate_tool_name`) | on the gate's path before a person is asked, on every approving rung and on a person's allow | the same function in the input screen (`policy.step_input_denial`), at admission and before the mode sweep's or a person's allow |
| The PreToolUse hooks | the chat agent's spec hooks, the Hooks page's hooks and the user's `~/.kiro/hooks` files, once | the step agent's spec hooks and, when the step runs another agent, the chat agent's in the same fire; the Hooks page's hooks, the user's files and a hook both agent files name once (step 6) |
| A turned-on folder's own `.kiro/hooks` files | in the same fire once the folder is turned on; one that cannot be read refuses the call, naming the file | the same files from the chat's checkout, in each agent's spec hooks, once (step 6); one that cannot be read refuses the step, whose reason names the agent spec, not the file |

The gate judges first with the chat's agent and app, exactly as its turn passes
them, so a step gets the verdict its chat's own call gets. If that allows and a
profile is bound to the step's agent (`RunMirror.step_agent`) itself, it judges
again with that agent and no app. Whether one is bound is
`governance_profiles.resolve_task_bound_profile`, which reads that agent's `task`
bind and nothing else, as `mcp_gateway/app_call.py` narrows a first resolution by
a second agent's own profile. Either refusal refuses the step, so a profile bound
to the chat's agent, the chat's app or the step's agent applies, and where the two
agents differ the stricter wins. A step's agent with no bind of its own is not
judged again: that judgement would fall to the session's surface profile, which
the chat's own resolution already read or outranked, so a chat whose app profile
is looser than its surface's would see its step refused where its own call is
allowed. A step run as the chat's own agent is judged once, as the chat, with or
without an app, even when that agent has a bind the chat's app outranks. Both
are counted consultations: `refusal_for` with `security_only=False` emits the
approval-decision counter, and on a governance deny the `governance_decision` row
with the agent it judged. A call of a step whose agent has its own profile is
therefore counted twice: an allowed one as two allows, one that profile refuses as
an allow and a deny. A deny-tier refusal comes from the first only, since that
tier reads no agent or app; its allow-side rows (`push_allowed`, `deny_exception`)
are written again by a second judgement, as by the transport floor's second look
at a chat turn's call. Whichever judgement refuses, the router writes one
`auto_rejected` row with the gate's reason before it sends the reject
(`KasWorkflowRouter._reject_unheld`). The held rules follow the same rule: the
chat's agent always, the step's agent only when a profile is bound to it, although
`held_for` finds a moved Bot's rules by the Bot's name, not by a profile bind.

A step whose chat the router holds no `(agent, app, session key)` reader for, or whose
reader raises or answers no session key, is refused: its governance check cannot be
evaluated. A request is claimed only while its chat has a mode reader, and the call
that gives one gives the identity reader too, so this happens only when the reader was dropped at its
bound (1,024 chats) before the request or a held one's re-check was judged.
Review keeps this table: a change to the chat turn's gate calls or its `held_for`
call updates the table in the same change. No test pins it, because a test may not
read the turn's source.

#### What else decides a step's approval

Beyond the gate, these inputs decide whether a chat turn's call is approved with no
person, and what the router does with each for a step:

| Input | Chat turn | Step |
|---|---|---|
| The mode-change sweep | approves held calls only when the mode is set to Trust or YOLO, for the chats that change reaches (`slot_approval._sweep_pending_approvals`) | approves the held steps of the same chats that now read Trust (`recheck_pending`); every change judges held steps again and rejects one a rule now refuses |
| A redacted tool input (`tool_input_redacted`) | no trusted-pattern grant | no "Always" grant: `_step_grant_key` answers none |
| `shell_loads_no_profile` | read by the name-grant check's Windows profile branch | never set on a step's event, so the check takes the stricter answer |
| A Dashboard card's turn | no rung approves | a run first seen during such a turn is stopped and every request of its steps is refused ("A run a Dashboard card's turn starts", above) |
| The batch write guard in `approve_tool` | refuses a write batched with an unfinished read (`batch_guard.screen_approval`) | not run: the router writes a step's answer itself |
| The approval record `approve_tool` writes (`ApprovalMint`) | written on the chat's approval | not written, so the AWS access tool, `@kirocrew-secrets/call_api_with_secret` and a Crew-owned Connection's tools refuse a step's allowed call |
| "Always" on a plan approval | answered through `approve_tool`, which sends the allow-once id (`once_for_always`) | the option the person chose is sent unchanged, so Kiro Agent keeps an "Always allow" rule on the step session until the step ends |
| A person's answer | the chat's approve route | `workflow.kas.approve` and `workflow.kas.question` (`handlers/kas_workflows.py`), refused by `_refusal` while `agent.kas_workflows` is off; an allow meets every admission check again |

### Questions

A step question reaches Kiro Crew as `_kiro/userInput`, which every Kiro Agent
handshake asks for (the `userInput` client capability), or on KAS's legacy
permission bridge, one `allow_once` option per answer and no reject option, which is
how `asks.is_question_request` tells it apart. A `_kiro/userInput` question carries
each option's title, description, `recommended` flag and sub-option toggles, and one
with no options is answered with free text. Either way a question waits for a person
in every approval mode: picking an answer is not an allow. A question nobody answers
is answered as `answered` with text saying so, since KAS reads any other reply as
"move on".

A question offering an answer the display redaction would change (a credential it
masks or a flagged URL, `security.refuses`) is not put to a person, as the chat's own
question path does not put it (`dashboard/chat_turn/elicitation_prompt.py`): what the
person picked would not be what goes back as their answer. It is read on each
option's title and sub-option titles on `_kiro/userInput` and each option's name on
the bridge (`asks.offers_a_tainted_answer`), answered "no answer" in its own shape
with one `tainted_value` row, and neither held nor announced. The question's text and
the descriptions are shown redacted. On the bridge an option whose label repeats an
earlier one is dropped, so each label the person can pick names one option.

A question whose step is stopped, or whose step's turn ends, while its switch read
runs is not held: its request was already answered cancelled.

### Reads and controls

A read that needs no parent (the recipe catalog, a project's run list, a run's
snapshot) goes to any live Kiro Agent process with a sink, or to a session-less query
process spawned for it (`kas_workflows_driver.spawn_query_runtime`). A run is never
`load`-ed or resumed on a process that does not drive it, because each KAS process
keeps its own run registry and two processes driving one run is the failure this
rule prevents. A finished run's step session may be loaded on any process for its
transcript (below); that `session/load` takes over no run.

- `runs(cwd)` lists one project with `_kiro/workflow/list`; a run an earlier list of
  that project returned and this one omits was deleted elsewhere and is dropped here,
  unless a process of this gateway still drives it.
- `chat_runs(slot)` asks KAS with `_kiro/workflow/list` scoped by `sessionId`, once
  for each of the chat's sessions (the current one and the earlier ones, at most
  `MAX_CHAT_SESSIONS_LISTED`, 9), together. KAS answers each with every run of that
  session's projects; the runs kept are those whose parent is one of the chat's
  sessions, plus the chat's runs the mirror already holds. A session KAS cannot
  find lists nothing. The newest 20 are returned, and a run whose step tree the
  mirror does not hold is read once with `_kiro/workflow/inspect`.
- `_run_project(workflow_id, runtime)` is a run's project as that process's
  `inspect` reports it (`state.workspacePath`), else the process's directory: where a
  step session is loaded to replay its transcript or to take a person's reply.
- `recipe_detail` reads step prompts only from a `.workflow.json` recipe KAS lists
  for the project right now, at most 512 KiB.
- The controls (`control` for pause, resume, stop and delete; `retry`, `restart`,
  `grant`, `cancel_step`, `reply_to_step`, `set_step_model`, `end_step`) run on the
  process that drives the run. A finished run is re-driven only on its chat's current
  process.
- `set_step_model(workflow_id, node_id, path, model=, effort=)` changes the model or
  the effort level of a running or parked step with `session/set_config_option` on
  the step's own session (`configId` `model`, then `effortLevel`), and answers the
  values now in force. Kiro Agent applies a value from the session's next prompt and
  a running turn keeps its own; a parked step takes it for the turn the person's
  reply starts, because Kiro Agent does not apply the step's own model again to a
  session it holds. Only a value the session's options list is sent (the step
  transcript's model reading, below): Kiro Agent takes any model id and then fails
  the step's next prompt on one it cannot serve, and ignores a level the model does
  not take. An empty effort picks the model's default level. A step with no reading
  yet, a finished step or run, and a run no process of this gateway drives are
  refused, with nothing sent.
- Every project directory a request names is confined first
  (`project_root.confine_project_dir`): it must sit under the home directory, the
  gateway's project directory (`KIROCREW_PROJECT_DIR`) or a recent project, checked
  on the normalized string and again after `realpath`. The check reads the
  recent-projects file and resolves every root, so it runs off the event loop.

### Step transcript

`step_transcripts.StepTranscripts` keeps each step session's conversation in memory,
folded from the `session/update` frames the step's Kiro Agent process already sends
(`router_gate._observe_step_update`, which reads only the frames of the process that
drives the step): prompts, replies and reasoning, each tool call with its input,
status and result, whether a turn is running, and the credits its turns report.
Kiro Agent sends no `user_message_chunk` for a prompt it was sent, so
`reply_to_step` adds the person's reply itself (`StepTranscripts.note_reply`): before
the prompt goes out, so the step's answer reads after it, and taken out again when
Kiro Agent refuses the prompt. A later replay of the step brings the same reply from
Kiro Agent's own history. When the reply's first prompt is refused because the
driving process no longer holds the step session, the router loads the session and
sends the reply again; that load replays the step's history, so the kept transcript
starts over before it and is complete once it answers. A step has one load at a
time, so a step chat read during that load waits for it instead of loading again. Kiro
Agent's own `send_message` (title "Send Message", no MCP server) reads as
`send_message`, the step's note to its parent; an MCP server's tool of that name
stays an ordinary row. A held permission request marks its call `waiting_approval`
until the next frame for it. A `node_start` naming a session no run in the mirror
knew opens a complete transcript; a session first seen any other way (a step resumed
after a restart, one the bound dropped) opens as partial. Text is kept as Kiro Agent
sent it and is neutralized, redacted and capped only when served (`render`, off the
loop), so a secret split across streamed chunks is redacted as one. A text field is
kept to twice its shown cap, and so are a tool call's name, title, kind and status
and an entry's timestamp, which `render` reads no further anyway. An id is never
cut: a tool call whose id is over `asks.MAX_ID_CHARS` is not kept, a message id over
it joins no chunks, and an early model report (`note_early`) is held only for a
session id the mirror could hold (`mirror.MAX_REASON_CHARS`). Each change
calls `DashboardHooks.transcript_changed(workflow_id, node_id)`, which must return at
once. A run deleted through the delete control, or found deleted elsewhere by a
later list of its project (`_forget_deleted`), drops its steps' transcripts
(`StepTranscripts.forget_run`); a finished run keeps them, so its step chats read
with no load, until the session bound drops them.

`step_transcript(workflow_id, node_id, path)` serves that copy for a step of a run
the mirror holds, or of a run the mirror does not hold whose parent, as one
`inspect` on the query process reports it, is one of this gateway's chats'
sessions; any other run is refused as not known and is not folded in. The step's
session id comes from KAS's run state (that `inspect`, or one when the step
sessions are not mirrored), never from the caller. A step whose transcript is not
complete is replayed once first: a strict `session/load`
(`_meta.kiro.requireExisting`, so no session is created) with no MCP servers on the
process that drives the run, in the run's project (`_run_project`). A finished run has no such process after a restart or once its chat's
process is gone, so its step is replayed on any live process, the query process
included (`_replay_runtime`), as any process may delete it; KAS takes no lease for
a step session it loads, and a finished run's steps have no open request. An
unfinished run is replayed only on its driver, because a load elsewhere could ask
its steps' open requests on a process that does not drive the run. The step is
routed to the process first, so the replayed frames reach its transcript, and
concurrent readers share one load. With no process to load on, with
`agent.kas_workflows` off (`chat.chat_workflows_enabled`), or when the load is
refused, the transcript is served as held, marked `truncated`, and the next read
tries again. The switch matters because KAS answers a load by asking the step's open
permission requests again, which the router would then decide under the chat's
approval mode. No code of this module reads KAS's session files: a step's
conversation reaches Kiro Crew only as frames from a Kiro Agent process.

The transcript also keeps the step session's model reading (`StepModels`): the
model it runs on, its effort level, and the models and levels its options offer,
from each `config_option_update` and from the `configOptions` of a `session/load` or
`session/set_config_option` answer (`StepTranscripts.note_models`). Kiro Agent reports
a new step session's options once when it creates it, before the `node_start` that
names it a step, so that report is held by session id (`note_early`) and becomes the
first reading when the step's transcript opens for the same process. A reading
survives a replay that starts the transcript over. `render` serves it as `model`,
`effort`, `defaultEffort` (the current model's own level), `modelOptions` (`id`,
`name`, `description`, `rateMultiplier`) and `effortOptions`; all are empty until
Kiro Agent reports them.

## Which chat a run belongs to

Kiro Crew keeps no record of its runs. KAS has every run with its `parentSessionId`,
the chat's ACP session the run started under, and `slot_of(workflow_id)` is the chat
whose session that parent is, or was:

- First the sessions the chats' turns named (`note_chat_session`, at most 1,024). A
  chat's earlier session stays mapped to it when the chat moves to a new one, so a
  run started before a rewind still finds its chat.
- Behind that, the session map's copy (`chat_sessions.read_chat_sessions`, a
  read-only `SessionMap` read once off the loop by `_ensure_chat_sessions`, again
  only after a failed read): each dashboard chat's mapped session, the earlier ones
  the session map keeps (`previous_sids`, [session.md](session.md), "Earlier session
  ids") and its folder. It answers for a chat that has had no turn since the gateway
  started. A chat that starts or changes its session later does so on a turn, which
  names the session first, so the copy is never read again.

A run whose parent no chat of this gateway ever held, such as one the IDE started,
has no chat: it is never reconnected or recovered, and its row's `slotKey` is null.
Its step transcript is served only once the mirror holds the run, which a list of
its project (`runs(cwd)`) does for every run there; the parent check is the gate
for a run the mirror does not hold ("Step transcript", above). A launched run's
mirror row carries the session it was launched from as its parent, whatever KAS's
`initialState` says. A chat's named workspace, a memory scope KAS never sees, plays
no part.

## Reconnect and boot recovery

A run is undriven when the mirror holds it, it is not finished, it belongs to a chat
(above), and no live process of this gateway drives it.

A run lives in its chat's Kiro Agent process, and the idle sweep counts only the
chat's own turns. The session manager's idle hold (`SessionManager.set_idle_hold`,
[session.md](session.md)) is where the dashboard keeps the process of a chat whose
run is running or paused on an ask for a person: the workflow triggers install
`kas_workflow_triggers.idle_held_sessions`, which names the chat of each run a live
process here drives that is running, or paused with an ask waiting for a person.
Such a chat's process does not expire on `session.timeout_secs`, and a pre-warm no
turn has claimed is not removed by the pre-warm limit or eviction
(`remove_if_unclaimed`) while it holds one; a run paused for any other reason, a
finished one and one with no live process hold nothing.
The idle chat sweep reads the same list (`slot_retention.kas_run_held`, in its
selection and in its re-check before the close), so it never archives such a chat.
The Crew API's Bot health asks it too, and answers `unknown` for such a Bot, not `idle`;
it does the same while a reconnect turn after a crash is due (`kas_workflow_triggers.reconnect_due`)
and, for every Bot, until the boot recovery task has ended, however it ends.
The restart census counts each `running` run a live process here drives as one
`workflow` holder, as it counts a running Crew engine run; a run paused on a person
is not counted, since a restart stops no step of it and the boot pass reconnects it
([slack-gateway.md](slack-gateway.md)).
The census holds a restart a person starts in the app until they confirm, and
`kirocrew restart --when-idle`; the overnight update restart waits for no work, a
running run included (decision
[2026-12-13](../../decisions/2026-12-13-the-overnight-restart-waits-for-nothing-and-resumes-every-chat.md)),
so it cuts the running step and the boot pass reconnects the run once KAS reads it as
abandoned, about two and a half minutes after the restart.

- `reattach(slot, runtime, session_id)` loads each of the chat's undriven runs on the
  chat's live process. A run KAS reconciled to paused with
  `STALE_RUNNING_PAUSE_REASON` is resumed there, which is where KAS hands that process
  ownership. A run paused on a plan approval KAS kept across the restart is attached,
  its step session is loaded so KAS asks again, and the run stays paused. That load
  replays the step's history, so the step's kept transcript starts over before it and
  is complete once it answers, under the same one-load-per-step guard as a step chat
  read. A run
  paused for any other reason is attached and left paused, since that pause is
  someone's decision. A run still `running` belongs to another live process and is
  left for a later try.
- A reconnect marker message (`Reconnect workflow runs (reconnect <token>)`) runs
  `reattach` from a chat turn and writes one line per run in the chat; the model is
  sent nothing. While the switch is off its turn only spends the token
  (`spend_reconnect`, "The dashboard", below). `schedule_reattach` runs it in the background on an ordinary chat
  turn. `due_reconnects` names the chats due an automatic reconnect: at most one per
  chat every 120 s and three tries per loss; with `only` it names, and marks tried,
  only the chats given. The automatic reconnects (the crash pass, boot recovery)
  skip a chat whose turn runs or that Pause all holds, and its next ordinary turn
  reattaches its runs; for a held chat that turn comes after Resume all.
- `slots_driven_by(runtime)` names the chats of the unfinished runs routed to a
  process, alive or not, so it still answers when read at that process's death.
  With `due_reconnects(only=...)` it serves the dashboard's crash pass: after a Kiro
  Agent process crashes, the pass waits out KAS's claim on its runs (30 s, one beat)
  and reconnects only the chats that crash left with no process, since a reconnect
  of any other chat could start a process whose stale-run sweep claims the crashed
  chat's run first. A teardown the gateway chose, an idle expiry included, sends no
  reconnect. The dashboard's crash listener is their caller ("The dashboard",
  below).
- `recover_on_boot(chat_exists, reconnect, *, folders=())` is run once at startup,
  after its caller waits `OWNER_ABANDON_SECS` (135 s, KAS's default stale window)
  plus `BOOT_RECOVERY_SLACK_SECS` (15 s). It sends the query process one
  `_kiro/workflow/list` per known project folder, all at once so KAS serves them
  from one scan of its run store: *folders* (the open chats'), then the recent
  projects, then the session map's chat folders, each confined
  (`project_root.confine_project_dir`), once each, at most
  `BOOT_RECOVERY_MAX_ROOTS` (64). A folder whose list fails is logged and the others
  go on. Only the unfinished runs that belong to a chat (above) and that no live
  process here drives are kept and folded into the mirror, so a run another client
  started is never taken over, which is also why KAS's `_kiro/workflow/resumeAll`
  is not used. Nothing is loaded: a list row says it all, since KAS reconciles a
  dead owner's run to `paused` as it lists it. A `paused` run has no owner; a
  `running` one has a live owner and is skipped for this boot. The chats with runs
  to recover get one reconnect turn each, newest run first, two at a time and at
  most 16 per boot; a chat *chat_exists* says is gone is skipped and never
  recreated.
- When KAS's list reconciles a stale run that had a beat stamp, it writes the query
  process's pid into the run's beat file. Until that stamp is older than KAS's stale
  window, KAS refuses another process's resume of the run, the chat's reconnect
  included.

## The dashboard

`src/kiro_crew/dashboard/handlers/kas_workflows.py` serves `/api/workflows/kas/*`
(the feature map's Kiro Workflows row names the main ones) and is the router's caller;
turn admission (`src/kiro_crew/dashboard/chat_turn/turn_admission.py`, then
`chat_turn/kas_workflow_turn.py` once the turn holds its session) wires a
chat's turns to it. `GET /api/workflows/engine` (`handlers/workflows.py`) tells the
dashboard which engine serves workflows: `kas` only when the gate holds, else
`crew`. Its `kas_held_runs` says that the switch is off on a Kiro Agent backend
whose router holds a run that has not ended
(`engine.unfinished_run_held_while_off`, which builds no router): the chat page
keeps showing that run with Stop, and where it is false asks for no run.

- Every route is the dashboard owner's, and an app token is refused (403). Unless
  the gate holds, every route answers 409 `engine_not_kas`, with one exception: on a
  Kiro Agent backend whose router still holds a run, the reads (the state, a run, a
  project's runs, a chat's runs, a step transcript) and Stop stay open, so a run the
  switch went off under can still be watched and stopped. A project directory a
  request names is confined first ("Reads and controls"), off the event loop like a
  recipe directory's check, a launch runs in its
  chat's own project, every answer passes the dashboard's recursive redaction, and
  the module is a registered redaction sink.
- A launch (`POST /api/workflows/kas/runs`) names an open chat and starts the run
  at once on that chat's own Kiro Agent session. After the body checks (400s), a
  chat Pause all holds is refused with 409 `crew_paused` and the send's text,
  `bot_pause.paused_text(slot, "send")`. The route then loads the chat's transcript
  window off the loop (`load_window_off_loop`), since the Started row is written
  there, and answers 400 `invalid_slot` if the chat closed meanwhile. Under the
  chat's switch lock (`slot_switch_session_lock`, held as a turn's cold start holds
  it) it first runs what a chat turn runs on its live session before its claim. On
  an idle chat that is the turn's own function, `_settle_live_session`, on the
  bindings resolved as the chat's session start resolves them
  (`_resolve_slot_bindings`). While a turn holds or has reserved the chat
  (`slot.running`) that turn may not have reached those steps yet, or took them
  before a hook or a default model changed, and the route acts on no session a turn
  holds: it runs the Kiro account check (`_retire_sessions_on_identity_change`) and
  then asks the same module, changing nothing, whether that turn's settle or the
  next one would reset the session (`_live_session_stale`). A session it would
  reset gets the no-session refusal, since a run on it would make calls a new hook
  never sees and stop at that reset. "On the live session before the claim"
  (below) has a row per step. A teardown still owed
  counts as no session, since it would stop a run started on that session
  (`_owed_teardown_stops_launch`): a retirement, a conversation discard, a model
  pick not yet landed, or a reset
  other than one only a project pick set while the session already runs in the
  chat's project, which is spent with no teardown. With no session registered under
  the key, a reset only a project pick set stops nothing, because the session the
  route starts runs in the chat's project. It reads the chat's live provider
  without claiming it (`state.sessions.get_provider` on `effective_session_key`,
  alive by `is_provider_alive`), after awaiting a background start still in flight,
  as a turn's claim joins one. With none it claims the chat's session itself, the
  way a turn does (`_claim_chat_session`): the background start's arguments
  (`_slot_session_start`, which leaves the start to the chat's first turn where
  that turn refuses the bindings or sets up a member's context, then `_slot_claim`)
  and `get_or_create` with `speculative=True`, which leaves the session's
  first-turn observation to the chat's next turn, at the owner's start priority and
  without waiting on a busy session. It resumes the saved session when the resume
  hint names one, starts fresh once more when that resume is refused because
  nothing was saved, and gives the claim back at once through the background
  start's own ending (`_keep_claimed_session`). A chat closed while that
  claim starts its session gets the same 400 `invalid_slot`, and the session the
  claim registered is removed as the background start removes one
  (`_remove_if_slot_closed`), so no run starts on it. A chat whose bindings change
  while that claim starts its session (an app's model switch takes no switch lock)
  gets the no-session refusal, and that session is removed the same way
  (`_remove_if_bindings_changed`). Three states keep the
  no-session refusal instead of a claim, because a turn waits or sets something up
  before its own (`_launch_start_refused`): Shared Crew fair admission on, a session
  bound to a session environment, and an app binding. The background start's
  handshake cap, its backoff after failed starts and the config watcher it reads
  are not read; a start that fails is the no-session refusal and is not counted.
  The route's row for each stand-down of the background start, and for each step it
  takes after its claim, is in "A launch and the background start" (below).
  Pause all is read once more after that, since bringing a cold chat's session up
  takes seconds: a chat held by then gets the same 409 `crew_paused`. Then come
  `launch_request`,
  `note_chat_session` with the chat's approval-mode and `(agent, app, session key)`
  readers, and `start_in_session`.
  A refusal on the way is a 409 `kas_workflow_error` with the router's text: no
  session came up ("The workflow could not start: this chat has no running
  session. Send a message first, then start it again.", which names no command
  because a form's Launch reaches it too), the session is
  not on Kiro Agent, a bound is passed, or Kiro Agent refused; anything else is a
  500 `kas_workflow_failed`. A 409 does not say there is no run: `start_in_session`
  puts the run in the mirror once Kiro Agent created it, before it asks for its start,
  so a start that is refused or gets no answer in the request timeout leaves the run
  held under the chat, with no Started row. A creation that gets no answer (a timeout, a
  dead process) can leave a run the router cannot name, so the router notes each launch
  before it goes out and forgets it once an answer says what came of it: an error Kiro
  Agent answered with, or a run it holds. No launch is forgotten for a newer one: past
  `MAX_UNSETTLED_LAUNCHES` the new launch is refused before it is sent, as one whose
  process is dead is, and neither leaves a note. The empty-session discard asks the router
  for such a launch (`chat.has_unsettled_launch`) and for the chat's runs
  (`chat.runs_since`), finished ones included, and refuses while it holds either or its
  rows cannot be read. A chat whose launch was refused is discarded.
  The route takes no first claim: a session no turn has
  claimed stays a pre-warm, and the chat's next turn is its first claim, with the
  session-start context and every first-claim row (the project MCP server cards,
  the withheld-hook and session notices, the agent's welcome). While the run works
  or waits for a person the idle hold names the session, which keeps it from the
  resume pre-warm's 600 s limit and the pre-warm eviction (`remove_if_unclaimed`)
  as from the idle clock, and the run-end observe turn reads it ("Observe",
  above). A started run writes the chat one assistant row
  ("Started workflow **<name>** (run `<id>`). When a step needs your approval, the
  request appears in this chat. Kiro Agent posts a summary here when the run
  ends."; a step's held permission request is drawn in that chat above its
  composer by the workflow panel's composer approvals, and listed in the
  notification bell), records `workflow.kas.start allowed` and answers 200
  `{slot, workflowId, run}`, `run` being the router's row for the run. No turn is
  queued and nothing is kept. The observe starter loads the window too: for a chat
  restored at gateway start the observe turn is queued once the window is loaded, after the
  same closed and busy checks, and its token is dropped when it does not start. A
  chat that Pause all holds counts as busy there, so no observe turn waits in its
  queue for the pause to lift.
  Turn admission knows a reconnect or observe marker only as the whole prompt, so
  a marker queued behind a busy turn drains alone (`DRAINS_ALONE_META`),
  never merged with another queued message, whatever
  `dashboard.merge_queued_messages` says.
- Turn admission names each Kiro Agent chat turn's session to the router
  (`note_chat_session`, with the chat's approval-mode reader and its `(agent, app,
  session key)` reader, `_kas_step_identity_reader`: `slot.agent` and `slot._app` as
  the turn's tool gate call passes them and `effective_session_key(slot)`, the key the
  turn's gate, held rules and hooks are judged under, all read when a step asks, and its turn reader,
  `_kas_turn_channel_reader`, read when a run is first seen) before the turn can
  start a run, so a run the model starts finds its chat (the launch route names
  the session itself, with the same three readers and the unattended one; a turn gives
  that one too, and its card turn and job wake readers). An ordinary turn names it
  while the switch that admission read is on, or while the chat's session has the
  workflow tools for this turn (`kas_workflow_turn._session_has_workflows`,
  `chat.has_kas_workflows` read after the claim under the key the turn claimed,
  `turn.session_key`, which a result tab linked to another chat's session shares
  with that session's start, not under the slot key): the session's start reads the
  switch again, so a session that got the tools after the switch went on has its
  steps' permission requests judged under the chat's approval mode, and a turn that
  keeps them after it went off (the switch call had not reached the session) has every step's permission request refused while
  the switch stays off (`router_gate._run_refusal`). A reconnect or observe turn on Kiro Agent always names it. The reconnect marker is answered by `reconnect_from_turn` and the
  observe marker by `observe_from_turn`, with no model prompt; an ordinary turn schedules
  `schedule_reattach` while the switch is on. The switch is read again when the
  reconnect marker runs: one that waited in the queue while the switch went off, or
  the backend changed, spends its token, reattaches and resumes nothing, and shows the
  routes' own refusal (`handlers.kas_workflows.switched_off_text`). In a chat's own turn a Kiro Agent plan update (`update_workflow`)
  asks like any other request, so Trust and YOLO answer it; a step's own plan is held by the router (above).
  A steer sent during an observe turn is queued as the chat's next turn.
  A turn on another harness (`kas_workflow_turn._on_kiro_agent`, which reads the
  runtime's backend and loads no workflow module) builds no router and names no chat.
  It reads a message as a marker only when the router sent it
  (`kas_workflow_turn._router_sent`): its queue entry carries `DRAINS_ALONE_META`,
  which the durable queue keeps across a restart, or the router started the turn on
  an idle chat (`_router_marker`), as when the chat moved off Kiro Agent or the
  backend changed while the marker waited. The marker is then answered as above, also
  once its token is gone (a restart, the token lifetime, an eviction). A turn's
  recovery that requeues the marker itself (`turn_ledgers._queue_recovery`, as when
  the harness's process died during the session claim) puts the mark on the new
  entry. A person's edit of a queued entry (`queue_edit_by_id`) makes it the
  person's: `_router_sent` skips an entry whose `edit_rev` is above 0, which the
  durable queue keeps, and the entry keeps the mark, so it still drains alone on
  every harness. A recovery of an edited entry carries no mark. A person's text of a marker's shape there, token or not,
  edited into a router's entry or not, reaches the model.
  The row a marker leaves in the chat says the gateway wrote it: its meta carries
  `kas_marker: true` (`KAS_MARKER_META_KEY` in `chat_utils_injected_rows.py`, set
  where the marker is queued or its turn started, and on the `queue_pop` frame that
  draws the row of a queued one). `/api/chat` drops the key from a client's row meta
  (`RESERVED_ROW_META_KEYS`) and a person's edit of the queued entry removes it, so
  the dashboard draws a workflow notice only for a marker the gateway sent, and a
  person's message that holds the same text stays their message ("The dashboard
  UI", below). A run's outcome and a step's note are `notice` rows whose meta holds
  the event under `kas_event` (`KAS_EVENT_META_KEY`), a reserved key too: a client
  cannot send it, and the dashboard draws it on a `notice` row alone. On Kiro Agent with the
  switch off an ordinary turn whose session was started without the workflow tools
  names nothing to the router either; a marker is still answered as above.
- Run again (`.../restart`), Retry (`.../retry`), Resume (`.../resume`), more passes
  (`.../steps/{node_id}/grant`), Mark done (`.../steps/{node_id}/complete`) and a
  step reply (`.../steps/{node_id}/reply`) start work in the run's chat, so on an
  open chat Pause all holds they answer what a launch answers, 409 `crew_paused`
  with the send's text, before anything is sent (`_run_paused_refusal`). Pause,
  Stop, Delete, the reads and a person's answers to a step stay open. Pause all
  stops no step already working and holds no run's next step.
- A chat's row says `needs_input` also when one of its runs waits on a person
  (`slot_projection.kas_slot_needs_person`), for the sidebar's line and filter, and
  carries the chat's own question alone as `own_needs_input`. Pause all
  (`_waits_on_person`) and the workers panel's status read `own_needs_input`,
  since only the chat's own question blocks its turn: Pause all stops a running
  chat whose run waits. The website's live worker rows read it too
  (`lib/crewWorkers.ts` `workerAsks`, with `needs_input` from an older gateway):
  a worker's status and group before the workers panel answers, and the key that
  re-reads that panel, so a worker whose run waits shows as working throughout.
  The terminal chat's asks (`cli_chat_headless.asks_now`), the Crew API's chat
  status and every other website reader, the sidebar among them, read
  `needs_input`, so a headless run whose workflow step waits for an answer ends
  as asked.
- `GET .../runs/{workflow_id}/steps/{node_id}/transcript` serves `step_transcript`
  ("Step transcript", above): the router's kept copy of the step's conversation,
  `?path=` naming one iteration of a loop's step. The route reads no file; a step
  that has not started answers 404 `step_unknown`. Each change of a kept copy (the
  router's `transcript_changed` hook) is pushed to the owner's sockets as a
  `kas_step_transcript_changed` `{workflowId, nodeId}` frame on `/api/ws`,
  coalesced per step over 1 s, both ids through the routes' redaction
  (`kas_workflow_triggers.transcript_publisher`, a registered redaction sink), so a
  client reads the route again on it. Its answer carries the step's model reading
  (`model`, `effort`, `defaultEffort`, `modelOptions`, `effortOptions`), which the
  step composer's model picker shows and offers.
- `POST .../runs/{workflow_id}/steps/{node_id}/model` (`{model?, effort?, path?}`)
  serves `set_step_model` ("Reads and controls", above) and answers the model and
  effort now in force. A body with neither field, or with a field that is not a
  string of at most 200 characters (a blank model included), answers 400
  `invalid_model`; an empty effort picks the model's default level. A step that has
  not started answers 404 `step_unknown`, a refusal 409 `kas_workflow_error`. It is
  a control, so with the switch off it is refused even while a run is held.
- `GET .../slots/{slot}/runs` serves `chat_runs`, which asks Kiro Agent on a live
  process, spawning the query process when none is up ("Reads and controls",
  above). `GET .../state` serves the mirror's rows, the held approvals and questions
  and both revisions, starting no process.
  The dashboard's `changed` hook pushes each move of `revision` to the owner's
  sockets as a coalesced `kas_workflow_revision` frame on `/api/ws`, so a client
  reads the routes again on the frame (`dashboard/kas_workflow_triggers.py`,
  [learn-cron-dashboard.md](learn-cron-dashboard.md)).
  A frame also pushes the chat list (`push_slots_update`) when the chats that need a
  person changed since the last push, the one thing a chat's row reads from the router
  (`slot_projection.kas_slots_needing_person`); a run's progress pushes none.
  No read sends a turn or decides a held approval. `POST .../slots/{slot}/reconnect`
  sends a chat its reconnect turn at once and resets its automatic tries. For a
  chat Pause all holds it answers 409 `crew_paused` with the send's text,
  `bot_pause.paused_text(slot, "send")` ("This crew is paused. Resume it from the
  Board."), queues nothing and leaves the tries as they were. Every
  reconnect turn (this route, the crash pass, boot recovery) goes through
  `_send_reconnect`, which loads a chat's transcript window off the loop first
  (`load_window_off_loop`), since a chat restored at gateway start has not read it.
  The crash pass and boot recovery load it before they check whether the chat is
  busy, held by Pause all (`_busy_or_paused`) or the gateway is stopping, so a turn
  the person starts during the read is seen and gets no reconnect turn queued
  behind it.
- When a Kiro Agent process crashes (`runtime_death.subscribe`, a death whose
  `expected` is False), the dashboard waits `EXIT_RECONNECT_WAIT_SECS` (45 s: KAS's
  30 s claim on the dead process's runs plus 15 s) and sends a reconnect turn to
  each chat whose runs that process drove (`slots_driven_by`) and that
  `due_reconnects(only=...)` names (`kas_workflow_triggers.reconnect_after_process_exit`),
  after waiting up to `BOOT_RECOVERY_TURN_SECS` for a chat's running turn; a chat
  still busy, or one Pause all holds, is left to its next ordinary turn. A crash
  inside the wait moves the one pass to the same delay after it. A teardown the gateway chose, an idle expiry
  included, sends nothing, nor does anything while the gateway stops or with the
  switch off.
- A chat's approval-mode change (`POST /api/chat/mode`, and the Trust, Trust reads
  and YOLO presses on a chat's permission request) judges the held step approvals
  again (`recheck_pending`, through `kas_workflow_triggers.recheck_step_approvals`)
  before the route answers; the mode route names the chats its sweep approved, and
  only their held steps can be approved.
- At startup the dashboard starts `start_kas_boot_recovery` once per process.
  `recover_runs_on_boot` reads the gate, waits `OWNER_ABANDON_SECS` plus
  `BOOT_RECOVERY_SLACK_SECS`, reads the gate again, waits until every saved chat is back
  (`owed_tabs.wait_for_all`: before that a chat with no slot is not a closed one; a start
  whose restore ended early recovers nothing), and calls `recover_on_boot` with
  an open chat as *chat_exists* and the open chats' project folders as *folders*. A
  chat busy with a turn gets no extra one: that turn reattaches its runs. Nor does a
  chat Pause all holds: its runs wait for its first turn after Resume all.
- The rewind, edit-resend and regenerate routes refuse with the rewind guard's 409
  (below) before they change anything, and Kiro Crew's own workflow authoring routes
  refuse a chat whose model holds KAS's `run_workflow` (409 `kas_workflows_in_chat`,
  `chat.AUTHOR_REDIRECT`). The model holds it while the switch is on and the chat's
  live session is the Kiro Agent session KAS last accepted workflows on for, at a
  start, a load or a switch call (`chat.has_kas_workflows`, recorded as the session
  id's digest, `chat.note_workflow_chat`). With the switch off, on another harness or on
  another session, those routes start Kiro Crew's own workflow, as main does.

### A launch and the background start

The launch route claims a chat's session itself (`_claim_chat_session` in
`dashboard/handlers/kas_workflows.py`) and never schedules the background start
(`dashboard/chat_turn/eager_spawn.py`), so none of that start's stand-downs reach it
by themselves. Each one is decided here against what a turn does before its claim. A
state that protects admission or a session environment keeps the no-session refusal
unless the route runs the turn's own step, and the route never starts a session where
a turn would wait or set something up first. Every kept refusal is checked before the
claim and only when the chat has no live session; a chat with a live session gets its
run on that session. Review keeps the two tables after the first one: a change that
adds or removes a stand-down of the background start decides the route's row in the
same change. No test pins the set, because a test may not read the turn's source.

#### On the live session before the claim

The steps in the table below are one function, `_settle_live_session`
(`dashboard/chat_turn/live_session_settle.py`), which the turn and the route both
call, so a step added there reaches the route in the same change. Not in it: the
local grant check (`crew_api_grant_engine.refuse_turn`) and the app ownership check,
which can also retire a live session before a turn's claim and which the route does
not run, and the re-checks a turn makes under its claim (`reproject_person_turn`,
`reproject_claimed_session`), which need a claim the route does not take on a live
session. The route calls the function on an idle chat, with the agent, crew identity
and default model `_resolve_slot_bindings` answers: the first part of
`_slot_session_start`, so a chat whose bindings a turn refuses before it touches the
session (an app slot that names a Bot or whose agent stays unresolved, an unresolved
Bot, a refused memory assignment) gets the no-session refusal, live session or not.
A session the function resets is then claimed by the route as a chat with no session
is (`_claim_chat_session`), and that claim starts or resumes a process whose agent
batch is projected fresh; where one of the three kept refusals of "Before the claim"
applies, the launch gets the no-session refusal after that reset. In the table, a
turn holds the chat from the moment a send reserves it (`slot.running`), before that
turn has taken any of the steps; the route then calls `_live_session_stale` from the
same module instead, which reads rows 1, 3, 4, 10 and 11 and changes nothing.

| # | What a turn does, in order | What the launch route does |
|---|---|---|
| 1 | Reads, for a chat that pins no model, the default it inherits (`_inherited_default_model`) | The same function on an idle chat. While a turn holds the chat, read by `_live_session_stale` for row 3 |
| 2 | Commits a pending session-control model pick and saves it (`apply_pending_model_pick`, `save_slot_off_loop`), setting the session reset when the model changed | The same function on an idle chat. While a turn holds the chat, a pending pick is an owed teardown (`_owed_teardown_stops_session`) |
| 3 | Sets the session reset for a session started on another model than the one the chat inherits (the allocation stamp against the inherited model) | The same function on an idle chat. While a turn holds the chat, the same check (`_live_session_off_chat`) read by `_live_session_stale`, which changes nothing; a session it finds is the no-session refusal |
| 4 | Sets the session reset for a session on another harness or another agent than the chat names (`_live_session_off_slot_backend`, `_live_session_off_slot_agent`), and sends the switch again to a live Kiro Agent session whose record disagrees with it, because the call at the flip failed (`_follow_workflows_switch`, `chat_switch.follow_switch_for_turn`; a second failure is logged and the turn runs with the old value) | As row 3 for the harness and the agent. The switch call runs only in the settle of an idle chat, where the switch is on, since the gate refuses a launch with it off |
| 5 | Lands a model pick deferred from a running turn, live or by setting the session reset (`apply_deferred_model_switch`) | The same function on an idle chat. While a turn holds the chat, the deferred pick lands at that turn's end, so it is an owed teardown and the launch gets the no-session refusal |
| 6 | Consumes the owed reset (`_consume_pending_reset`) | The same function on an idle chat. While a turn holds the chat it is not consumed, and an owed one is the refusal of `_owed_teardown_stops_launch` |
| 7 | Runs the Kiro account check (`_retire_sessions_on_identity_change`) | The same function on an idle chat, and the check by itself while a turn holds the chat |
| 8 | Checks that the chat's bindings did not change during the awaits (`_require_current_binding`, passed as `require_binding`) | Its own check, passed the same way, on the tuple the turn's check compares (`_chat_binding`), read before the resolution; a change is the no-session refusal. A model pick row 2 or row 5 lands is not a change |
| 9 | Trims the chat of a goal agent (`WAKE_RESET_AGENTS`) or of a dispatched worker (`kirocrew-worker`) over its mark (the context cap, `dashboard/chat_turn/context_cap.py`) | The same function on an idle chat, as for a message that is not a slash command. Not read while a turn holds the chat: a turn running on the session keeps it untrimmed (the trim's discard refuses a busy session), and a turn only reserved can still trim it at its own settle, which stops a run started before |
| 10 | Resets a session whose agent batch auto-approves what a PreToolUse hook now covers (`invalidate_stale_kas_session`); a busy one is left for the claim's re-check (`reproject_claimed_session`) | The same function on an idle chat; there a stale session another turn holds (another chat on the same session, a channel turn) is the no-session refusal, since the route takes no claim on a live session. While a turn of this chat holds it, the same check (`hook_projection_stale`) read by `_live_session_stale`; a stale session is the no-session refusal |
| 11 | Nothing before the claim: for a person's turn (`_is_person_turn`) on a `cron:` session a scheduled run started, the claim resets it when the folder agent's consented hooks are missing from its batch and no sub-agent work is pending (`person_turn_reprojects`, through `reproject_person_turn`), and the chat drops what it recorded about the ended session's model (`forget_session_model_state`) | The route has no such claim, so on an idle chat the settle resets it before the run on the same conditions (`_person_projection`, `person_projection=True`), the launch counting as a person's turn; a session another turn holds is the no-session refusal, as in row 10. While a turn of this chat holds it, the same check read by `_live_session_stale`; a session it finds is the no-session refusal |

#### Before the claim

| # | The background start stands down | What a turn does before its claim | What the launch route does |
|---|---|---|---|
| 1 | Shared Crew fair admission: `schedule_eager_spawn` returns when `admission_active()` | Waits to be admitted: `_run_chat` runs the turn through `turn_gate.gate_turn`, which parks it in the admission service until it is admitted, or ends it with the capacity note | Keeps the no-session refusal. The route has no admission queue to wait in, and starting a runtime outside an admitted turn is what the stand-down prevents. It reads `turn_gate.admission_on()`, the reader for a caller that can await |
| 2 | A session environment: `_eager_spawn` returns when `_runs_on_a_session_environment(session_key)` | No step of its own: the turn's own claim creates or wakes the billed remote workspace inside the runtime start (`providers/acp_runtime_start.py`), its start stages reported to the chat | Keeps the no-session refusal. The route's claim is speculative (it leaves the first-turn observation to the chat's next turn), so it is not the turn's own claim, and a billed remote workspace stays started by a person's message |
| 3 | An app binding: `schedule_eager_spawn` and `_eager_spawn` return when `app_agent_binding_applies(slot)` | Runs the per-turn ownership check first: the app's backend, `_check_owner`, `bind_session_app_agent`, and a session started as another copy retired; a refusal is audited and written as an error row | Keeps the no-session refusal. The route does not run the ownership check, and a session started before it would resolve the app's agent unchecked |
| 4 | The session cap: `_eager_spawn` returns while `_eager_spawn_sem` is held | Has no cap: its claim waits in the session manager's start queue at the turn's priority | Takes the turn's step: the claim waits in the same start queue at the owner's start priority (`owner_start_priority(request)`). `_eager_spawn_sem` is not read: it bounds speculative handshakes, and this start is a person's |
| 5 | The backoff after failed starts: `schedule_eager_spawn` returns while `_eager_spawn_held_off(slot)` | Starts the agent whatever the failure count; a claim that succeeds clears the count (`_clear_eager_spawn_failures`), and a failed one is not counted | Takes the turn's step: the count is cleared when the claim succeeds and not counted when it fails, and a failed start is the no-session refusal |
| 6 | The unprimed config watcher: `schedule_eager_spawn` returns when `live.snapshot()` is None or `session.eager_spawn` is off | Loads the config off the loop and never reads `session.eager_spawn` | Takes the turn's step: the arguments come from the config loaded off the loop, and neither the watcher nor `session.eager_spawn` is read |

The other stand-downs before the claim are settled by the same rule:

1. A reset still owed after the consume. The route keeps its consume, the account
   check and the refusal for an owed teardown, except a reset only a project pick set
   while nothing is registered under the key. That one stops nothing: the claim starts
   the session in the chat's project, where the next consume spends it with no
   teardown (`_consume_pending_reset`), as after a turn's own claim. A conversation
   discard, a retirement or any other reset owed on an empty key keeps the refusal,
   since the claim would create the session that teardown then stops.
2. A resume hint with no saved session. The route claims with `speculative_resume`
   from `resumable_hint`, and on `SpeculativeResumeRefused` once more with
   `speculative_resume=False`. That starts a fresh session where nothing can be
   resumed; where a saved session can be, the second claim is refused too and the
   route answers the no-session refusal.
3. A start already in flight. The route awaits it before the claim, as a turn's claim
   joins it; a speculative claim cannot join one, and a second process would race it.
   A start that has not begun its spawn while the boot's MCP apply is still held
   (`live_manager.boot_apply_pending`) is cancelled instead: it can wait minutes, and
   a turn does not wait for it either.
   The route reads `_eager_spawn_task` only for that wait and never schedules a start.
4. The binding checks: an app slot naming a Bot, an unresolved Bot or app agent and a
   refused memory assignment (`_resolve_slot_bindings`, read on every idle launch,
   live session or not), then a memory binding the resolver disagrees with, a
   member's private context, the kiro-cli tool-search replay, the agent-selection
   record and the binding re-checks before it (the rest of `_slot_session_start`,
   read for the route's own claim). Both starts call them, with their log lines and
   their order, so the route gives the no-session refusal wherever the background
   start stands down on them. A turn refuses there too, or sets up the member's
   context first. One of them stops the route alone: the owner's return to a Bot's own
   thread starts its session on the record it has (`bot=True`,
   `dashboard/bot_thread_start.py`), and the route never asks for that. The stand-downs
   of that start alone (a start staggered after a crash, a paused Bot, a Bot's channel
   servers still coming up) never reach the route for the same reason.
5. The host-memory allowance, the memory-pressure hold
   (`_pressure_hold_blocks_prewarm`), the allowance after a start
   (`_prewarm_start_allowance`), the hold on new pre-warms after a memory trim
   (`PrewarmHold`, `dashboard/prewarm_pressure.py`), the pre-warm registration and
   the resume pre-warm's 600 s limit stay the background start's only. A turn meets
   none of them, and the idle hold keeps the run's session.
6. A conversation the context cap may trim (`_context_cap_owns_start`). The background
   start leaves it to the chat's turn. The route has run the cap itself on the idle chat
   before its claim (row 9 above), so it asks nothing and claims what the cap left.
7. Not a stand-down: a turn waits for the gateway's memory preparation before its
   claim, and neither the background start nor the route does.
8. A Bot worker's project. The background start waits out a close of the worker and
   puts a project the close moved back in the worker's worktree before it reads it
   (`settle_worker_project`), and stands down for a worker the close ended. The route
   takes the same step before it reads the chat's project, and refuses that worker as
   a closed chat (400 `invalid_slot`).

`_launch_start_refused` holds the three kept refusals. Two of its conditions are the
background start's own predicates, called by name, so a change to either reaches the
route: `app_agent_binding_applies(slot)` (`dashboard/chat_turn/app_agent_binding.py`)
and `_runs_on_a_session_environment(key)`. Fair admission is read with
`turn_gate.admission_on()`, the reader a turn's own admission uses (`admit_turn` in
`shared_crew/turn_gate.py`), which refreshes from config. The background start reads
`admission_active()` because `schedule_eager_spawn` runs on the loop and cannot await,
and that reader reflects config only as of the admission service's last refresh. Both
read the same service's `enabled`, so a change to what fair admission means reaches
both. On `admission_active()` the route would start a session in the seconds after
admission is turned on and before the next refresh, where a turn waits; on
`admission_on()` the background start would gain a stand-down after its debounce. The
list of three is written out so that a stand-down added beside them in the background
start does not reach the route by itself: it gets a row here, decided against what a
turn does.

#### After the claim

Once `get_or_create` returns or raises, the background start takes the steps below, in
`_spawn_admitted_prefetch` and on the way out of `_eager_spawn`. Where the route takes
a step, it calls the background start's own function, never a copy: both claims end in
`_keep_claimed_session`, which answers whether the session stays registered. Rows 19
to 21 are steps a turn takes after its claim, and row 22 is a close that stops the
session after it.

| # | Step after the claim | What the launch route does | Why |
|---|---|---|---|
| 1 | A failed agent start is counted toward the cap and its backoff (`_note_eager_spawn_failure`); a Windows policy block or an update that removed the gateway's install (`install_removed`) puts the count at the cap, and a refusal before any process ran is not counted (`_is_pre_spawn_refusal`) | Does not take it: the claim's catch logs one warning ("Kiro Workflows launch: the chat's session did not start") and answers the no-session refusal | The route answers a person's request, so a failed start is that request's error, not a background failure to count; a turn's failed start is not counted either |
| 2 | A refused resume (`SpeculativeResumeRefused`) is logged "left to first turn (refused)" and the start ends | Claims once more with `speculative_resume=False`, then answers the no-session refusal when that is refused too | A resume hint with no saved session must start fresh, and only the chat's next turn can load a session that needs a history replay |
| 3 | A gateway shutdown during the start (`SessionClosingError`, logged "aborted"), a key being ended (`SessionEndingError`, re-raised) and any other failure are logged and not counted | Its own: the same catch as row 1, nothing counted, the no-session refusal | Neither side counts them; the route's caller gets an answer where the background start writes only a log line |
| 4 | The first message's history is read early for a fresh session (`_warm_history`, `warm_recent_history`) | Does not take it | The early read is kept for one use and 60 s (`_HISTORY_REUSE_MAX_SECS`), for the message a person types right after a pre-warm. After a launch the person watches a run, and the chat's next turn reads the history itself, as after any cold start |
| 5 | A session another creator registered (`is_new` False) is released under `releasing_without_a_turn` and left alone | The same function: `_keep_claimed_session` | Both claims end in one function, so a change to a step reaches both |
| 6 | A chat closed while the claim ran: its session removed (`_remove_if_slot_closed`), with `forget_unused_start=True`, so a start no turn prompted leaves no resume pointer | The same function, called in `_keep_claimed_session`; the route answers 400 `invalid_slot` | No run starts on the session of a chat that is gone |
| 7 | A chat rebound while the claim ran (`_slot_binding(slot)` differs from the snapshot): its session removed (`_remove_if_bindings_changed`), as in row 6 | The same function, called in `_keep_claimed_session`; the route answers the no-session refusal | The route's switch lock does not cover every writer of the bindings: an app's model switch (`switch_model` in `apps/chat_slot_controls.py`) takes no lock and, with nothing registered and no background start in flight, owes no reset, so without the check the run would start on the old model |
| 8 | The session is released (`sessions.release`) | The same function: `_keep_claimed_session` | As row 5 |
| 9 | The effort overlay mark is settled (`settle_effort_overlay_clear`) | The same function, called in `_keep_claimed_session` | As row 5 |
| 10 | The requested model is stamped on a fresh session (`slot._session_requested_model`) | The same function: `_keep_claimed_session` | As row 5 |
| 11 | The failure count is cleared (`_clear_eager_spawn_failures`) | The same function, called in `_keep_claimed_session` | A start that succeeds clears it, whoever made it ("Before the claim", row 5) |
| 12 | The "session ready" log line, timed from the background start's admission | Does not take it | The timing is the background start's own, from an admission the route does not have; the route's answer is the run itself |
| 13 | A resumed session is removed after 600 s if no turn claims it (`_schedule_prefetch_ttl`) | Does not take it | The route's session is not a pre-warm: a run starts on it at once, and the idle hold keeps it from that limit, which is for a resumed pre-warm a person walked away from |
| 14 | The session joins the pre-warm count, and other chats' idle pre-warms beyond the host allowance, probed again (`_prewarm_allowance`), are removed | Does not take it | The route's session runs a workflow, so it is not an idle pre-warm the allowance bounds; counted, it would take a place in that allowance and could remove another chat's idle pre-warm. A turn's claim is not counted either |
| 15 | The admission reservation is given back (`_release_prefetch_reservation`) | Does not take it | The route reserves nothing: admission (`_admit_prefetch`) is the background start's |
| 16 | The handshake semaphore is let go (leaving `async with _eager_spawn_sem`) | Does not take it | The route takes no semaphore ("Before the claim", row 4) |
| 17 | The `on_ended` report | Does not take it | The callback is a reload's, told how the start it scheduled went; the route answers its own request with the run or the refusal |
| 18 | The crew-log predecessor latch, taken right before the claim (`_slot_claim`) | The same function: `_slot_claim` | It must read the store before the claim maps its session over the key |
| 19 | The project MCP server cards for a refused start (`offer_cards_for_refused_start`), offered by a turn's claim, not by the background start | Does not take it | Only a Claude Code start raises them (`ClaudeHeldProjectServersUnroutable`), and a run needs a Kiro Agent session, so that chat is refused either way; the person's next message shows the cards with the turn's own refusal row |
| 20 | The harness notice (`deliver_harness_notice`), delivered at a turn's claim that observes `is_new` | Does not take it | The route's claim is speculative, so the chat's next turn takes the first claim and delivers it, as after a background start |
| 21 | The turn's other first-claim steps: the notices, `offer_project_mcp_cards`, the replay lease, the first-turn history debt, the spec hooks | Does not take them | They belong to the turn that takes the first claim, as in row 20 |
| 22 | The chat is closed after the claim: by a person's close of its tab, or by the managed close of the sessions another chat still manages, when that chat is closed or its Bot is removed (`_close_managed`; for a removed Bot, `_close_member_thread_workers` in `dashboard/agent_admin/crew_removal.py`). Each runs `close_slot`, which removes the chat's session (`sessions.remove`) | Nothing of its own: the close removes the session either start made, and a run on it stops with it. A close while the claim runs is row 6 | No run is kept on a chat that is gone; the run stays listed in Customize > Workflows |

The background start also stands down before its claim when the gateway began stopping
during its awaits (`shutdown_event.is_set()`). The route does not read it, as a turn
does not: the session manager refuses to start a session once it is closing and
refuses to register one when closing began during the start
(`session_allocation_parts/get_or_create.py`), and a session registered before that is
in the shutdown's teardown.

## The dashboard client

`website/src/components/workflows/kas/` is the dashboard's client of these routes,
over the API methods in `website/src/api/client/workflows.ts`: the run model that
maps a run row's server-decided controls, waits and steps onto what a surface draws
(`kasModel.ts`), the query and recipe hooks (`useKasWorkflows.ts`,
`useKasRecipes.ts`), the launch helper (`launchKasWorkflow.ts`), the
rewind guard that disables an edit past a live run before the gateway's 409
(`kasRewindGuard.ts`), and the folder name and chat title prefix a launch uses,
which are lookup keys and never translated (`wireNames.ts`). The launch helper
starts the run in the chat it is given and creates nothing; given no chat, which
is the two Overview launch forms' case, it files a new chat under the Workflows
folder, sets its project and starts the run in it, and the form then opens that
chat. It answers the chat, the run id and the run's row the route sent. A launch
into a new chat that fails removes that chat through the empty-only discard
(`POST /api/chat/slots/{slot}/discard`), which the gateway refuses once a turn
runs, waits or was written in the chat, or a run belongs or may belong to it (409
`workflow_run_held`). A launch the gateway gave no answer to at all asks for no discard:
a restart drops the router's note of it, before Kiro Agent lists the run again. So a
launch whose run exists keeps its chat and its run, whether
its reply was lost or Kiro Agent gave no answer to the run's creation or its start; a
refused launch into a given chat leaves that chat as it was. The client takes the
chat's row, and the selection when the person is in it, away only after the gateway
discarded it, so a refused discard leaves the person in the chat they opened. A run's
time counts
from its creation (`runStartedAt`), because Kiro Agent moves a run's `startedAt` to
each resume, and its step tally (`runStepTally`) takes done and total from one
source: Kiro Agent's counts, else the row's when it has both, else the plan's leaf
steps, which is how a finished run, which carries no counts, is counted. It calls
`/api/workflows/kas/*` and the chat routes, never the Workflows app's backend, so
it is core and not part of the app ([workflows.md](workflows.md)). The views in
"The dashboard UI" (below) are drawn on it. Its tests sit beside it, with shared
fixtures in `website/src/test/kasFixtures.ts`.

Its data queries are keyed under `KAS_QUERY_PREFIX` (`['kas-workflows']`), which
each run control reads again whole, and the engine probe of `/api/workflows/engine`
under `KAS_ENGINE_KEY` (`['workflow-engine']`), outside it, so a control does not
probe again. Neither sits under the Workflows app's `['workflows']` prefix, whose
cache retention the app's page would apply to them (`appPrefixOwnership.test.ts`).

The state hooks share one read of `GET /api/workflows/kas/state`, which the
dashboard reads again on each `kas_workflow_revision` frame and on every socket
open, and an open step chat reads its transcript again on that step's
`kas_step_transcript_changed` frame and on every socket open; a frame or socket
open during a read of either lets it answer and reads once more after it
(`readKasAgain`, below); nothing in the
client reads on a timer ([learn-cron-dashboard.md](learn-cron-dashboard.md), the
`kas_workflow_triggers.py` entry). Each answer replaces the cached state by React
Query's default structural sharing, never by the revision, which each gateway
process starts at 0: after a restart a read at an equal number still brings the
new process's runs and approvals. A recipe list is read again when the state's
`recipesRevision` moves and on every socket open, because that count also starts
at 0 in each gateway process, by the same rule. A socket open reads the engine probe
again too, since a gateway restart can change its answer and every other read here
waits for it; where no view reads the probe, no request goes out. The steps of a recipe
open beside the list are kept
under the list's key and read again with it, since both come from the same files;
a recipe delete reads the list alone, so the deleted file's steps are not asked for.

A change can arrive while a read of the query is out. That read is not replaced: a
step sends up to one frame a second, so a transcript read slower than that would
otherwise show nothing until the frames stop. It answers and shows, and gets one
follow-up, however many changes arrive during it, after the query's own read answers
or fails and without waiting for another query's. A change during the follow-up gets
that read a follow-up of its own, so the last answer is from after the last change.
While no view reads the query, the follow-up only marks
the answer out of date, and the next view reads it again. There is none when a newer
read replaced that read (a recipe list's Refresh, a run control), or when the query
left the cache. When only the follow-up
fails, on the network or with a 5xx, the answer stays in use with no error and stays
marked out of date, so the next change reads again. A 4xx is the gateway's own answer,
such as 404 `step_unknown` after a restart: its error shows, and the earlier answer
stays readable beside it. An error also shows when no read has worked.

A step's note in its chat is drawn on one line: `noteFirstLine` gives the note's
first line with text as plain text, and the status it shows is the step's own
(`useKasStepStatus`: the shared state's row while the router holds the run, else
the chat's run listing), or, for a step neither lists, the one the note's severity
implies (`noteStepStatus`). `stepReplies` lists the person's replies to a step
after its prompt, for the step composer's history recall.

A selection that names a step by its id alone, as a step's note and a question
card do, opens the latest instance of that step that has its own session, else
its latest instance (`latestStepPath`): inside a loop the definition row never
runs, so its path would open a chat that never started.

`nodeDisplayStatus` is the status a steps tree draws for a node: a running
watch reads `waiting`, and so does a running group in which watches run and no
step runs or waits on the person, since nothing there works but a poll; every
other node draws its own status.

`groupRunsByStatus` files a list of runs under Needs you, In progress, Paused,
Waiting and Finished, every section kept, empty ones included (`runSection`): a
finished run is Finished whatever else it says, stopped and failed ones included, a live run that needs the
person is Needs you before its own status, a paused one Paused, and a running
one whose running nodes are all watches (`waitingOnWatch`) Waiting. Live
sections keep `orderRuns`' creation order, so a step event never moves a row,
and Completed lists the newest ending first; `COMPLETED_PREVIEW_RUNS` (5) is how
many finished runs a grouped list shows before its Show more.

`sidebarRuns` is the cut a sidebar lists: every unfinished run and the five
newest finished ones, the runs a grouped list shows before its Show more, so
each sidebar row has its row on screen there. It orders them newest first by
`runRecency` (when the run ended, else its last update, else its creation), so
a live run moves up when it changes, and two runs that changed at the same
instant keep their order by id.

A project's run list (`GET .../runs?cwd=`) reads no step tree, so a run the
gateway has not watched since it started has no tree and no step counts there.
`useKasChatRunTrees` reads the run listing of each chat it is given, from the
cache a chat's own `useKasChatRuns` fills, so a surface that lists runs by
project and draws their steps names the chats that launched them: the chat read
has the gateway read the tree of each of the chat's newest runs it does not hold
(`chat_runs`), and the revision frame that follows brings the trees into the
shared state.

`useKasSetStepModel` posts a step's model or effort change
(`api.kasSetStepModel`, `POST .../steps/{node_id}/model` with the instance's `path`)
and reads that step's transcript again whether the change landed or was refused,
so the step composer's chip names what the step runs on. The transcript's
`modelOptions` and `effortOptions` are what the composer's picker offers, since the
model route takes only a value the step session lists.

`useKasWorkflowLaunch` is a chat's "Use workflows" choice ("Use workflows, per
chat", above): `setting` is the `workflow_launch` field of the chat's
`selection-capabilities` read (the `['slot-selection-capabilities', slot]` query the
composer's pickers share), `null` while the chat offers none, and `choose` posts
`api.chatSlotWorkflowLaunch`. A landed write puts the agent's read-back in that
query's cache, dropping the field when the reply no longer carries the option; a
refused one leaves the cache as it was and gives `errorMessage`
(`agentSwitchFailureMessage`). A saved pick is also what new chats start on, and any
pick is the value of every chat on the same session, so a landed write marks every other
chat's `selection-capabilities` read stale, which reads the one in view again, a first
read still on its way included. `notSaved` is a landed write's `not_saved`:
the chat keeps the pick, and new chats do not start on it. `shownValue` is the pick on
its way, else the chat's value (`''` while unknown). The labels and subtitles a surface draws for each value id are that
surface's; the hook carries only the agent's value ids and names.

## The dashboard UI

The views sit beside the client in `website/src/components/workflows/kas/`, with
the composer's two pieces in `website/src/components/chat-input/`. Each draws
nothing, or the surface main draws, unless the engine probe answers `kas`
(`useKasWorkflowsEnabled`, `KasEngineGate`). A run that goes on after the switch
went off stays visible and stoppable in its chat: its inline card shows it
read-only, with Stop only, and while the probe answers `kas_held_runs`
(`useKasLiveRuns`) the dock keeps its row, with Stop alone and nothing that opens
the Workflows tab, and the edit of an earlier message stays refused. Those two
read the live state alone, not the chat's run history, and say that a run can only
be stopped until the switch is on again. A workflow tool's line
draws as the plain tool line with the switch off, since the tab its Open run
leads to shows no run then.

- Settings > Developer > Feature previews carries the switch
  (`FeaturePreviewsSection.tsx`, `useKasWorkflowsSetting`). When the last read
  of the saved value failed, also the one after a save, the row draws the failure
  and no switch. An LTS build has no row
  and reads the setting as off (`platform-context.md`, `feature_previews`).
- Customize > Workflows (`KasWorkflowsPanel.tsx`) and the Projects page's Task
  Runner (`KasTaskRunnerSection.tsx`) list a project's recipes with a launch form
  (`KasLaunchForm.tsx`) and the project's runs: its whole run history from Kiro
  Agent, each row replaced by its live copy (`useProjectRunRows`). Until another
  project's runs have been read, the list says it is loading; the earlier
  project's runs never stand in for them. Customize draws the runs as cards
  (`KasRunView.tsx`): each holds its steps tree (`KasStepsTree.tsx`), its step
  approvals and the run and step controls, drawn only from the row's `actions`
  (`KasRunControls.tsx`, `KasParityControls.tsx`); a click on a step opens the
  run's chat. Customize also holds the dock layout (`KasWorkflowSettings.tsx`):
  stacked or combined, kept in localStorage under `mc-kas-workflow-dock`, which
  the host settings backup carries (`DURABLE_PREF_KEYS`).
- The switch in Customize > Workflows (`WorkflowLibraryTab.tsx`) asks before it
  closes unsaved text on either side, with the question the page's side menu asks.
  While a save runs, text that differs from what it stores counts as unsaved too.
  Cancel puts the focus on the switch. When Kiro Workflows is turned on or off
  elsewhere, no question is asked and no Crew text is lost: a script, a run input
  or a new workflow being written stays on screen, and the switch appears or goes
  around it.
- The launch form asks before its typed inputs or options are lost: on the switch,
  another recipe, a click that opens a chat, another tab of the Task Runner, its
  New Task, one of its own runs picked in the rail, a link that opens one, any
  other in-app navigation, and a reload. Text a run has taken no longer counts, until it is changed. A
  name typed under New workflow is asked about the same way
  (`useDiscardGuard.ts`), but not when another recipe is picked, which leaves it
  in its field. Two losses are not asked about: another project picked above the
  form, and Kiro Workflows turned off elsewhere.
  When one leave would lose both a form's text and a typed name, each asks its
  own question, and a Cancel on either keeps both texts.
- A task plan that is ready opens by itself, but never over text in the launch form
  (`showPlan` in `ProjectsPage.tsx`): the form stays, nothing is asked, and the plan
  waits in the rail, which a notice says. One the person pressed Run for starts there
  instead. A plan that is ready after the person left the page waits in the rail too.
- While the form holds such text its recipe stays on screen (`useRecipePick.ts`),
  also when the list is read again without it: its file was renamed or deleted
  elsewhere, so Run is off. A recipe the page opened by itself counts as picked
  once it is typed in or run, so a list that changes order does not replace it.
  A launch sends only the inputs the recipe has now.
- A launch from either form creates a chat in the Workflows folder, starts the run
  in it and opens that chat (`useOpenChat`) only while the person is still where
  they launched. A person who opened another chat meanwhile (`forkMayOpen`, the
  rule a create or a fork follows), left the form's page or typed on in the form
  stays there, and the chat is listed in its folder. The Task Runner's page closes
  under a launch that opens its chat, so Compose keeps the edits of its refined
  spec and its workspace folder in sessionStorage, as it does its task text. A
  refused launch keeps the form, its inputs and the reason under "Couldn't start the run".
- In the Task Runner the workflows are the fourth tab, Workflows, after Compose,
  From Spec and From YAML, with no Agent and Workspace row, since a workflow takes
  its folder from the Project field; the other three tabs hold only the Task
  Runner's own form. The tab holds the Project field and, once a project is
  picked, the recipe picker and the "Runs in this project" list; with none picked
  it shows only the line that asks for one. The list is grouped by status as the
  chat's Workflows tab groups a chat's runs, with Show more and a Show less pinned
  at the bottom of the page (`KasRunSections.tsx`), one card per run
  (`KasTaskRunnerRuns.tsx`): a line with the status icon, the title, one detail
  (what the run asks, the step it is on with the step count, the watch it waits
  on, why it paused, or, for a finished run, the step count or the step it failed
  at, and the duration when the run has an end, which Kiro Agent records for a
  completed run and not for a failed or stopped one), when it last changed, and at
  most two controls: the run's own, then Open run, both buttons when they are two
  (a completed run's Run again and Open run), else the first (Pause, Resume or Retry
  failed steps) beside the card's "..." menu with the rest, Stop always among them. A
  run that waits on the person has Open run first, so that is its button, also while
  the engine still calls it running and offers Pause. On a phone the title has a line
  of its own over the detail and the time, and each wraps instead of being cut.
  Open run is always a word, on
  the line and in the menu. The buttons wrap under the line where they do not fit
  beside it (a phone).
- A finished run is counted by its tree's steps (`runStepTally`), and the
  project's list reads no tree, so the tab has the trees of the rail's runs and of
  the selected card read through the chats that launched them
  (`useKasChatRunTrees`); a run whose tree is not read (a run no chat of the
  dashboard launched, or an older run of a chat with more runs than the gateway
  reads for it) shows no step count. Clicking the line selects the card: the
  accent outline, the launching chat and the start time, and the steps tree once
  it is read (a row opens the run's chat on that step); a second click folds it.
  Open run opens the run in the side panel of the chat that launched it, on that
  chat's Workflows tab, on the step the run waits on, else the running one, else
  the last finished one (`useOpenRunInChat`, which Customize's run cards use too).
  It puts the Workflows tab in front in that chat's tab strip before it enters
  the chat, since a chat page skips a tab request made before it mounted; a
  return to the chat by other means still shows the tab it was left on. A step's
  approval or question is answered in that chat. A run no chat of the dashboard
  launched has no Open run, and its steps are text. A failed read of the runs
  shows its error without the "no runs" line.
- The Task Runner's run rail lists the same project's runs among its own runs
  (`KasTaskRunnerRailRow`, newest change first, the step count on a row once the
  run's tree is read): every unfinished one and the five newest finished ones
  (`sidebarRuns`), the cards the tab shows before Show more, so a click on a row
  always lands on a card: it opens the tab, selects that card and scrolls it into
  view; the rail's last row, All workflow runs, opens the tab with no card
  selected and the whole list open, Completed past its Show more, and scrolls the
  list's heading to the top of the view, from another tab and from the Workflows
  tab itself (`listAll`).
- In a chat: a `run_workflow` call draws its run's card across the chat column,
  like the chat's other cards (`KasInlineRunCard.tsx`;
  the run id is read from Kiro Agent's "Workflow 'wf_…' started successfully." or
  an older engine's JSON answer, on a tool row with either lead titled "Run
  Workflow", Kiro Agent's title for the tool, and served by no MCP server; a run
  the live state does not hold is looked up in the chat's run history; while
  either read is in flight the card reads Starting workflow with a button to the
  Workflows panel, and once the history answers without the run, as for a
  deleted run, the call draws as the plain tool line, as with Kiro Workflows
  off), folded to its header line (the run's name and state) as the chat's tool
  cards are: a click on the line unfolds the meta line, the status lines and the
  steps tree, the "..." after it holds the run's controls with Open run last, and
  what waits on the person (a step parked for a reply, a question, an approval, a
  loop out of passes) shows under the card folded or not. Several live runs gather
  in the dock above the composer (`KasChatDock.tsx`), as does one live run whose
  card the transcript does not draw (started by `/workflow-run` or a launch form,
  which write only a Started row), as one card with its line and controls. Runs
  in one list that share a title each show when they began, to the second, with
  the end of the run id when two began in the same second (`twinMarks` in
  `kasModel.ts`), and their controls are named with it; the Stop, Delete and Run
  again confirms always name the run and when it began. A
  held step approval is answered above the composer (`KasComposerApprovals.tsx`, which
  scrolls within the height cap of the chat's own approval card),
  the reconnect row and KAS's other workflow tools draw as
  short lines (`KasTurnMarker.tsx`, `KasWorkflowToolLine.tsx`; a user row is such
  a notice only when its meta holds the gateway's own mark, `kas_marker`, and no
  `human`, `isKasMarkerRow` in `utils/kasMarkerRow.ts`, which also keeps such a row
  out of arrow-up recall, edit-last and the pinned prompt; no other mark counts, since a
  client can send `drains_alone` and any row no person typed carries
  `personAuthorityWithheld`, so an app's, a cron job's or another session's text of
  a marker's shape, a marker saved before that key existed and an old launch row
  all show their text; a Validate
  Workflow result Kiro Agent judged invalid reads invalid, and its line opens
  the errors Kiro Agent wrote, or the raw output when it lists none, kept open
  or closed as a tool row's details are; a line whose call recorded its input or
  output opens them in the tool row's own Input and Output panel, `ToolDetails`,
  under any errors), an observe turn's own row draws nothing (the run's end or the
  step's note the router writes before every observe turn is that turn's one line,
  and the pinned prompt above the chat skips all three turn rows, which no person
  typed: `isPromptMessage` reads them with `kasTurnMarkers.ts`), a run's end draws
  as one line that opens the run in the side panel, led by its end status as the
  steps tree draws it (a green check once it completed), a step's note to the chat
  draws as one line (its status as the steps tree draws it, then the step, its
  agent and the note's first line cut to fit, Needs you while a waiting note's
  step is parked, and a chevron) that a click unfolds to show the whole note under
  it, with a button after it that opens the step in the side panel (an error note
  is the error notice instead). With the switch off, and in a pane, a run's end
  line is text and a step's note has no such button, since no tab there shows the
  run. A run's id in backticks in the chat's text draws as a chip that shows the
  run's name and opens the run in the side panel (`KasRunLinks.tsx`, the chat's
  own runs only; Ctrl/Cmd+click copies the id); while the shared state read or the
  chat's run listing fails, a transcript that names a run id in backticks shows
  the notice "Couldn't load the workflow runs" with the read's reason and Ask the
  agent above it, under the title row, since its ids stay copy chips, and a
  transcript that names none shows nothing (while that notice clears the title row
  the transcript leaves out its own 64 px header spacer, `headerClearedAbove`, so
  the row is cleared once). An edit of an earlier
  message is disabled while a run started at or after it is live (the rewind
  guard); an editor already open when such a run starts keeps its draft, and
  its Send and Enter send nothing, Send greyed out with the Edit button's
  reason as its title.
- The composer's + menu (`chat-input/attach.tsx`) holds the chat's Use workflows
  row (`KasWorkflowLaunchRow.tsx`), after Sketch and the collapse, on a phone and a
  touch screen too, while the chat's `selection-capabilities` read carries
  `workflow_launch` ("Use workflows, per chat", above), and nothing in its place
  otherwise; a step's composer has no + menu, and the Side Chat's + menu has no such
  row, since a pick there would change the chat beside it. The row shows the title and the
  chat's value under it; a click unfolds the offered values in place as a radio
  group, each with its label and subtitle, the current one checked. A pick of
  another value posts it through this chat (`useKasWorkflowLaunch`) and is what new
  chats start on too, which a line over the values says: the row shows the
  pick while it is on its way, then the agent's read-back. A refused pick, a turn
  in flight included, leaves the earlier value with an `ErrorNotice` under the
  row, titled "Couldn't save this setting." (the Kiro Workflows switch's words for
  a failed save) and holding the gateway's reason; an accepted pick that could not
  be saved (`not_saved`) shows the value with a notice that this chat uses it but
  new chats will not start on it. Neither has a hand-off, since the menu sits over
  the composer's draft. A pick of the value already shown posts nothing, except
  under one of those notices, where it tries again. The title, labels and
  subtitles are another Kiro client's copy, keyed by the agent's value id as that
  client keys it; `KasWorkflowLaunchRow.tsx` cites the source where it keys them,
  and the English is in `en.manual.json` under `apps.workflows.kas`. A value id
  with no copy shows the agent's name for it, else the id, with no subtitle.
- The chat side panel's Workflows tab, which is on the strip of a chat that has
  a Kiro Workflows run, in the shared state or the chat's own run listing
  (`useKasChatHasRuns`), and which its + menu offers once the chat has any run,
  Kiro Crew's own included ([workflow-chat-cards.md](workflow-chat-cards.md)),
  lists the chat's runs grouped by status (`KasChatRuns.tsx` and
  `KasRunSections.tsx`, `groupRunsByStatus`: Needs you, In progress, Paused,
  Waiting and Finished, each with its count and drawn only when it holds a
  run; Finished shows its five newest, then Show more with how many it holds
  besides, which lists the rest and turns into a Show less pinned at the bottom of
  the panel while the list scrolls above it) and opens one as the run view
  (`KasRunDetail.tsx`): the steps tree (`KasStepsTree.tsx`, its rows planned by
  `kasTreeRows.ts`), drawn in aligned columns: every row's status glyph in the
  first, the name after its tree lines, then what the row is (a step's
  `model · effort` in grey, a watch, a loop's passes, a parallel, a branch, an
  included workflow), and the duration at the right. In a narrow tree the name keeps
  its width and what the row is gives way, down to a failed step's "Failed". A step is named by its step
  (its label, else its id), and wherever steps are listed for something with no
  step chat yet its agent stays beside the name. The agent is off the rows of a
  run's tree. It shows on a plan approval's rows (accent), on a queued step's row
  and in a recipe's step list and outline in Customize > Workflows (muted), as a
  tag beside a running step's name on the chat's run card, in the chat's turn
  marker, and in the step's chat. A plain sequence dissolves into its steps; a
  loop and a parallel have no fold of their own; a parallel's branches leave its
  line on forks, a branch of several steps hangs them off its own thicker spine,
  and an included workflow is one row that opens to its steps. A running watch,
  and a group that only watches keep busy, draw a still hourglass in place of
  the spinner (`nodeDisplayStatus`). Then the run and step controls, drawn only
  from the row's `actions` (`KasRunControls.tsx`, `KasParityControls.tsx`), the step's
  questions (`KasQuestionCard.tsx`) and approvals, except one the chat's composer
  already draws above itself (`useApprovalsAboveComposer`; where the panel covers
  the composer, on a phone, in a window too narrow for both and in the Bots page's
  drawer, the view keeps it: `SidePanel`'s `coversChat`), and the selected step's chat
  (`KasStepChat.tsx`). The run's header and its steps tree stay at the top of the
  panel (the tree's block takes at most half the panel and scrolls itself for a
  long run). The divider under that block resizes it: a drag, or the arrow keys,
  Home and End, from 120 px to what leaves the step chat 220 px, held in that
  range again whenever the run view changes size; a double-click gives the default
  back (`KasPanelDivider.tsx`, `kasPanelResize.ts`; the drag is the shared
  `usePointerDrag`, so a lost pointer capture ends it, and so does a release
  anywhere when the capture could not be taken). The step's chat scrolls in the
  space under them, and its composer is the panel's bottom bar, with no line above
  it as the main chat's composer has none: while it is shown, the right-docked
  panel card runs to the window's bottom with no bottom gap, border or rounding
  (`SidePanel.tsx`) and the Workflows tab drops its bottom padding
  (`ActivityViewer.tsx`), both keyed on the composer's `data-panel-bottom-bar`
  attribute (`PANEL_BOTTOM_BAR`), so the step's box sits level with the main
  chat's. Once the step's turn is over (it finished, or it is parked for a reply),
  the chat's own meta line (`TurnStatsLine` in `pages/chat/`: model · credits ·
  elapsed) closes the step's latest work, under its last reply above the timestamp
  or after a trailing note card or work chip: the transcript's `model` (else the
  tree's), its `credits`, and `startedAt` to `updatedAt`. Kiro Agent reports
  credits for the step session as a whole, so a step the person replied to shows
  its turns' credits summed, and the elapsed runs from the session's first frame
  to its latest, the wait for the person included. The step's state is its tree
  row's.
- A step's composer is the main chat's `ChatInput` (`KasStepComposer.tsx`, under a
  `kas-step:` slot key no chat carries): the same box and send key, dictation, the
  prompt optimizer and stash, ↑ recall of the person's earlier replies to the
  step, the step's agent as a label on the shelf (`agentBadge`), and the main
  chat's model chip and model and effort picker (`kasStepModelPicker.tsx`). The
  picker lists the step session's own models and levels (the transcript's
  `modelOptions` and `effortOptions`), posts a pick with `useKasSetStepModel`, and
  shows a refusal under the box, titled "Workflow request failed"; a pick applies
  from the step's next turn. A finished step, or one whose models Kiro Agent has
  not reported, shows its model and effort as a label (`modelBadge`), the
  session's reading before the run tree's. The composer locks its box with the
  reason while the step is not parked for a reply; for a step whose request or
  question waits, the reason is to answer that first. It takes the caret only when
  the person opened that step and is typing nowhere else. While the step is parked, a
  line over the box
  names the step and its run (`composer_target`), because the main chat's box beside
  it looks the same, and Reply on the in-chat card puts the caret in it also when
  that step is open already (`focusKasStepBox`). It leaves out what acts on a
  chat session: the agent and project pickers, the approval-mode picker (a step's
  requests follow the parent chat's mode), attachments, screenshots and `@` files
  (the reply route takes text, and `ChatInput` renders its hidden file input only
  for a host with an upload handler), the `/` and `$` menus and `!` commands (the
  chat's own send path runs them), Stop, steer and queue (Kiro Agent takes a reply
  only from a parked step, and the run has one Stop), the automation, Crew Mode,
  environment, app session controls and memory chips, follow-ups, and the context
  meter (the gateway keeps no context reading for a step session).
- The step's box is not the chat's: its wrapper carries `STEP_REPLY_BOX`
  (`components/otherConversationBox.ts`), as the Side Chat's carries
  `data-side-chat-input`. Everything that puts the caret back into the chat's box
  (`queryComposer`: a model pick, a quote, the focus chord, the jump pill) skips both,
  an error row that opens the chat's model picker opens it on the chat's own chip
  (`composerChip` in `turnRecovery.ts`), and the reject chord pressed in either box
  answers nothing of the chat.
- A reply being written belongs to its step instance (`kasStepDrafts.ts`, keyed by
  run and runtime path, in memory for the life of the page). The text, a send on
  its way and a refusal stay with that instance while the person looks at another
  step, another tab or another chat, and never show in, or are sent from, another
  step's box. A failed send keeps the text under "Could not send the reply."; the
  box is locked while a send is out, so one reply is sent once. A run update does
  not move the view off a step whose reply was started (`useShownStepPath` in
  `KasRunDetail.tsx`): not to the step that runs next, nor to the same step's next
  loop pass. A question's picks not yet sent are kept the same way (`kasDrafts.ts`). An erased reply holds nothing. When such a step stops waiting, its box is locked with the text in it
  and the reason under it. A dictation still being transcribed when the box is left
  lands in that step's draft, after the text there (`deliverKasStepTranscript`, from
  the main composer's off-screen delivery); a prompt rewrite that comes back after
  the box was left replaces the draft only while its text is the one that was
  rewritten. "Stop and send" and a dictation that sends by itself
  send as the Send button does: the microphone stops first, and offline the words stay. A page reload drops the
  text.
- Mark done and Mark failed are rows of the step composer's "..." menu
  (`moreMenuRows`, after the app rows), so the box's control row shows only the
  controls the main chat's has; while no composer is drawn (the step's transcript
  not read yet, or not readable) they are rows of a "..." menu of their own where
  the box will be. While the step waits for a reply their tooltip says ending the
  step this way sends no reply, and a refused mark's notice shows under the box of
  the step it was sent for (`useKasStepDecision`). Each row first asks for a
  confirm (`useKasStepMarkConfirm`, `KasStepMarkConfirm.tsx`) that names the step
  and says what the mark does: the step ends (or fails) with no reply sent, a run
  whose only step it is completes (or fails) at once, and a run the person paused
  stays paused. Its buttons are Cancel and the mark's name, which alone sends the
  request, and an open confirm is withdrawn once the step can no longer be marked.
  When the confirm closes, focus goes back to the "..." the menu opened from (the
  menu's `openerRef`, passed as the confirm's `returnFocusTo`).
- The tab's chip and the session row in the
  sidebar say when a run needs the person (`useKasSessionRowStatus.ts`); the row names
  the run, or how many need the person when more than one does. A sidebar set to
  titles only marks the title with the workflow icon, whose label is the same words
  (`kasNeedsYouLabel.ts`).
- A chat in a pane (Split View, the Crew page) opens no run and no step from its
  transcript, since the side panel shows the main chat's workflows: its run card's
  steps, tool lines and a run's end line are text there, a step's note only
  unfolds, and the run's "..." menu (without Open run) and its approvals and
  questions stay.
- While the switch is on, the composer handles `/workflow-run`,
  `/workflow-resume`, `/workflow-status` and `/workflow-cancel` itself
  (`kasSlashCommands.ts`, `pages/chat/ChatInput.tsx`) and offers them in its
  slash menu. The intercept reads the engine probe's last answer
  (`kasWorkflowsOnNow`); off, or before the probe has answered, a typed command
  goes to the model as without the feature. `/workflow-run <name>
  key=value…` starts the one workflow of the chat's project whose name or
  source is `<name>` on that chat's own session,
  with no new chat (a key is all of a word up to its first `=`, so an input named
  `target.region` is sent under that name); the chat then shows the run's card in the dock and the
  "Started workflow <name>" row. A launch the gateway accepted whose answer
  could not be read (`AcceptedBodyUnreadable`) counts as started: the command
  clears and the chat's runs are read again, so the dock shows the run and the
  command is not left to send twice. A 2xx that a proxy in front of the
  gateway wrote (redirected away from the launch route, or an HTML page, by
  `answeredByIntermediary`) launched nothing and is refused, with the reason that
  a sign-in proxy in front of the gateway answered (`edgeChallengeMessage`).
  While a chat's `/workflow-run` has not answered, the command stays in the
  composer and a second Send or Enter there does nothing (`launching` in
  `ChatInput.tsx`, as a second `/fork` does), so one command starts one run. Once
  the run has started the command leaves the chat that sent it, also when the person
  opened another chat meanwhile and came back. When it cannot launch as typed (no chat, no name, no project, no
  workflow or several of that name, an invalid workflow, an input left out, a
  launch that fails) the command stays in the composer under the notice
  "Couldn't start the run" with the reason (`slashRefusal`, stage `workflow`, in
  `pages/chat/refusedPressTitles.ts` with the notice's other titles). When another
  chat is on screen by then, the command goes back to the draft of the chat that
  sent it and the notice waits there (`parkRefusal`), shown when that chat is
  opened again, also in the middle of a turn;
  in a chat Pause all holds the reason is "This crew is paused. Resume it from
  the Board.". A pane (Split View, the Crew page) draws no dock, and the side
  panel shows the main chat's runs, so a pane refuses `/workflow-run` and
  `/workflow-status` as it refuses `/fork` ("/workflow-run only works on the Chat
  page. Your message is still in the chat box.",
  `pages.chatPage.command_not_available_here`) and its slash menu leaves them out
  (`PANE_REFUSED_COMMANDS` in `useChatPaneSend.ts`); a run started elsewhere
  still shows its step requests in a pane.
  When several share the name, the reason asks for the workflow's full path,
  the source Kiro Agent lists for a user workflow, which launches that one. A
  name or path with spaces goes in double quotes (`/workflow-run "<name>"
  key=value…`) and is read whole up to the closing quote; without quotes the
  name is the first word, which is also how an unclosed quote is read. A
  `/workflow-resume` or `/workflow-cancel` takes a run's shown name, in double quotes or
  without, or its id after the command (`resolveRunTarget`), and needs neither with one live run. One that cannot
  control a run (no chat,
  no live run or several, a failed read of the runs, a control Kiro Agent
  refuses) stays in the composer under "Workflow request failed" with the
  reason (stage `workflow_control`, which `/workflow-status` shares). A
  `/workflow-*` command that goes through, from an idle composer or during a
  turn, clears a refusal notice still above the composer. A chat
  pane (`ChatPane.tsx`, the split view and the Crew page) titles its notice
  the same way and clears it at the next command, and an app's embedded chat, which does not run these
  commands, leaves them out of its `/` menu (`EMBED_HIDDEN_COMMANDS`).

A row holds at most two controls, its menu's trigger counted as one (`ROW_BUTTONS`
in `kasModel.ts`): a run's controls, in the order `runControlIds` gives, or an
approval's answers are all buttons when there are two or fewer. Otherwise a run's
or a step's first control is the row's one button and the rest sit under its
menu, while an approval keeps its first allow and its first reject as buttons and
the rest sit under "More answers" in its title row (`approvalButtonOptions`). A
row with a control of its own gives the run's controls fewer places (`buttons` in `KasRunControls.tsx`):
a row that opens its run (every row of the dock, and a row of the Workflows tab)
or unfolds it (the run's card in the chat) counts that target as one of its two
places and gives the run's controls none, so they sit, Stop run included, under
the run's "..." menu ("More actions for {{name}}"), and the row holds the target
and "...". The Workflows tab's menu also holds Show or Hide the steps
(`menuItem`), and the chat card's holds Open run last (`onOpenRun`). A Task Runner
card's line selects its card, so it is no control of the run: the run's controls,
Open run last, or first on a run that waits on the person, have the row's two places, and Stop is always under "..."
(`menuOnly`).
The stacked dock's "+2 more" has a line of its own under the front card's row.
A step's approval shows its buttons once in a chat: while the composer's stack
draws it, the run's card leaves it out (`kasComposerCopy.ts`, keyed by chat), and
a chat whose composer draws none, as in a crew window or a composer in terminal
mode, keeps it on the card. An approval's title says who asks, "Needs your
approval: {{step}}", with the run's title before the step above the composer, and
the time the run began when another live run of the chat has the same title
(`approvalAsker`); the line under it says what kind of request it is, "Shell
command" where Kiro Agent titled the request with the command itself
(`titleRepeatsCommand`), else Kiro Agent's own title, and a plan's run above the
composer. The card's accessible name keeps Kiro Agent's title and the file, so two
requests of one step have a name each. While a request is drawn, its run's card or view leaves out its own
"Needs your approval" line. An approval names what the step would act on: its
command, or the file or folder a read or write asks for (the payload's `path`,
from the consent Kiro Agent attaches, `policy.request_path`).
Each approval of a run has an answer call of its own (`KasRunApproval`), so its
buttons stay inactive until its own answer is in and its failure shows on it,
whatever else is answered meanwhile. An answer reads as Kiro Agent named it,
except an allow that covers more: "Allow for this session" with the cloud services of
`grant.sessionServices` ("all aws ec2 commands") and the limits of
`grant.sessionLimits`, the chat card's own words, or "Allow all aws ec2 commands until
this workflow ends" with the services of `grant.runServices`, each after an always
allow's own name (`approvalOptionLabel`), but not in a relayed pane, where a yes covers
one call.
A card whose approval is `irreversible` asks about a cloud command that cannot be undone,
in any mode, so it follows the chat card's rule: the same warning line stands above the
buttons (`SessionRiskLine`), its allow is never the filled button and reads "Allow once"
where it covers that call alone, and it offers no "always" beside a single allow. Nor does
a card whose allow already ends a Bot limit's asking for the session.
A run has one Stop on each surface: under that "..." on its inline card, its
dock row, its Workflows tab row and its Task Runner card, and at the top right of
its run view; no row of the steps tree has a Stop, whatever a step's `actions` list. Stop
reads "Stop run" (`apps.workflows.kas.stop_run`, its confirm's button text too) even where the other controls are icons, as a plain button
in the widget's text colour with a grey outline that turns red only on hover,
and it never animates. Stop run, Delete and Run again ask for a confirm first;
one a run's "..." menu item opens takes focus once the menu has closed and
hands it back to that "..." when it closes (`useMenuOpensDialog`,
`ConfirmOptions.returnFocusTo`). A failed control, approval answer,
question answer, reply or read shows as an `ErrorNotice` under the row, card or
form it belongs to, titled with what failed, with the reason as it came as
its message: "Workflow request failed" for a refused run, step or loop control,
New workflow or Delete; "Couldn't start the run" for a launch; "Could not send
that decision." for an approval answer; "Could not send the reply." for a
question answer or a step reply, and "Couldn't dismiss this question. Try
again." for a dismiss; "Couldn't load the workflow runs", "Couldn't load saved
workflows" and "Couldn't load this step's transcript." for those reads (on the
inline card under the step's question, with the pause line kept); the first of
these stands in the dock's place, with Retry, when the live state was never read,
while a state read that fails after an answer keeps the rows and controls that
answer gave, and a refusal of a viewer who is not the owner shows nothing;
"Could not
load the settings." under the Kiro Workflows switch when the engine probe fails,
and "Couldn't save this setting." when its save fails, with that failure's report
for the hand-off. Kiro Agent's own
failures are notices too: a run paused on a temporary error or on a step out of
retries (the pause line is the title and Kiro Agent's detail the message), a
rejected plan change ("Plan update rejected", `partial`: the run goes on with
its plan), a failed step's reason ("Failed") and a retry wait's reason
("Retrying after an error.") in the steps tree (`minor`, the title kept whole
on one line and the reason cut in a narrow tree, its full text as the tooltip;
a refused Retry of one step takes a line of its own across the tree under that
step's row, so it never squeezes the row's cells), and a step's error
note in the parent chat ("A step in workflow {{name}} failed"). With no reason
from Kiro Agent the line itself is the message, untitled. Other pause reasons,
an applied or dropped plan change and other step reasons stay status lines. The
hand-off to the agent is offered only where the surface holds no unsent draft
(a launch form's inputs, a question's picked answers, a step's reply), so a
Task Runner run card, which shares its page with the launch form, offers none.

A step that waits on the person has one name, Needs you, the word the run's own
badge uses (`apps.workflows.kas.state_needs_you`). It waits when Kiro Agent lists
a question for it, by its node path (`waitingFor: 'input'`) or as a `question`
with no `toolCallId` from its session (`stepNeedsYou`). The run view's badge, the
line under its header and the dock's line (`{{step}} · Needs you`), a run card's
line (`Needs you: {{step}}`), the pause line of a run parked on that answer
(`{{step}} needs you.`), and the step's row and its tag all use it; the step's
chat names neither state, its composer under it. A step that is only paused,
because the person paused the run or Kiro Agent parked it for another reason,
reads Paused on its row; its reply box stays open (`stepAwaitsReply`), since a
reply still drives it on. A step whose request waits (`waitingFor: 'approval'`)
reads Needs approval. Kiro Agent's mark can come after the request or question is
on screen, so the run view marks the running step from those as well
(`withHeldAsks`).

The dock sits on the composer and opens and closes as one element. The card
that holds its toggle (the stacked dock's front card with its "+2 more" line,
or the combined card's summary line) stays where it is in both states, and the
runs it hides unfold above it on the composer's row spring, the one that needs
the person most nearest to it; while the stack is closed, the card edges of
the hidden runs peek out above the front card. The toggle therefore stays
under the pointer that clicked it, at its height, so no row's "..." takes
its spot. Under `prefers-reduced-motion` the dock reaches the same end state
with no motion.

Every view reads the client's hooks, so it is redrawn on the socket frames;
its only timer is the one-second clock of a live run's elapsed
time (`useNow`). The run view's header and the inline card show a run's steps as
`runStepTally` counts them; the dock, which lists only live runs, shows each row's
`liveStepProgress` and, on its combined card, the sum of `effectiveSteps`. All three
take a run's start and elapsed time from `runStartedAt`, so a finished run and a
resumed one read the same on each.

## Plan handoffs on every approval path

A plan handoff (`chat.needs_a_person`: `_meta.kiro.toolId` `update_workflow`) is one
of the calls no rule may approve on every path a plan reaches that decides a
permission request outside a dashboard chat's turn and a step's gate. `person_ask.py` names
those calls from four sources asked together: an organisation's `ask` on a web call
(`web_ask_rule`, [governance.md](governance.md)), the AWS access tool's first use
(`aws_vend.hold`), a cloud command that cannot be undone (`security.soft_confirm`)
and a plan handoff (`person_ask.PLAN_TERM`, `person_ask.PLAN_HELD_PHRASE`). The
approval paths that ask `person_ask.needs_person` or `person_ask.held_phrases` hold
a plan the way they hold the others, with one exception, which a first use of the AWS
access tool shares (but for a channel sender's own Trust, which answers a plan and
confirms no AWS account): every approval mode
answers it exactly as it answers any other request in the same state,
as on the chat path (`person_ask.held_past_trust`). The approval modes are a YOLO,
an `auto` or `trust` mode, a Trust of a session, thread, conversation, slot or
channel whoever set it, and a Trust or YOLO switch's sweep of waiting requests;
`trust-reads` approves reads only, so it does not answer a plan. A rule that is no
mode leaves it to a person: no hook auto-approve rule, spawn rule, source's
auto-approve, tool-permission grant, App's list of unattended tools or default
approval answers it; where the path asks an approver, it asks inside
`mate_held_rules.held_call`; and where nobody can be asked it is refused, with the
audit code `kas_plan_handoff`. These paths are the channel ladder (`channel.py`), the messaging driver,
the Slack gateway's background approver and heartbeat, the native Slack ladder, the
headless ladder (`llm_helpers_parts/tool_approval.py`), the tool-permission grants
(`tool_permission.py`) and an installed App's unattended rung
(`dashboard/crew_api_unattended.py`). No plan reaches webhook turns, task decomposition
or eval runs, because Kiro Crew starts only a dashboard chat with Kiro Agent's workflow tools
(`chat.wants_workflows`); they read only the web ask, through `web_ask_rule`.
An approver asked inside `held_call` reads the held limits without the plan's own
phrase (`held_past_trust`), so the approval modes it applies answer a plan held for
nothing else as well: the Slack gateway's background approver, which a Slack
AutoNudge turn continuing a dashboard chat reaches, under a live YOLO,
`--approval yolo`, `auto` or the parent chat's Trust; and a cron job's `auto`
(`cron_service.fields.auto_job_approver`). A Bot limit YOLO does not answer, a backend
guard hold or a web `ask` held beside the plan still leaves it to a person there.
A sub-agent's pass of an unlocked deny rule (`tool_permission._deny_rule_pass`) also
reads the held limits and the request's phrases past the plan phrase, so a plan held
for nothing else gets the pass an ordinary request gets: a live YOLO passes it, and
otherwise the owner's deny-rule override prompt asks. With anything else held (a Bot
limit that neither YOLO nor an earlier yes answers, a web `ask`), the deny rule still
refuses the call, and nobody is asked.
Which channels can ask a person is in
[messaging.md](messaging.md). The dashboard chat turn ("The dashboard", above)
asks `person_ask.needs_person` for the other sources and does not read its plan
term, so a hook rule, Trust or YOLO answers a chat's plan; a step's gate ("A step's
request", step 6) holds a step's plan in the router. `test/test_person_ask_plan_hold.py` scans `src/kiro_crew` for every module that
reads a person-only hold and fails until it is listed, each ladder with a test that
drives a plan handoff through it.

## Rewind guard

`chat.rewind_refusal(slot, message_ts)` answers the 409 body
(`code: rewind_workflow_running`) that refuses an edit of an earlier message while a
run launched at or after it is still live, a paused run included. A run whose start
time cannot be read counts as launched after the message, and a router whose rows
cannot be read refuses the edit too. The refusal lists each live run's id and name.
It holds with the switch off too, and the dashboard's disabled edit with it, until
the run ends (`useKasLiveRuns`).

## Redaction

`src/kiro_crew/security_posture_sinks_gateway.py` registers three sinks:
`kas_workflows/router.py` (run and step names, step notes, held approval titles,
commands and plan text, the reconnect replies), `kas_workflows/asks.py`
(question text, answer labels, plan task text) and
`kas_workflows/step_transcripts.py` (a step's conversation, redacted as it is
rendered). Each redacts where the text is built or served, before any chat row,
bell note, security log row or card sees it.

## Limits

| Limit | Value | Where |
|---|---|---|
| Held approvals | 64 | `MAX_PENDING_APPROVALS` |
| Pending reconnects, pending observes | 32 each | `MAX_PENDING_RECONNECTS`, `MAX_PENDING_OBSERVES` |
| Reconnect and observe token life | 600 s | `MARKER_TTL_SECS` |
| Step grants | 64 per step, 512 step sessions | `MAX_GRANTS_PER_STEP`, `MAX_GRANT_SESSIONS` |
| Step sessions with identity caches | 256 | `MAX_STEP_SESSIONS` |
| Chats' sessions named on turns | 1,024 | `MAX_PARENT_SESSIONS` |
| A chat's Use workflows option | a value id is at most 64 characters, an option read with at most 32 values and 200-character names | `launch_setting.MAX_VALUE_CHARS`, `MAX_OPTIONS`, `MAX_NAME_CHARS` |
| Launches whose outcome is unknown | 1,024, then a new launch is refused | `router_launch.MAX_UNSETTLED_LAUNCHES` |
| Runs remembered as read with `inspect` | 500 | `MAX_INSPECTED_RUNS` |
| A chat's sessions its run list asks about | 9 | `MAX_CHAT_SESSIONS_LISTED` |
| Reconnects | one per chat per 120 s, 3 tries | `RECONNECT_INTERVAL_SECS`, `RECONNECT_MAX_TRIES` |
| Boot recovery | 64 project folders listed, 2 chats at once, 16 per boot, 120 s per turn | `BOOT_RECOVERY_MAX_ROOTS`, `BOOT_RECOVERY_CONCURRENCY`, `BOOT_RECOVERY_MAX_CHATS`, `BOOT_RECOVERY_TURN_SECS` |
| Recipe definition read | 512 KiB | `MAX_DEFINITION_BYTES` |
| Step transcripts | 64 step sessions, the least recently changed dropped first | `step_transcripts.MAX_SESSIONS` |
| One step transcript | 400 entries and 1,000,000 kept characters, the oldest dropped first; a field kept to twice its shown cap | `step_transcripts.MAX_ENTRIES`, `MAX_SESSION_CHARS`, `MAX_TEXT_CHARS`, `MAX_TOOL_INPUT_CHARS`, `MAX_TOOL_OUTPUT_CHARS` |
| A step's model reading | 100 models and 16 effort levels, each value cut to a line; 32 readings held before their `node_start`, the oldest dropped first | `step_transcripts.MAX_MODEL_OPTIONS`, `MAX_EFFORT_LEVELS`, `MAX_EARLY_MODELS` |
| Request timeout to KAS | 30 s | `KasWorkflowRouter` `request_timeout` |

## Tests and capture

The `test/test_kas_workflows_*.py` files pin this module, with
`test/kas_workflow_helpers.py` as their shared harness;
`test/test_acp_observe_turn.py` and `test/test_acp_session_provider_observe.py` pin
the observed turn, and `test/test_kas_workflow_markers.py` the channel echo lines.
`test/test_chat_runner_kas_observe.py` and `test/test_kas_slot_needs_person.py` pin
the dashboard's chat-turn wiring and its sidebar flag.
`test/test_kas_workflows_live_capture.py` folds the recorded run
`test/fixtures/acp_frames/kas/workflow-run-live.jsonl` through the mirror.
`scripts/capture_kas_workflow.py` records a fresh capture from the engine the
installed `kiro-cli acp --agent-engine v3` runs, and writes that engine's version into
the capture's header.
