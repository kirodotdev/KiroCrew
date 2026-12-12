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

The router's dashboard entry points (`router.reconnect_from_turn`,
`router.observe_from_turn`, `KasWorkflowRouter.recover_on_boot`,
`router.install_turn_starter` and `router.install_dashboard_hooks`) and the chat
helpers `chat.rewind_refusal`, `chat.has_kas_workflows` and `chat.AUTHOR_REDIRECT`
are the dashboard's to call, and nothing in the gateway calls them yet. So no
session starts with the workflow surface on and no step request is claimed. What
runs is the runtime sink, which folds run notifications into the mirror instead of
fanning them out to every session on the process, and the reader loop's
fail-closed answer to a step request nobody claimed.

## Modules

| Module | What it owns |
|---|---|
| `src/kiro_crew/kas_workflows/wire.py` | The one place a `_kiro/workflow/*` method, notification or payload field is spelled or parsed; the run-row control rules (`run_controls`). |
| `src/kiro_crew/kas_workflows/mirror.py` | `RunMirror`, the pure reducer that folds list rows, `load`/`inspect` answers and notifications into bounded run rows. |
| `src/kiro_crew/kas_workflows/engine.py` | The gate above. |
| `src/kiro_crew/kas_workflows/chat.py` | Which sessions get KAS's model-facing surface, the workflow tool allowlist, the rewind guard. |
| `src/kiro_crew/kas_workflows/router.py` | `KasWorkflowRouter`, the one gateway-wide router, its sinks, step admission, held approvals and questions, launches, reconnect and observe turns, `reattach`, the redaction sites. |
| `src/kiro_crew/kas_workflows/router_base.py` | The router's types, limits and pure helpers (`WorkflowLaunch`, `PendingApproval`, `DashboardHooks`, `session_binding`). |
| `src/kiro_crew/kas_workflows/router_gate.py` | The judgement on a step's request: one identity event, the chat turn's checks, the mode-change sweep `recheck_pending`. |
| `src/kiro_crew/kas_workflows/router_answers.py` | Exactly one answer per step request, and no allow after the step's Stop. |
| `src/kiro_crew/kas_workflows/router_reads.py` | Reads: run rows, recipes, a project's runs, a chat's runs, a run's project, a step transcript. |
| `src/kiro_crew/kas_workflows/router_controls.py` | Run and step controls on the process that drives the run. |
| `src/kiro_crew/kas_workflows/router_recovery.py` | Which chat a run belongs to, reconnects and boot recovery. |
| `src/kiro_crew/kas_workflows/chat_sessions.py` | The session map's copy of each dashboard chat's Kiro Agent sessions, earlier ones included, and its folder. |
| `src/kiro_crew/kas_workflows/asks.py` | Step questions in both of KAS's shapes, and the plan view of a plan approval. |
| `src/kiro_crew/kas_workflows/policy.py` | The deny-rule screen and the tool gate on a step's request. |
| `src/kiro_crew/agent_sdk/turn_pre_tool_block.py` | The PreToolUse hooks one turn of an agent fires, built and run on one permission request; the step gate's only hook call. |
| `src/kiro_crew/kas_workflows/step_transcripts.py` | Each step session's conversation and the model and effort level it runs on, kept in memory from the frames its process sends. |
| `src/kiro_crew/kas_workflows/project_root.py` | Which project directories a request may name. |
| `src/kiro_crew/kas_workflows/step_identity.py` | Re-exports the step identity caches from `src/kiro_crew/agent_sdk/kas_step_identity.py`. |
| `src/kiro_crew/agent_sdk/kas_workflows_driver.py` | The ACP pieces the package needs, behind the agent SDK boundary (`scripts/check_agent_sdk_boundary.py`): the query process, reject option, permission event, the question's no-answer reply, and re-exports of the ACP names the step transcripts and the turn-end check read (`turn_boundary`, `KIND_TURN_END`, `kiro_meta` and seven `UPDATE_*` kinds). |
| `src/kiro_crew/acp/workflow_sink.py` | The seam a runtime hands the frames its session demux cannot place through. |
| `src/kiro_crew/messaging/workflow_markers.py` | The human line a linked channel thread shows for a workflow marker row or event row. |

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
backend has none and its reader loop is unchanged. The reader loop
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
when `session/new` or `session/load` carries
`_meta.kiro.settings.workflows.enabled: true` (`chat.workflow_settings`). Kiro Crew
sends it for a dashboard chat only (`chat.wants_workflows`, a `dashboard` session
key), only on a runtime with a sink, and only while `chat_workflows_enabled()`
holds. Sub-agents, cron turns and task-runner steps never get it: KAS's steering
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
- A switched-off `session/new` carries no workflow key. A switched-off
  `session/load` carries `enabled: false` only for a session Kiro Crew last started
  or loaded with the surface on (`chat.was_workflow_session`), since KAS falls back
  to the value it saved at creation when the load states none. That record is in
  memory (1,024 session-id digests), so after a gateway restart a switched-off load
  carries no key and KAS uses the value it saved when it created the session.
- On every other harness the session request is the one it would be without
  workflows (harness-parity H13, [harness-parity.md](harness-parity.md)).

## The router

`router.get_router()` creates the one router on first use, which is when the first
Kiro Agent runtime is constructed. It holds the mirror and, in memory, which process
drives each run and each step session, which chat each parent ACP session belongs
to, each chat's approval-mode reader, `(agent, app)` reader, session binding and
session provider (all from `note_chat_session`, which every caller must give the
`(agent, app)` reader), the held approvals and questions, and two counters every
surface reads as its change key: `revision` (moved on every change a surface would
render) and `recipes_revision` (moved on `recipes_changed`).

Every run has a visible parent, the chat it belongs to:

- **Launch.** `launch_request` checks a launch against its bounds (the source
  against `MAX_DEFINITION_BYTES`, each field against `_MAX_LAUNCH_FIELD_CHARS`, the inputs
  against `MAX_LAUNCH_INPUTS`) and returns a `WorkflowLaunch`, or refuses with a
  `KasWorkflowError` whose text is safe to show. `start_in_session` sends
  `_kiro/workflow/new` and `invoke` for it on the chat's own process, naming the
  chat's ACP session as `parentSessionId`. The router stores no launch and writes
  no marker message, and no model prompt is sent for the launch.
- **Adoption.** A run the chat's model starts with `run_workflow` belongs to that
  chat through its `parentSessionId`, like a launched one: the turn named the
  chat's session before the model could start the run ("Which chat a run belongs
  to", below). A run's parent is fixed once known.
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
  woke.
- **Rows in the chat.** Each run end and each step note to the parent writes one
  `notice` row in the chat (`DashboardHooks.append_marker`), and each held ask
  posts one critical bell note (`DashboardHooks.notify`) that is marked read once
  the ask is gone. A linked channel thread echoes the reconnect and observe
  markers, any launch row (`Start workflow ... (launch <token>)`) a transcript
  still holds, and the notice rows as plain English lines
  (`workflow_markers.mirror_line`, `workflow_markers.event_line`), never with the
  token or the working directory.

### A step's request

The router answers a claimed step request in this order:

1. A request id over 256 characters is refused at once.
2. A `_kiro/userInput` question is held for a person; with no run owning the step
   it is answered with the no-answer reply.
3. A request on a step no mirrored run owns is rejected.
4. A command the request names (`policy.resolve_step_command`) is screened by
   `policy.deny_reason`: the effective deny set (Settings > Security opt-outs
   honoured, governance pins re-added), the sensitive-path check and the
   exfiltration audit, as the cron `command` field is screened. A match is
   rejected and never shown as a card.
5. A request with no option is rejected. A question on KAS's legacy permission
   bridge is held.
6. `router_gate` builds one identity event the way a chat turn builds it for the
   same engine: the step's `tool_call` frames, seen before its request, are parsed
   by the chat path's own parser into `StepToolCalls` caches, and the request is
   built into an event by the chat path's own builder. A request with no trusted
   identity is refused. The event then meets the chat turn's checks: the title and
   tool-input screen (`llm_helpers_parts.tool_approval.tool_input_screen`, which
   `policy.step_input_denial` shares with the chat path), the tool gate
   (`HookManager.on_tool_call`), the PreToolUse hooks and a moved Bot's held rules
   (`policy.step_gate`). The tool gate and the held rules judge the call as the
   chat's turn would and, when a profile is bound to the step's agent, again as
   that agent ("The step gate's inputs", below). The PreToolUse hooks are the ones a Kiro Agent turn of the
   step's agent fires on the chat's session, built and fired by one function,
   `agent_sdk.turn_pre_tool_block.turn_pre_tool_block`: the Hooks page's saved
   hooks, the user's `~/.kiro/hooks` files and the step agent's own spec hooks
   (none for Kiro Agent's own agents; the agent file's when the step runs the
   chat's agent or another Kiro Crew agent; a folder agent's after Turn on), with
   the call's own arguments and the step's ACP session as the spec hooks'
   session. The step's agent is the one the run's plan names
   (`RunMirror.step_agent`), and the chat's session is the provider its latest
   turn named (`note_chat_session`); before any turn named one, only the Hooks
   page's hooks fire. A step whose plan names no agent is refused, and so is one
   whose hooks cannot be read. A refusal is rejected; a held rule keeps the request for a
   person. A plan handoff (`_meta.kiro.toolId` `update_workflow`, no command) that
   passes these checks is held for a person whatever the chat's mode.
7. A person's earlier "Always" in this step session (`_step_grant_key`, at most 64
   per step and 512 step sessions) allows it once.
8. The chat's approval mode decides the rest: Trust (or a process-wide override)
   allows, Trust reads allows only a read-only shell command that runs no git, and
   Normal holds. An unknown chat or an unreadable mode holds. An auto-approval
   selects the request's allow-once option only, passes the name-grant check every
   auto-approve tier runs, and is written to the security event log first; a write
   that fails holds the request instead.
9. A held request waits on a card, at most 64 at once; past that it is rejected. A
   command the router cannot read is held too, and no mode answers it.

A person's allow meets every admission check again before it is sent, so a rule
added while the step waited still refuses it. "Always" on a tool is sent to KAS as
allow-once and recorded as the step grant above, so no rule persists in KAS that
would skip Kiro Crew's screen. On a plan the option the person chose is sent to KAS
unchanged and with no `_meta.kiro.consent` scope, so KAS saves an "Always allow"
as a session rule on the step session, which ends with the step. When a chat's mode
changes, `recheck_pending` decides the held tool approvals again under the new mode;
plans, unreadable commands, requests a held rule covers and requests a person is
answering are left alone.

`router_answers` keeps one claim per request from the moment the reader reads it.
Every answer is written through that claim with a check that runs under the
runtime's stdin write lock, so a request is written at most once. A Stop marks its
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
`run_in_tool_gate_pool` (the first judgement, and the second one of a deny a person
overrode) and one `mate_held_rules.held_for` call, all in
`dashboard/chat_turn/tool_approval.py`. Each input they pass, and what
`policy.step_gate` passes for it:

| Input | Chat turn | Step gate |
|---|---|---|
| The gate call | on the tool-gate pool; a full queue refuses unjudged (`hook_gate_busy`) | `permission_floor.refusal_for` on its own thread, with a gate built from the same config; one that cannot be built or consulted refuses |
| Title, `hook_gate_kwargs(event)`, `session_key` | the call's, under the turn's key | the same, under the chat's key |
| `agent`, `app` | the chat's agent alias and app (`slot.agent`, `slot._app`) | the same, from the reader the chat's turn gave `note_chat_session`; then, only when a profile is bound to the step's agent itself, that agent with no app |
| `resolved_agent`, `trust_reads`, `pre_tool_hooks_fire` | the agent that served the turn, the chat's Reads mode, true | none: each only lets the gate grant (the owner app of a first-party MCP grant, the read-only tier, a grant a hook held) and never refuses; a step is auto-approved only by the router's own Trust and Trust reads rungs |
| `deny_waivers` | the keys of a deny a person overrode | none: a step is never offered that override |
| `unattended_turn` | only on a monitor wake | always: a governance check that cannot be evaluated refuses |
| `held_for` | the turn's key and `agent=slot.agent` | the chat's key with the chat's agent, then, only when a profile is bound to the step's agent, with that agent; held when either holds |
| `_operator_confirms_call` | read by the own-child verbs rung and approve-for-me only | not read: a step has neither rung, and the gate's own confirm match only withholds grants |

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

A step whose chat the router holds no `(agent, app)` reader for, or whose reader
raises, is refused: its governance check cannot be evaluated. A request is claimed
only while its chat has a mode reader, and the call that gives one gives the
`(agent, app)` reader too, so this happens only when the reader was dropped at its
bound (1,024 chats) before the request or a held one's re-check was judged.
Review keeps this table: a change to the chat turn's gate calls or its `held_for`
call updates the table in the same change. No test pins it, because a test may not
read the turn's source.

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
run is running or paused on an ask for a person; nothing installs a hold yet, so
such a chat's process still expires on `session.timeout_secs`.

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
  sent nothing. `schedule_reattach` runs it in the background on an ordinary chat
  turn. `due_reconnects` names the chats due an automatic reconnect: at most one per
  chat every 120 s and three tries per loss; with `only` it names, and marks tried,
  only the chats given.
- `slots_driven_by(runtime)` names the chats of the unfinished runs routed to a
  process, alive or not, so it still answers when read at that process's death.
  With `due_reconnects(only=...)` it serves the dashboard's crash pass: after a Kiro
  Agent process crashes, the pass waits out KAS's claim on its runs (30 s, one beat)
  and reconnects only the chats that crash left with no process, since a reconnect
  of any other chat could start a process whose stale-run sweep claims the crashed
  chat's run first. A teardown the gateway chose, an idle expiry included, sends no
  reconnect. Nothing in this tree calls `due_reconnects` or `slots_driven_by` yet.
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

## Rewind guard

`chat.rewind_refusal(slot, message_ts)` answers the 409 body
(`code: rewind_workflow_running`) that refuses an edit of an earlier message while a
run launched at or after it is still live, a paused run included. A run whose start
time cannot be read counts as launched after the message, and a router whose rows
cannot be read refuses the edit too. The refusal lists each live run's id and name.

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
`test/test_kas_workflows_live_capture.py` folds the recorded run
`test/fixtures/acp_frames/kas/workflow-run-live.jsonl` through the mirror.
