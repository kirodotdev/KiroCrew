# Dynamic Workflows Module

## Overview

A **dynamic workflow** is one LLM-authored Python module that orchestrates several
Kiro Crew agents through ordered phases. The module declares a pure-literal `META`
dict and a single `async def workflow(ctx)` entrypoint; the engine validates it
statically, executes it in a restricted namespace under hard ceilings, and streams
a typed event journal that drives the UI, the chat `workflow_*` MCP tools, and
resume.

This module also provides Kiro Crew's shared orchestration substrate: run
identity, lifecycle state, event history, exact source, provenance, cancellation
binding, and the reusable definition library. `RunRegistry.has_pending_work_for`
provides a session-scoped, in-memory execution/terminal-handoff query for
conversation-completion notifications. A terminal run whose driver has not
exited still owns its handoff; no event or result snapshot is built for this
query. Python dynamic workflows are one
driver of that substrate. TaskRunner is another, stricter product layer: it uses
the common substrate but keeps its planning, approval, retry, test,
git/worktree, replan, persistence, and cleanup semantics.

The subsystem lives in `src/kiro_crew/workflows/` (16 modules, including `__init__.py`). This file is the
**frozen contract** those modules cite: `workflows/__init__.py` declares the `ctx`
Protocol and the event vocabulary and points here, `events.py` says the per-type
`data` field table lives here, and `validate.py` says never to relax a check here
without updating the invariant tests. See "Changing this contract" at the end.

Runnable illustrative scripts: [`examples/workflows/`](examples/workflows/README.md).

## Interface-first freeze

`workflows/__init__.py` is **deliberately implementation-free**: it declares only
Protocols, two exception classes (`BudgetExceeded`, `WorkflowStepInterrupted`), the `EVENT_TYPES` tuple, and the `WorkflowEvent`
dataclass. Its docstring states that importing it must have **no side effects**,
which is what lets every other module (and the conformance test) import the
contract without pulling in the gateway, a session manager, or a model.

`__all__` is the public freeze and is asserted exactly by
`test/test_workflows_conformance.py::test_all_exports_exact`:

```
WorkflowContext  Budget  CronPort  MemoryPort  LearnPort  KnowledgePort
BudgetExceeded   WorkflowEvent  EVENT_TYPES  AgentResult  Thunk
```

Two type aliases carry meaning:

| Alias | Definition | Meaning |
|-------|-----------|---------|
| `Thunk` | `Callable[[], Any]` | zero-arg callable returning an awaitable, the documented form for `parallel()` |
| `AgentResult` | `Union[str, dict, None]` | what `ctx.agent()` resolves to: validated dict (with `schema=`), free text, or `None` |

### Module layering

`test/test_workflows_architecture.py` (a stdlib AST scan) enforces the allowed
intra-package imports per module, so the direction cannot drift:

```
__init__, validate, dsl, schema, events, registry, store, step_transcripts,
agent_exec, agent_pool, preview, budget_watch   (leaves: no sibling imports, or __init__ only)
library                         (definition persistence; may import store, validate)
update_from_run                 (run-to-revision update; may import library, validate, registry;
                                 handed the service, never imports it)
guarded_remove                  (a save card's Undo: the remove under the definition lock;
                                 handed the service, imports it for typing only)
    ↑
context      (may import: __init__, validate)
    ↑
runner       (may import: __init__, validate, dsl, events, context, schema, registry, budget_watch,
              step_transcripts)
    ↑
service      (may import: validate, registry, runner, agent_exec, agent_pool, store, library, events,
              update_from_run)
```

The scan counts only relative sibling imports (`from .sib import …`, level 1).
An absolute `kiro_crew.workflows.*` import is outside it: `agent_pool` imports
`agent_exec` and `library` imports `store` that way, so the diagram's "leaves" are
leaves only in the relative-import sense the test checks.

The same test forbids the engine from importing `kiro_crew.dashboard.state` or
`kiro_crew.dashboard.ws` directly, so progress leaves the engine only through the
injected event sink. `agent_exec`, `agent_pool`, and `store` are **optional
adapters**, not engine layers. `runner.py` imports `kiro_crew.sel`, and
`runner_errors.py` (the run's failure texts, imported back by `runner.py`) the
`kiro_crew.security` redactors, inside `try/except ImportError`; both degrade to a
no-op audit and unredacted (still truncated) failure text, so the engine stays
importable standalone. `store.py` guards only `kiro_crew.config.loader.KiroCrewConfig`
that way (falling back to `config_dir()/workflows`); its `platform_compat`,
`windows_acl`, `atomic_write`, `config.paths`, `execution_context`,
`owner_only_files`, `pinned_fs` and `security` imports are hard dependencies.

`test/test_workflows_presence.py` additionally fails the build if any
`workflows/*.py` module is not imported by some `test/test_workflows_*.py`, so a
new module cannot land untested.

## The `ctx` DSL surface

`WorkflowContext` is a `@runtime_checkable` Protocol. The concrete implementation
is `runner._RunContext`, assembled per run. Every signature below is pinned
param-by-param (name, kind, default) and for async-ness by
`test_workflows_conformance.py::test_ctx_method_signature`.

### Inputs (the only clock and identity in scope)

| Attribute | Type | Semantics |
|-----------|------|-----------|
| `args` | `dict` | the run's arguments, from `workflow_run` / the HTTP body. The script gets its own deep copy, so editing `ctx.args` as scratch state never changes the args stored on the run, its `run_started` event, or what a rerun starts from |
| `now` | `str` | a **fixed run-start stamp** supplied by the caller |
| `owner_dm` | `str` | the owner's Slack DM target, the intended argument to `send_slack` |
| `budget` | `Budget` | token accounting (below) |

`now` is fixed for the whole run on purpose. `time`, `random`, `uuid` and
`datetime` are unreachable inside a script (see Sandbox), so `ctx.now` is the only
clock in script scope, which is what keeps the deterministic call order (and thus
the resume prefix) stable; a rerun that replays a prefix keeps the prior run's
`now` (see Resume and restart-subtree). The event journal's `ts` is separate: the runner stamps
each event from a HOST wall clock (`host_now_iso`, real UTC) so the journal records
when each event actually happened, while `ctx.now` stays fixed for the script. The
runner also uses `time.monotonic()` in **host** code for the wall-clock guard and
the run duration; none of these host clocks are exposed to the script, so a
workflow gains no new time capability.

`_RunContext` also exposes `agent_results` (`call_index -> result` for calls
already settled in this run). It is in `validate.CORE_CTX_SURFACE`, so a script may
read it. A value `ctx.agent()` returns is the script's own deep copy of the stored
result, so editing it in place does not change the result stored for that call, what
a rerun replays, or the record of the run a rerun came from. Two cases hand over the
stored value itself: a result that cannot be copied (one nested hundreds of levels
deep), and a value read from `agent_results`.

`owner_dm` doubles as the audit `runner` identity: the SEL records use `owner_dm or
run_id`.

> Open question: `WorkflowService` never passes `owner_dm`, so on the shipped
> gateway it is always the empty string and the audit `runner` field falls back to
> the `run_id`. A `ctx.send_slack(ctx.owner_dm, ...)` script would target an empty
> DM, though the surface check rejects such a script first because no host wires the
> `send_slack` port.

### Agent execution

```python
async def agent(
    self, prompt: str, *, label=None, phase=None, schema=None, model=None,
    agent=None, effort=None, cwd=None, session=None, nudge=None, backend=None,
    mcp_servers=None,
    memory=False,
) -> AgentResult
```

Semantics, from `runner._RunContext.agent`:

- **MCP servers (`mcp_servers=`).** A step on the default agent or the worker
  mirror carries only the servers its call names, Kiro Crew's own included
  (`automated_mcp_scope.step_execution`, a `mcp_bare` record bound to the step's
  key by `WorkflowScope.prepare(step_agent=...)`, its names checked against the
  spec of the dir the step starts in) when it names servers or starts
  on KAS. With nothing named on claude, codex or pi (the step's own backend,
  `mate_worker.subagent_start_backend`) it keeps every server, as with the preview
  off: those harnesses mount servers from their own config, which the gate cannot
  tell from Kiro Crew's. A step whose run's caller is narrowed keeps that narrowing
  there instead; on the default agent or the worker mirror, not for a Bot or a
  member, the run's reply key `mcp_servers_note` names the Kiro Crew servers it
  carries (`worker_mcp_selection.inherited_note`). A step on another agent keeps
  that agent's servers unless the call names some, and a step never has more
  than its run's caller. A call that names servers runs on a session of its own,
  never a warm pool worker. A named `session=` keeps the servers its first call
  set: a later call that names none reuses that record, and one with another list
  is refused `mcp_servers_fixed`, naming the session. A later list is compared with the
  first call's selection, not checked again in the later call's `cwd`. Limit: when the
  named session's process has died and a later call from another `cwd` builds it again,
  the new session reads that dir's spec. The rebuilt session keeps the first call's server
  names, so it never gains a server: the record's selection still switches off every
  server it does not name (`worker_mcp_selection.narrowed_spec`). But it takes that dir's
  own settings for each server, so a named server the dir does not declare, or mutes, is
  missing, and a tool the first dir disabled (`disabledTools`) can be present.
  The step author sees no refusal and no note; the call runs, and the model has no tools
  from that server. The turn's own re-bind (`prepare` without
  `step_agent`, which `WorkflowScope.prompt` runs after every step's prepare) keeps
  whatever record of the run's store the session already holds, a named agent's
  narrowed step included, so it never replaces a step's record with the run's; and a step that declares no server has
  nothing for the unattended first-prompt hold to wait for. Its first prompt
  carries the "not given" block (`WorkflowScope.prompt` builds it with
  `build_message`, whose block builder reads the record's own agent when the
  step names none); Crew's gate refuses a withheld server's call. The
  `workflow_run` reply names what a step on the default agent is not given
  (`automated_mcp_scope.run_reply_keys`, cut by `shown_names` and counted). This is the
  runtime fabric's: with it off, `WorkflowScope.prepare` binds the run's record as main does
  (`bind_session_execution`), a step passes no `step_agent`, and `mcp_servers=` is a
  `TypeError`; on, `prepare` calls `workflow_memory_fabric.bind_step`.

- **Subagent by default.** Each call gets its own fresh, isolated session, so
  parallel calls share no conversational state. Pass `session=<key>` to run in a
  named shared session instead (a stateful chain).
- Order of operations per call: increment the per-run agent counter (raises
  `BudgetExceeded` past the cap), check the budget ceiling, emit `agent_started`,
  run the call, record the result, invoke the checkpoint sink, emit
  `agent_finished`, write one SEL audit record.
- `call_index` is the 0-based ordinal of the call within the run; `agent_id` is
  `f"a{call_index}"`.
- `phase` defaults to whatever the last `ctx.phase()` set.
- `label` defaults to the first 40 characters of the prompt, cut after the
  whole prompt is redacted (`_fallback_label`; display only).
- With `schema=`, the call goes through `schema.run_with_schema` and resolves to a
  **validated** value, or `None` after bounded re-asks.
- **`BudgetExceeded` is the only exception `agent()` raises.** Every other failure
  is caught per call and resolves to `None`, with a bounded, redacted reason
  recorded in `agent_errors[call_index]` and on the `agent_finished` event's
  `error` field. A dead agent therefore does not fail the run
  (`test_workflows_runner.py::test_failed_agent_resolves_to_none_not_run_failure`).
  That holds for a non-string prompt too (a dict row, a number): the display
  label is built from `str(prompt)`, and the prompt reaches `agent_fn` unchanged
  inside the per-call `try`. The admitted wrapper (`agent_pool.admitted_agent_fn`)
  records `prompt_chars` as `len(str(prompt))`, measured before it takes a runner
  lane slot, so a non-string prompt cannot raise while the slot is held.
- Three distinguishable `None` reasons are recorded, because "no payload" alone
  makes a post-mortem impossible: `"agent returned no result"`, `"no schema-valid
  result after bounded re-asks"`, and an exception rendered by
  `describe_agent_error` (type + message, redacted then truncated to
  `MAX_AGENT_ERROR_CHARS` = 500, no traceback; a message that cannot be printed
  reads `<unprintable>`).

`label`, `phase`, `schema`, `model`, `agent`, `effort`, `cwd`, `session` and
`nudge` are all passed to the injected `agent_fn` in one `opts` dict, and `backend`
joins them only when the call names one, so a call without it keeps the fingerprint
it had. The shipped adapters read `session`, `agent`, `model`, `cwd`, `effort`,
`backend` and `schema`; `label` and `phase` are consumed by the runner for the
event stream; `schema` drives the runner's structured-output loop. A `schema=`
call's `opts` also carry the runner's own `_on_refusal`, added after the
fingerprint so a replay still matches: the adapters hand it each person-only
directive refused in a turn that returns (see "Person-only directives are
refused out loud" below).

`agent` is the agent spec the step's session runs. Unset, it is the run carrier's
template: each run start reads `workflow_memory.inherited_step_agent(execution)`
off the event loop and `WorkflowService._runner` hands it to both adapters as
`default_agent`, so a `workflow_run` from a custom agent's chat runs its steps,
and attributes their usage rows, as that agent, and the spawn gate vets that
agent. The `kirocrew` floor, a carrier bound to a member and an app's own agent
(its chat runs a launch copy no step session carries) and a template with no
user-level spec (one only a checkout declares) give no default, so those steps run
the configured pool agent. Such a step starts as the pool's agent when it claims
a queued warm-pool process and as the literal `kirocrew` when it cold-starts, so
`agent_exec.vet_step_spawn` asks `capabilities.spawn` about each of those names
(`agent_exec.unnamed_step_agents`; the pool's agent only while the warm pool is
sized or still holds a process, and never on the pooled `wf-pool:` leg or a
`backend=` step, which always cold-start) and refuses the step when the `agents` scope
leaves out either one. An unnamed step is never asked about as `""`, which the
scope does not read.

`effort` is the step's reasoning effort. Both shipped adapters
(`agent_exec.build_agent_fn`, `agent_pool.build_pooled_agent_fn`) hand it to
`get_or_create` as `reasoning_effort_override`, the same override `spawn_run`
passes, so it outranks the crew pin and the configured default. It must be one of
`kiro_crew.effort.EFFORT_LEVELS`; any other value fails the step
(`WorkflowEffortInvalid`) before a session is allocated. Unset (`None` or `""`)
passes nothing and the session resolves its effort as before. The override
applies when the step's session starts: the pooled adapter keys its warm
sub-pools on `(agent, model, cwd, effort)` so a reused worker always runs at the
effort the call asked for. A named `session=` chain starts at its first step's
effort, and each later step that names an effort pushes it onto the live session
through `provider.change_effort` before its turn, on whichever backend the chain
runs; a level the session does not offer (`accepts_effort_level` returns False)
is skipped as on a cold start, and a push that raises fails the step. A warm
reuse's `new_conversation()` re-applies the model but, except on claude, not the
effort, and a harness that takes effort as a per-session config option (KAS,
Codex) pushes it only at cold start, so the worker pushes its effort again
through `provider.change_effort` after each cheap reset; a push that raises takes
the hard-reset fallback, which cold-starts with the override, except a level
kiro-cli refuses (`AcpCommandRefused.command_refused`): the worker logs a warning and keeps
its conversation, because a cold start would only replay the level. There is no
run-level effort default.

`backend` is the harness the step runs on, named as `spawn_run(backend=)` and a
governance rule name it (`"kiro"` is Kiro CLI). A `"kiro"` runs where a Bot's Kiro
CLI pin runs: on KAS once this process recorded that kiro-cli's help names its v3
engine and KAS is selectable (`agent_sdk.backends.requested_kiro_pick`, the rule
`spawn_run(backend="kiro")` follows too), else on the Kiro CLI launch. Both shipped adapters hand it to
`get_or_create` as `backend_override`, the provider factory's per-session backend,
which also takes the session past the gateway's warm pool. A name this build cannot
select (unknown, or denied by policy) fails the step (`WorkflowSpawnRefused`) before
a session is allocated, rather than letting the factory move it to the floor
backend. Unset (`None` or `""`) passes nothing. A named `session=` is scoped to its
backend (`<name>@<backend>`), because a live session cannot change harness. With no
`model=`, the session's model comes from the default-model ladder scoped to that
backend, which is auto when nothing is pinned for it. The spawn and cwd gates and
the run's memory scope apply as to any other step. A step has nobody to ask, so on a
backend that runs without a guard of its agent's own file and that configuration does
not give (what the configured default, the member route or a bot's own pin gives the
run's chat or the step's own key; a backend the chat was created on is not one) it fails with `WorkflowSpawnRefused`. It is judged on the session it obtained,
before its first prompt (`judge_step_session`), as the agent that session really runs
(an unnamed step on a warm pooled process is the pool's agent) and on the planned
backend when the session names none. A warm pooled worker's fresh conversation for its
next step is judged the same way, against the configuration as it is then, before that
conversation's first prompt. A configuration that cannot be read fails no agent that
loses nothing, and gives no configured backend to one that does. On a refusal the task
that claimed the session gives back its lease. The step's own session is then closed,
the close shielded from a cancellation. A named session (`session=`) is never closed
here: its conversation and resume record stay, and its next step is judged again. On a
configured backend the step runs and the line the sub-agent rule writes is said once,
in the run's chat or, with no tab, the run's log (`_on_notice`).

`memory=True` makes the step load the memory group (preferences, stored facts,
history, episodes, memory index) whatever `agent.subagent_memory` says. Unset, the
setting decides in `WorkflowScope.prompt` (`inclusion.child_groups`): `full`
(default) loads it, `shadow` loads it and logs each memory block's size on the step's
first turn, `withhold` builds with `CHILD_GROUPS_WITHOUT_MEMORY`. Only a `True` adds
`memory` to the call's options, so a call that does not ask keeps its replay
fingerprint. Memory is injected when a session starts, so a named `session=` is scoped
to it (`<name>#memory`, after any `@<backend>`). The author turn always loads memory.

A step's text goes to the script, and the author turn's to the runner, so both
sessions read the rules a sub-agent reads (`sections.AGENT_READ_SOURCES`, by the
`runtime_source="workflow"` that `WorkflowScope.prompt` passes and by the session key).
There is no reply style, no order to print a diff, no `[OPTIONS: …]` rule, no card,
guide or monitor-loop route, and the AWS note is one line. One line keeps
`dashboard.preferred_language`, because a run's result is also shown to the person who
started it. See
[context management § 3](../../architecture/context-management.md#3-sub-agent-sessions-spawn_run).

> Open question: the per-call `nudge` dict is part of the frozen signature and
> reaches `opts`, but neither shipped `agent_fn` reads it, so today it has no
> effect. Either wire it or document it as reserved.

### Scheduling combinators

```python
async def parallel(self, thunks: list[Thunk]) -> list
async def pipeline(self, items: list, *stages: Callable) -> list
async def workflow(self, name: str, args: Optional[dict] = None) -> Any
```

`parallel` and `pipeline` delegate to `dsl.parallel` / `dsl.pipeline` with the
run's concurrency limit. `dsl.py` is a pure-asyncio leaf holding no agent or
gateway logic.

**`parallel(tasks)` is a barrier.** It runs every task concurrently, awaits them
all, and returns results in input order. A task may be a zero-arg thunk
(`lambda: ctx.agent(p)`) **or** an already-created awaitable (`ctx.agent(p)`);
both are accepted deliberately, because Python authors reach for the latter out of
`gather(*coros)` habit and a coroutine is not callable, which would otherwise turn
every task into `None`. A task that raises resolves to `None` and the call itself
never raises, so callers filter falsy entries. The runner records why in a `log`
event, `parallel task <i> failed: <reason>` (`pipeline item <i> failed: <reason>`
for a pipeline stage), with the reason bounded and redacted by
`describe_agent_error`; without it a run of all-`None` results would read
`finished` with no trace of the error. At most 20 such events are written per run, the last
saying further failed tasks are not logged, so a pipeline over thousands of bad
items cannot flood the event stream and its checkpoints. The one exception is
`BudgetExceeded`: it is held until every task has settled, so no sibling outlives
the run, then raised, so a run ceiling hit inside a fan-out still ends the run. An
empty list returns `[]`.

**`pipeline(items, *stages)` has no barrier between stages.** Each item flows
through all stages in its own chain, so item B can reach stage 2 while item A is
still in stage 1; wall clock is the slowest single chain, not the sum of the
slowest per stage. Stages are called `stage(prev, item, index)`, **arity-adapted**
(a 1-arg stage receives only `prev`); for stage 0, `prev` is the item itself. A
stage may be sync or async. A stage that raises drops that item to `None` and
skips its remaining stages, except that a `BudgetExceeded` is held and raised once
every chain has settled, as in `parallel`. Results come back in input order; with
no stages, the items are returned as-is.

Both take an optional `limit` at the `dsl` level (a semaphore); the runner passes
its `concurrency`.

**`ctx.workflow(name, args)` is contract-only.** `_RunContext.workflow` raises
`NotImplementedError`. In practice a script never reaches it: `workflow` is not in
`CORE_CTX_SURFACE` and the runner's pre-exec surface check rejects the script with
`where="validate"` unless the host wires a `workflow` port, which no shipped host
does.

### Concurrency: two bounds, both needed

`concurrency` bounds agent calls **run-globally**: `_RunContext` holds one
semaphore acquired around each model call, so every `ctx.agent()` in the run queues
on the same slots. Each `parallel` / `pipeline` invocation *also* builds its own
semaphore. Both exist because the combinator limit preserves per-fan-out shape but
does not cover nested or sequentially overlapping combinators, nor agent calls made
outside any combinator
(`test_workflows_resilience.py::test_concurrency_is_bounded_across_separate_combinators`).
The run-global slot is held only across the model call, so no thunk holds a slot
while waiting for another to release one.

With the runtime fabric on, above all three sits the gateway's agent budget ([session](session.md) § Agent
budget): `WorkflowRunner.run` takes one slot under `wf-run:{run_id}` before
anything else. The run is the child of the session that launched it
(`note_parent`), so a turn that waits on its run lends it its slot instead of both
waiting. The deadline starts once a slot is held, the one a step asks whether a usage
limit resets before the run must end included (`run_starts`). Each step key (`wf:`, `wf-pool:`,
`wf-unpooled:`, a named step session), and the `wf-author:` session a run started
from an intent authors in, is recorded as the run's child: one step
borrows the run's slot and each further one takes its own, in line at child
priority, behind a person's work. The run holds no slot ahead of a step, so a run
started from the dashboard (no launching turn to borrow from) never keeps a
person's chat waiting on slots no step uses. Its width (`concurrency`, else
`agent.workflow_default_width`, 16, clamped to 1..256; `DEFAULT_BUDGET_WIDTH` when
unreadable) sizes its warm pool, not a reservation. With the runtime fabric off
(`edition_locks.runtime_fabric_on`) the run is main's: no budget slot, a warm pool of
`concurrency` or 4 with no spare worker and no conversation made ahead (main's reset,
`build_pooled_agent_fn` reads the switch once per run), the shared runner lane (no lane
of its own), so a run with no `concurrency` is unbounded, and no `MAX_FANOUT_ENTRIES`
refusal. The steps' and pool workers' budget calls live in `workflow_memory_fabric`
(`note_run_child`, `relink`, `claim_turn`, `give_back`, `prepare_step`), imported only with the switch on.
A shared open on the chat's process that fails keeps the step's link to its run
(`claims_fabric.open_task_session`), so the dedicated start that follows borrows from the run, and so does the one that replaces
an open which took a process of its own.
A pool worker
(`_WorkflowSessionWorker`) holds its slot only while it starts or runs a task: it
gives it back when the task ends (`AgentBudget.give_back`) and claims it again,
as the run's child, for its next task. A reset that starts the session again (the hard
reset, a sandbox recycle) links it to the run first (`relink`), so the restart borrows the
run's slot and does not queue for one of its own. An idle worker that kept its slot could
hold every slot the run lends, so a worker of another identity, which the run
waits on, would queue forever.

A third bound sits beneath both when the service has a task admission attached
(`WorkflowService(task_admission=...)` / `attach_task_admission`): every
`ctx.agent()` call is a `workflow_agent` row admitted through the shared runner
lane (`taskq.adapters.runner`, § Agent execution adapters below). The lane's
bound is the LIVE effective cap the adaptive controller moves through
`SubagentManager.set_effective_cap`; the lane reads it as its ceiling, and a
RAISE reaches its parked waiters as a `RunnerLane.pump()` from the manager
(`agent.adaptive_concurrency_mode=fixed` pins the bound instead). So a pressure
decision lowers workflow fan-out together with the subagent queue, and live
workers never exceed `min(max_workers, lane.effective)`.

Two facts about that occupancy, and they pull in opposite directions. The lane's
count is its OWN against the subagent gate's: the shared ceiling bounds runner
entries and queued sub-agents separately, not their total. But it is SHARED
between the two runner consumers — the gateway attaches one `RunnerAdmission` to
this service and to the TaskRunner, and one admission owns one lane, so a
`ctx.agent()` call and a TaskRunner step compete for the same slots (the `lane=`
argument is the row's label, not a second gate). Since an admitted call holds its
slot for the whole model turn, a call whose row DESCENDS from a row already
holding a slot would wait on a release only its own ancestor can make; the lane
refuses that wait (`RunnerLaneSelfBlocked`, reported as a failed call) instead of
parking on it for ever, and refuses nothing else —
[taskq.md](taskq.md) § A descendant is never parked behind its own ancestor.

### Progress

```python
def phase(self, title: str) -> None   # frozen signature; returns a CM at runtime
def log(self, message: str) -> None
```

Both are **synchronous** and must not be awaited. `ctx.phase(title)` sets the
current phase (later `agent()` calls group under it) and emits `phase_started`;
`ctx.log(message)` emits `log`. At runtime each returns a stateless context
manager so both `ctx.phase("read")` and `with ctx.phase("read"):` work, because
LLM authors write both. The context manager is purely cosmetic grouping: `__exit__`
does **not** end the phase or restore the previous one; a phase persists until the
next `ctx.phase()` call.

### Budget

`ctx.budget` is a host-owned, read-only binding to the run's `Budget` object,
not a token count or a timeout. The caller supplies `budget_total` when starting
a run; a script keeps its own limits in local variables and inspects the budget
through `total`, `spent()` and `remaining()`. A budget-only authoring lint rejects
obvious replacement/deletion through the entrypoint parameter and its closures.
A read-only property on `_RunContext` enforces immutability at runtime, including
aliases, globals and helpers outside the lint's scope. The lint is an early
authoring aid, not the enforcement boundary or the host's port-availability check.
This protects the binding only; the `Budget` accounting API is unchanged.

```python
class Budget(Protocol):
    total: Optional[int]      # None => no ceiling
    def spent(self) -> int
    def remaining(self) -> float
```

`Budget` itself is a hard ceiling on what is charged to it, but nothing charges it
today, so a `budget_total` above 0 does not stop a run: a run that passes it is
warned once and keeps going (see the open question below). The concrete
`context.Budget` adds `would_exceed(cost=0)` and `charge(cost)`:

- `remaining()` is `math.inf` when `total is None`, else `max(0, total - spent)`.
  A script that returns or records that value gets `null` in the run record
  (see the strict-JSON note under `registry.py`), and the authoring prompt tells the
  model not to emit it raw.
- `charge(cost)` raises `BudgetExceeded` the moment cumulative spend **reaches**
  the ceiling (the comparison is `>=`, so a run cannot exceed the target), and
  clamps the stored counter to `total` so it never reads above it. The message
  reports the *attempted* spend.
- `runner._RunContext.agent` calls `budget.would_exceed()` **before** each call and
  raises `BudgetExceeded("budget exhausted before agent call")` if the ceiling is
  already reached, so `budget_total=0` fails the first call.

`BudgetExceeded` escaping the script is caught by the runner and becomes
`run_failed` with `where="ceiling"`. The same exception is raised by
`context.AgentCounter.increment()` once the per-run agent-call cap
(`DEFAULT_MAX_AGENTS_PER_RUN` = 1000) is reached, so a runaway fan-out lands on the
same terminal path; `parallel` and `pipeline` pass it on rather than resolving it to
`None`.

> Open question: nothing in the shipped engine calls `Budget.charge()`. The
> runner checks `would_exceed` before each call, but `spent()` stays 0 and
> `remaining()` stays at `total`, so that check trips only for a total of 0 or
> less, a script's `ctx.budget.remaining()`-based
> early-stop never trips and no `budget_update` event is ever emitted. Wiring
> per-call token cost into `charge()` is the missing half.
>
> Until that is decided, `workflows.budget_watch.BudgetWatch` measures and warns
> only. After each live (not replayed) agent call it adds an estimate of the call's
> tokens (characters of prompt and result / 4, at least 1, since the executors do
> not hand per-call usage back), and the first time the estimate passes
> `budget_total` it writes one `log` event, `budget_total N passed: about M tokens
> used so far (estimated from prompt and result size); the run is not stopped`,
> and a gateway warning. It never calls `charge()`, so `spent()`, `remaining()` and
> whether a run stops are unchanged; stopping the run is the open question above.

### ports native to Kiro Crew

Four Protocols, each `Optional` on `ctx` and `None` when the host did not wire it:

| Port | Methods | Wraps |
|------|---------|-------|
| `CronPort` | `ensure(name, *, cron_expr, workflow, **kw)`, `add(name, *, every_secs=None, cron_expr=None, workflow, **kw)`, `remove(name)` | `apps.cron_sdk.CronSDK` |
| `MemoryPort` | `get(key, default=None)`, `set(key, value)` | `MemoryStore` |
| `LearnPort` | `add(rule, scope="workspace")` | `learn.LessonStore` |
| `KnowledgePort` | `async search(query) -> list` | `knowledge.KnowledgeStore` |

All four are `@runtime_checkable` so the runner can duck-type wrappers; the
conformance test pins that property and each method signature.

Seven further primitives are **injected port functions** rather than Protocols, and
raise a clear `RuntimeError` naming the missing port when unwired:

```python
def nudge(self, *, idle_secs: int, message: str, max_cycles: int = 0) -> None
async def approve(self, prompt: str) -> bool
async def send_slack(self, target: str, text: str) -> None
async def send_message(self, channel: str, text: str) -> None
async def open_session(self, name: str = "", *, folder_id: str = "", agent: str = "", model: str = "") -> str
async def send_to_session(self, slot: str, message: str) -> dict
async def set_session_mode(self, slot: str, mode: str) -> dict
```

`ctx.nudge` is synchronous (it arms a loop and returns) and, like `phase`/`log`,
returns a no-op context manager at runtime.

**In the shipped gateway, `nudge` and the three session verbs are the wired
ports.** `WorkflowService` builds `ports = {"nudge": _nudge}` and, when the
gateway injects a `session_port`, adds `open_session`, `send_to_session` and
`set_session_mode` bound to the run id. A script referencing
`ctx.cron`, `ctx.memory`, `ctx.learn`, `ctx.knowledge`, `ctx.approve`,
`ctx.send_slack` or `ctx.send_message` is **rejected before exec** by the
surface check (below) rather than crashing mid-run. The port plumbing and its
tests (`test_workflows_native.py`) exist so a host can wire them.

**Session verbs act AS the launching session.** A workflow runs inside the
gateway and has no credential of its own, so the session port
(`dashboard/workflow_session_port.py`, `WorkflowSessionPort`) presents the run's
`session_key` as the caller of the same session-control verbs the
`session_create` / `session_send` MCP tools reach: `open_session` is
`session_control.create_session` (the new session is filed under the launching
session as its creator, inherits its workspace and trust posture, and obeys
`agent.session_control`), and `send_to_session` is `session_control.send_to_target`
with `via="workflow"`, so the target reads `[sent by session <launcher> via
workflow]`. No new signed caller type exists and the cron `ScriptContext` route is
untouched. On top of those verbs the port adds only:

- **A launching session is required.** An empty key, a `cron:` key, or a key
  resolving to an unattended slot (`cron-` / `workflow-`) is refused
  `no_launching_session`, so a system- or cron-started run cannot open sessions.
- **Only a persistent run opens or messages sessions.** `open_session` and
  `send_to_session` are refused `restricted_memory_mode` unless the run's own
  captured memory mode (`WorkflowScope.memory_mode`, the strictest it inherited)
  is `persistent`; a missing or unknown mode is refused too. A rerun keeps the
  prior run's mode while taking the rerunning session as its caller, so a
  persistent session rerunning an Incognito or Temporary run cannot move that
  run's content into a persistent transcript.
- **The session-control scope gate applies.** The verbs run in-process, so they
  apply `_private_caller_refusal`'s rule to the launching session themselves: an
  owner / Global caller passes, a crew member reaching a member-open surface
  (`member_admitted_to_scoped_surface`) is admitted creator-fenced
  (`caller_fenced=True`), any other caller bound to a private store is refused
  `member_scope_denied`, and an unreadable execution record is refused
  `member_identity_unavailable`.
- **A send reaches only sessions the launcher opened.** `send_to_session` always
  passes `caller_fenced=True`, whatever the scope gate decided, so even an owner
  launcher's run reaches only the sessions the launching session created (or,
  as for any fenced `send`, was handed) and is refused `not_creator` on any
  other, the person's own tabs included. One approval of a run therefore cannot
  start turns in sessions the run did not start, trust-mode ones included.
- **A mode stays or drops, never rises.** `set_session_mode` accepts `normal`,
  `trust_reads` and `trust`, ranked in that order, and refuses
  `mode_raise_refused` for a mode above the target session's current mode or
  above the launching session's own posture (`_trust` → `trust`, `_trust_reads`
  → `trust_reads`, else `normal`; a launching slot that closed or was replaced
  reads as `normal`, a conductor mode card trust (`_trust_card_scoped`) counts as
  any `_trust`, and a `_trust` that `approval_posture.trust_carries` withholds, on a
  job's wake that takes no grant, counts as none). So a session the person lowered stays lowered, and the
  mode write's `trust` arm, which also approves the session's pending tool calls,
  is never reached from a workflow: a request for the mode a session already has
  returns `unchanged` without running the write. A session holding a scoped
  trust grant (`_trust_scope`) is refused `trust_scope_active`, since ending that
  grant belongs to whoever armed it. The launcher ceiling is judged with
  no await between it, the target checks and the mode write, and once more after
  the write: a launching session lowered while the write suspends puts the
  session back to the launching session's mode and the call is refused. Any
  other mode, `yolo` included, is `mode_not_allowed`. The target
  passes `authorize_target` and must be a session the launching session created
  (`not_creator`); the change is the mode route's own slot-scoped
  `apply_approval_mode`, which leaves the process-global override and channel
  trust alone.
- **A `workflow-opened` sidebar tag** on every session `open_session` opens,
  applied through the auto-tag writer (`chat_auto_tag.apply_label_tag`) without
  claiming the auto-tag once-flag, so the session's first message still gets its
  project tag (when `dashboard.project_tags_enabled` is on).
- **`open_session` and `send_to_session` spend the run's agent cap.** Each call
  increments the run's `AgentCounter` and refuses with `BudgetExceeded` at the
  budget ceiling, exactly as `ctx.agent()` does, so a script cannot loop turns
  without bound.
- **A rerun that replays earlier calls cannot open or message sessions.** On a
  run with `replay_before > 0` (`rerun@N` with N > 0, or a restart that replays
  finished calls), `open_session` and `send_to_session` raise a `RuntimeError`
  naming the verb ("refused on a rerun that replays earlier calls") before any
  port call. The refusal is logged on the run's event stream; these lines are
  capped per run at the failed-task lines' limit, counted apart from them, the
  last saying further refusals are not logged. A refused call leaves after one
  loop turn, so a script that retries it in a loop cannot hold the event loop or
  flood the stream. The run record
  keeps no per-call proof of which sessions were opened or which messages were
  delivered, so replaying them could either send a message twice or report an
  undelivered one as sent. A fresh run, a rerun from call 0 and an edited rerun
  (`replay_before == 0`) run both verbs live.

Every admitted call and every refusal is recorded in the SEL under the launching
session as `workflow_<verb>` with the run id; session-control's own `create` /
`send` records are written as well. A refusal reaches the script as a
`RuntimeError` (`WorkflowSessionError`) naming the verb and the code.

`ctx.nudge` never arms AutoNudge directly. The workflow's `session_key` is
caller-influenced (workflow endpoints derive it from the `X-Session-Key` header),
so the port delegates to a gateway-injected `nudge_authorizer` that runs the same
`authorize_and_add_nudge` chokepoint as `POST /api/autonudge`: slot existence,
Slack routability, Discord allowlist plus current-session match, the message-length
limit, and the SEL audit. Without that indirection a workflow could spoof another
session's key and mint a loop on it. Every outcome (armed / skipped / denied /
failed / undetermined) is reported back into the run's event stream as a `log`
event, so an unarmed nudge is never a silent no-op. Arm tasks are bucketed per run
and drained before the terminal event, bounded at 10s, so outcome logs land inside
the stream contract (terminal events last).

## Run event stream

The event vocabulary is frozen in `workflows/__init__.py`; `events.py` builds
well-formed events, assigns monotonic `seq`, and does the JSON round-trip.

Envelope (exactly these five keys, pinned by
`test_workflows_conformance.py::test_event_envelope_keys_exact`):

| Field | Type | Meaning |
|-------|------|---------|
| `run_id` | `str` | the run this event belongs to |
| `seq` | `int` | monotonic from 0 within the run, contiguous |
| `ts` | `str` | wall-clock stamp; the runner stamps each event from a HOST clock (real UTC), distinct from the fixed script-visible `ctx.now`. `EventStream` takes an optional injected `clock` (the runner injects `runner.host_now_iso`; tests monkeypatch that host function) and falls back to the caller-supplied stamp when it is unset. Event journals already on disk keep whatever stamp their writer supplied; a load does not and cannot reconstruct a real wall-clock time for events recorded before the host clock existed |
| `type` | `str` | one of `EVENT_TYPES` |
| `data` | `dict` | per-type fields, below |

`WorkflowEvent.to_json()` **raises `ValueError` on an unknown `type`**, so an
off-contract event fails loudly instead of shipping. `from_json` defaults a missing
`data` to `{}`.

`EVENT_TYPES` is an ordered tuple of 11 values; `events.REQUIRED_DATA_KEYS` covers
exactly that set (pinned by
`test_workflows_events.py::test_required_keys_cover_exactly_event_types`).
`validate_event` rejects an unknown type or a missing required key; **extra keys
are allowed** so a journal stays forward-compatible.

| `type` | required `data` keys | Notes |
|--------|----------------------|-------|
| `run_started` | `name`, `args`, `script_hash`, `budget_total` | first event of every run. `name` comes from `META["name"]` (empty on the author-in-run and validation-failure paths). `budget_total` may be `None` |
| `phase_started` | `title` | from `ctx.phase()`, and from the runner's own `"Authoring"` phase; also an optional `phase_index`, the phase's 1-based ordinal in the run (counted by `EventStream`) |
| `agent_started` | `agent_id`, `label`, `phase`, `call_index` | `agent_id` is `a<call_index>`; also an optional `phase_index`, the ordinal of the phase the call runs in (0 when the call names its own `phase=` or runs before any phase) |
| `agent_progress` | `agent_id`, `turns`, `last_tool`, `elapsed_s` | from each live `ctx.agent()` call, on every executor path (`agent_exec.step_on_event` tells the runner's `_on_progress` each tool call the step starts, once per call id). `last_tool` is the call's display `title`, else its `tool_name`, redacted then cut to `PROGRESS_MAX_TOOL_CHARS` (80). On a harness that names a call generically first and sends its real title in a later `tool_call_update` (`refines_tool_call_titles`: claude), that refined title of the newest call replaces it, under the same bound and without counting a call; `turns` counts the tool calls started so far (every re-ask of a `schema=` step together); `elapsed_s` is seconds since the call started. Bounded per call: the first tool call is sent at once, a newer one when `PROGRESS_EVERY_SECS` (30) have passed since the last, by a timer if the step starts nothing more, and a pending send is cancelled when the call settles, so none follows its `agent_finished`. A replayed call emits none. It counts as run activity for the ceiling error's "no event for Ns". The run tree shows `last_tool` on a running row only; the task timeline and `workflow_result` leave it out |
| `agent_finished` | `agent_id`, `result_summary`, `ok` | plus an optional `error` (bounded, redacted; empty when `ok`). `result_summary` is `str(result)[:120]`, empty when the result is `None`. `error` is deliberately **not** in `REQUIRED_DATA_KEYS` so journals from an older build still deserialize |
| `log` | `message` | from `ctx.log()`, from authoring progress, from nudge outcomes, and from a `schema=` step's refused person-only directive (`agent a<N> "<label>": <refusal>`) |
| `budget_update` | `spent`, `remaining` | **builder exists, nothing emits it** (see the Budget open question) |
| `approval_requested` | `prompt`, `approval_id` | **builder exists, nothing emits it**; `ctx.approve` delegates straight to its port |
| `run_finished` | `result`, `duration_s` | terminal. `result` is the script's return value; `duration_s` is host `time.monotonic()` elapsed. For a TaskRunner run the driver passes it to `finish`: the attempt's age from `started_at` on the awake clock, as the watchdog reads it, taken when `finished_at` is stamped (a retry or resume starts again) |
| `run_failed` | `error`, `where` | terminal. `where` is one of `author`, `validate`, `ceiling`, `exec`, `interrupted`. On a wall-clock `ceiling` the `error` text names the agent call(s) still running and how long the run had been silent (e.g. `run exceeded 3600s; agent a3 "compose" still running, no event for 3540s`), or `no agent call in flight` when the run was stuck in its own code |
| `run_cancelled` | `reason` | terminal |

**Ordering invariants**, asserted by `test_workflows_runner.py` and
`test_workflows_authoring_eval.py` (G2): `run_started` is always first, exactly one
terminal event is always last, and `seq` is contiguous from 0. For the canonical
happy path the stream is `run_started, phase_started, log, agent_started,
agent_finished, run_finished`.

**Traces.** While `telemetry.traces_enabled` is on, `WorkflowRunner.run` opens the run's
trace root around everything the run does (`tracing/workflows.py`; spec:
[metrics](metrics.md), "Workflow runs"). The trace has a `workflow <name>` anchor, one
`phase <title>` span per `phase_started` (read from its `phase_index`), each live
`ctx.agent()` call as one turn under its phase, and a `workflow outcome <status>` marker.
A call replayed from a prior run streams no turn, so it emits no span.
`run_background` pins the turn that launched the run. The completion turn that
`workflow_startup`'s auto-turn starts joins the run's trace and links to that launcher;
a queued one, and a retry of either, carries `meta.workflow_run_id` for the drain to
hand over. Off, the runner opens no span.

`where` maps to a cause:

| `where` | Cause |
|---------|-------|
| `author` | author-in-run raised, or produced no valid script |
| `validate` | static validation failed, or the script references a ctx primitive this host did not wire |
| `ceiling` | wall-clock timeout, `BudgetExceeded`, or the per-run agent-call cap |
| `exec` | the script itself raised, a `BaseException` included (it is in the script's builtins); the background driver also marks the run `failed` on one, so a script's `BaseException` does not leave the run `running` with a Cancel that reports success on nothing. A cancel still ends the run `cancelled`; a process `KeyboardInterrupt` or `SystemExit` is recorded, then re-raised; a `GeneratorExit` (a coroutine being closed) is re-raised with nothing awaited |
| `interrupted` | the script returned, but a `ctx.agent()` step's turn was stopped from outside (`WorkflowStepInterrupted`); `error` is that step's error |

### Persistence of the stream

`events.serialize_events` / `deserialize_events` go through `json` only, never
`pickle` or `marshal`; `deserialize_events` rejects a non-array payload and
re-validates every event. This is a hard rule for the whole subsystem: run records
are JSON on disk and JSON on the wire.

## Sandbox and static validation

A workflow script is LLM-authored code, so `validate.validate(source)` runs before
any `exec`. It returns a `ValidationResult(ok, errors, meta)` and **never raises**
on a bad script (only if `source` is not a string). The runner re-validates
immediately before `exec` as defense in depth, so a future refactor that skips the
caller's validation cannot reach `exec` unchecked.

Static rejections:

- **No `import` / `from ... import`,** at all. Imports of `time`, `random`, `uuid`,
  `datetime`, `secrets`, `os` get a sharper message (determinism and egress), but
  every import is rejected regardless.
- **`FORBIDDEN_NAMES`:** `eval`, `exec`, `compile`, `open`, `input`, `__import__`,
  `__builtins__`, `globals`, `locals`, `vars`, `getattr`, `setattr`, `delattr`,
  `breakpoint`, `memoryview`, `classmethod`, `staticmethod`, `super`, `type`.
- **No dunder, private or introspection attribute access, and no dunder name access**
  (`().__class__`, `__builtins__`, `x._y`, `FORBIDDEN_ATTRS` — frame, code and
  generator internals such as `gi_frame` / `f_globals` / `tb_frame`, and `mro`;
  the coroutine drivers `send` / `throw`, which hand back the pending Future a ctx
  coroutine suspended on; the `Future` → loop accessor `get_loop`; and the event
  loop's out-of-sandbox capabilities `subprocess_shell` / `subprocess_exec` /
  `run_in_executor`),
  nor `.format` / `.format_map`, whose template is interpreted at run time. One
  predicate (`_attr_reason`) judges an attribute node, a format-string field and
  a class-pattern keyword (`MatchClass.kwd_attrs`, a plain string rather than an
  attribute node) alike.
- **Shape:** a module-level `META` assigned a **pure literal** dict
  (`ast.literal_eval`; both `META = {...}` and `META: dict = {...}` are accepted),
  and an `async def workflow(ctx)` entrypoint whose first parameter is named `ctx`
  (positional-only `def workflow(ctx, /)` is fine). A plain `def workflow` is
  rejected with a specific error. The runner calls `workflow(ctx)` only, so any
  further parameter, positional or keyword-only, must have a default
  (`*args` / `**kwargs` are fine); one without is refused by name.
- **Size:** `MAX_SCRIPT_BYTES` = 262144 bytes of UTF-8. A source holding an unpaired
  surrogate (JSON allows `"\ud800"`) cannot be encoded at all, so it is a
  validation error, `script contains an unpaired surrogate character`, rather than
  a `UnicodeEncodeError` the routes would turn into a 500.
- **Undefined names** (`_check_undefined_names`, via `symtable`): any referenced
  global that is not a safe builtin, not `ctx`, and not bound at module level is
  reported, so a script using `json` or an unlisted exception type is caught at
  authoring time instead of dying mid-run with `NameError`. Conservative by design:
  only names the symbol table marks as referenced-global-and-never-assigned are
  flagged, and walrus / `global` bindings are treated as bound.
- **Compile-stage syntax errors**: `ast.parse` only parses, so `validate` also
  compiles the parsed tree (nothing runs). `return` / `await` outside a function
  and a `nonlocal` with no binding are reported as `syntax error: ...`; the runner
  compiles the same way, so each such script would fail at `exec`, and
  authoring regenerates it instead of launching a run that cannot start.
  These errors are also kept apart as `ValidationResult.compile_errors`. A run
  (`start`, `author`, `rerun_subtree`) refuses them like any error; a save path
  (`save_definition`, `update_definition`, `promote_run_definition` and the
  workflow save/update change card) checks only `save_errors`, so it saves such a
  script, and the reply carries them as `warnings` with a log line.
- **Module-level `class` statements** (`_class_statement_errors`): a `class`
  statement compiles, but building a class at run time needs the
  `__build_class__` builtin, which the sandbox namespace does not have. At module
  level the statement always runs, so such a script would pass every other check
  and die at `exec` with `NameError`. `validate` reports each one with its name
  and line and keeps it in `ValidationResult.compile_errors` with the
  compile-stage errors: a run refuses it and authoring regenerates the script; a
  save path keeps saving it and returns it as a warning. A `class` statement
  inside a function or a branch fails only when that path runs, and is not
  reported.
- **DSL-contract misuse** (`_DslContractVisitor`). These are structurally legal
  Python, so the security pass and the name pass both wave them through; only a
  contract-aware pass catches them. A type checker would too, but mypy is not
  importable in the sandboxed runtime, so this deterministic AST lint is the
  enforceable gate, and it runs at authoring time so a bad script regenerates
  instead of failing mid-run:
  - `await ctx.phase(...)` / `await ctx.log(...)` / `await ctx.nudge(...)`, because
    those are synchronous.
  - `with ctx.<m>(...)` for a known async `ctx` method (`agent`, `parallel`,
    `pipeline`, `workflow`, `approve`); other attribute names are left to the ctx
    surface check. `async with ctx.<m>(...)` is rejected for every known `ctx`
    method, `phase` / `log` / `nudge` included.
  - inline dereference of a nullable awaited result:
    `(await ctx.agent(...)).get(...)` or `[...]` or `.attr`, for `agent`,
    `parallel`, `pipeline`, `workflow` and `approve`. Binding to a variable first
    and guarding is the correct pattern and is intentionally not flagged.
  - assignment to or deletion of the workflow context's `budget` binding,
    including annotated/augmented assignments, unpacking and loop targets. The
    budget-only authoring aid is independent of the host-surface check and
    supports positional-only workflow entrypoints. Nested helpers' own parameters
    and locals (including assignment, exception and loop targets) are unrelated
    state; closures and `nonlocal ctx` still refer to the nearest enclosing
    binding. Global/module references are ambiguous and rely on the runtime
    read-only property, like other aliases. No runtime binding, control-flow or
    alias inference is attempted; legitimate module-owned `ctx.budget` writes
    remain legal. Budget reads and mutations of script
    data such as `ctx.args["stage"]` remain allowed. The diagnostic directs the
    author to the caller's `budget_total` or a script-local variable; the existing
    bounded authoring loop can then request a corrected script before execution.

The runtime half of the sandbox is `context.build_safe_globals(ctx)`: the script is
`exec`'d with a `__builtins__` built from exactly `validate.SAFE_BUILTINS` plus
`ctx`. `__import__` is deliberately absent, so an `import` statement fails at run
time even if one slipped past the AST pass, and there is no filesystem or socket
capability in scope. `SAFE_BUILTINS` is a set of value and collection builtins
(`len`, `range`, `sorted`, `dict`, `isinstance`, and the like) unioned with
`SAFE_EXCEPTIONS`, a set of pure exception classes so ordinary `try/except
Exception` works. Exception classes grant no capability, which is why they are
safe to expose. Those two frozensets are the single source of truth shared by the
validator and the exec namespace, so there is deliberately no second copy of the
allowlist to drift.

`test/workflows/malicious/*.py` is an adversarial escape corpus; every file in it
must be statically rejected
(`test_workflows_malicious.py::test_every_malicious_script_is_rejected`). New
escape ideas are added by dropping a file in that directory. If a case in that
corpus or in `test_workflows_invariants.py` flips from red to green because a check
was loosened, that is a sandbox regression, not a fix.

### Host-aware surface check

`validate` cannot know which ports a given host wires, so the runner calls
`validate.check_ctx_surface(source, available)` at the exec boundary with
`CORE_CTX_SURFACE | {wired port names}`. `CORE_CTX_SURFACE` is the always-available
set: `agent`, `parallel`, `pipeline`, `phase`, `log`, `budget`, `args`, `now`,
`owner_dm`, `agent_results`. A reference to anything else fails the run with
`where="validate"` and an error listing the available surface, instead of crashing
mid-run with `RuntimeError("... no ... port wired")`.

The host check conservatively walks the entrypoint body and nested functions,
skipping a helper whose own parameter shares the context name (for example,
`def read(ctx): return ctx.get("k")`, called with a dict). It does not infer
ownership from module assignments, `global` declarations or helper-local stores:
these cannot suppress an unwired-port diagnostic, even when a binding is in an
unexecuted branch. An available attribute such as `budget` remains allowed here;
write protection belongs to the separate budget lint and runtime property.
This preserves the host check's existing limits: helper-local methods outside
the available surface can be conservatively rejected; helpers receiving the real
context through their own parameters are under-enforced. The host walk reads the
context name from the first positional parameter, positional-only included, so a
`def workflow(ctx, /)` entrypoint gets the same host-surface check as
`def workflow(ctx)` and the plan preview draws it the same way.

## Structured output (`schema=`)

`schema.py` is a dependency-free validator for the JSON-Schema **subset** the DSL
actually uses. Kiro Crew's provider layer has no native schema enforcement and the
runtime ships neither `jsonschema` nor a JSON-Schema-consuming pydantic path.

Supported: `type` (`object`, `array`, `string`, `integer`, `number`, `boolean`,
`null`, or a union list of those), `properties`, `required`, `items`, `enum`.
Unknown keywords are ignored, so a richer schema still validates on the parts this
understands. `bool` is explicitly **not** an `integer` or `number`, and an `enum`
member matches a `bool` only when it is a `bool` too. A float with no fractional
part (`3.0`) is an `integer`, as in JSON Schema, and `ctx.agent` returns it as
the `int` `3`.

`parse_json(text)` is tolerant of the two shapes a model actually returns: a
fenced ` ```json ` block, and JSON wrapped in prose. Prose recovery delegates to
the shared `llm_helpers._extract_json_of_type` scanner (stdlib `raw_decode` over
successive `{` / `[` offsets), so a stray brace or bracket in the prose does not
corrupt recovery, and a prose-wrapped array still yields the outer array, not an
inner object. A reply that ends inside its JSON value (cut at the output limit)
is a parse failure, never its first complete nested element.
When the text up to the first later fence is not JSON, a fenced
reply whose fence body opens with one JSON value followed only by the closing
fence parses to that value, so a string field holding its own code block is not
cut. `coerce_and_validate` derives a prefer predicate from the schema's
container `type`, so an object schema selects the object even when stray prose
parses as an array first (and vice versa); two *different* candidates of the
preferred shape refuse the guess and count as a parse failure, feeding the retry
loop. It never `eval`s.

`run_with_schema(produce, prompt, schema, retries=DEFAULT_SCHEMA_RETRIES)` drives
the loop: the prompt is augmented with the serialized schema and a JSON-only
instruction, and on malformed or invalid output the model is re-asked up to
`retries` more times (default 2, so 3 attempts total) with the validation errors
appended so it can self-correct.

**A schema violation is not a run failure.** After the bounded retries,
`run_with_schema` returns `None`, `ctx.agent()` returns `None`, and
`agent_errors[call_index]` records `"no schema-valid result after bounded
re-asks"` while `agent_finished.ok` is `False`. Distinguishing that from an
exception matters: it means the model answered but never matched the schema, which
is a prompt or schema problem, not an infrastructure one. The script is expected to
None-guard, and `validate` rejects the inline unguarded dereference.

## Ceilings

| Ceiling | Constant | Value | Behavior at the limit |
|---------|----------|-------|----------------------|
| Wall clock per run | `runner.DEFAULT_RUN_TIMEOUT_SECS` | 3600s | `run_failed` with `where="ceiling"`; `error` starts with `run exceeded <N>s` and names the still-running agent call(s) and the silence, e.g. `run exceeded <N>s; agent aN "<label>" still running, no event for <M>s` (or `run exceeded <N>s; no agent call in flight, no event for <M>s`); the `RunResult.error` is `"timeout"` and `RunResult.terminal_error` (forwarded to the registry snapshot) holds that enriched text |
| Wall-clock bounds | `MIN_RUN_TIMEOUT_SECS` / `MAX_RUN_TIMEOUT_SECS` | 60s / 21600s (6h) | a caller value is clamped into the range |
| Agent calls per run | `context.DEFAULT_MAX_AGENTS_PER_RUN` | 1000 | `BudgetExceeded` -> `run_failed`, `where="ceiling"` |
| Tool calls per agent step | `agent_exec._MAX_TURNS_PER_STEP` | 200 | `stream_and_collect` stops reading the turn at the next call and `StepStopWatch` fails the step as `max_turn_requests`, so its cut-off text is never the result; prevents an infinite tool loop from prompt injection. A step that goes on after Kiro's per-user limit refused it counts on from the calls it made |
| Token budget | `budget_total` per run | caller-set, `None` = unbounded | above 0: one `log` warning once the estimate passes it, the run keeps going; 0 or less: `BudgetExceeded` -> `run_failed`, `where="ceiling"` |
| Script size | `validate.MAX_SCRIPT_BYTES` | 262144 | validation error |
| Schema re-asks | `schema.DEFAULT_SCHEMA_RETRIES` | 2 | result is `None` |
| Tracked runs in memory | `registry.DEFAULT_MAX_RUNS` | 200 | the **terminal** run that ended longest ago is evicted (runs a restart loaded go first, oldest admitted first); a running run is never evicted |
| Persisted agent-error text | `runner.MAX_AGENT_ERROR_CHARS` | 500 | truncated after redaction |
| Persisted run-error text | `runner.MAX_RUN_ERROR_CHARS` | 2000 | the script's or the author's exception, redacted then cut; a repr that raises is stored as `<Type>(<unprintable>)` |

`clamp_run_timeout(value, default=...)` is the one door to the wall-clock ceiling.
`None`, non-numeric, and non-positive input fall back to the default, so a bad or
zero value can never remove the ceiling, and any accepted value is floored at 60s
(a run needs time to author itself) and capped at 6h. The service default comes
from config `agent.workflow_run_timeout_secs`; a per-run `timeout_secs` overrides
it for that run only, through the same clamp.

The wall-clock guard uses `asyncio.wait({task}, timeout=)`, **not**
`asyncio.wait_for`: with `wait_for`, a timeout that races task completion can leak
the inner `CancelledError` to the caller. With `wait` the loop never cancels for
us, so the runner owns the cancellation and always converts a timeout into a clean
`run_failed` (`test_workflows_runner.py::test_timeout_never_leaks_cancellederror`).
`run()` takes one `time.monotonic()` deadline when it starts. The in-run author
step (`intent` + `author_fn`) waits under that deadline through the same guard, and
`_exec_validated` waits on the script for only what remains of it, so authoring and
execution together never exceed `timeout_secs`. A hung author ends as
`run_failed(where="ceiling")`, and a caller cancel during authoring returns
`error == "cancelled"` with `run_cancelled`, as it does mid-script.

**The ceiling is a backstop, not a data-loss event.** Every terminal path (ceiling,
cancel, budget, script crash, success) returns the `agent_results` and
`agent_errors` collected so far, and each call is checkpointed onto the run record
as it settles rather than only after the run ends
(`test_workflows_resilience.py`). Without that, a run killed at the ceiling would
write `agent_results: {}` and discard every payload it had already paid for.

On a **caller cancellation** the runner cancels the in-flight script and drains
it before emitting `run_cancelled`, as on the timeout path. Cooperative cleanup
and checkpoints settle before the terminal event, and cancellation exceptions are
consumed. After the initial cancellation, the runner shields and repeatedly drains
ordinary script cleanup, the pre-terminal hook, and background completion cleanup;
further cancel requests cannot cancel their awaited work. Cleanup exceptions are
retrieved without replacing an already-selected timeout, failure or cancellation.
A successful script return alone does not commit success: the pre-terminal hook
reports any caller cancellation it observes after draining, and the runner emits
one `run_cancelled` instead of `run_finished`, without rerunning the hook. Publishing
a terminal event commits the outcome. During subsequent background completion
cleanup, registry cancellation returns false even while the final registry status
is pending; direct shutdown cancellation still drains cleanup without rewriting
that event. Both paths depend on adapters cooperating with cancellation; they do
not forcibly terminate Python code that ignores cancellation. A terminal status
must not be published merely because a cleanup deadline elapsed while owned work
is still executing.

## Run registry, persistence, and resume

### `registry.py`

`RunRegistry` is an in-memory, **loop-affine** bounded-LRU store of `RunHandle`
records: all mutation happens on the gateway event loop, so no locks are needed,
and snapshots handed to callers are plain JSON-serializable dicts, never the live
objects (in particular never the `asyncio.Task`).

Strict JSON, not just Python-serializable: `kiro_crew.strict_json.json_portable` replaces
every non-finite float (`inf`, `-inf`, `nan`) with `None` where script or agent
values enter the record -- `EventStream._emit` event data, the terminal
`result`, per-call `agent_results`, and the terminal merge of the runner's
returned per-call results -- and on `from_store_json`, so a run stored
by an older build loads clean. Python's `json` writes those floats as the bare
tokens `Infinity`/`NaN` and reads them back, but the dashboard's `JSON.parse`
rejects the whole snapshot ("Could not load snapshot") while the run itself
succeeds. `None` matches what a browser's `JSON.stringify` writes.

Event data and the terminal `result` go one step further through
`kiro_crew.strict_json.json_plain`: a value `json` cannot write at all (a set, a
date, any object) becomes its `str`, and so does a dict key that is not a string,
number, bool or `None` (a tuple). Without it a set in the result would make every
`GET /api/workflows/runs/{id}` a 500 while the store's `default=str` wrote the
text, and a tuple key would fail every checkpoint, so a restart would read the
last "running" checkpoint back as `failed: interrupted` and lose the result. A
value `json` already writes is returned as the same object, and a mapping whose
text key would collide with another key, as Python or as the JSON key it is
written as (the text `"1"` and the number `1`), becomes its `str` whole, so no
entry is dropped. The built-in Workflows app's `/run` handler returns its result through
`json_plain` too.

`RunHandle` holds `run_id`, `name`, `status`, the growing `events` list, `result`,
`error`, `author`, `session_key`, `source` and `source_is_original`, `args`,
`agent_results`, `agent_errors`, `agent_fingerprints`, the frozen
`execution_context` and `memory_mode`, the host fields (`driver`, `source_format`,
`task_id`, `capabilities`, `completion_injection`), the fallback-slot
`fallback_title` / `fallback_folder_id`, exact saved-definition provenance,
optional `derived_from` ancestry, the launch limits `timeout_secs` and `budget_total` and the `admitted_at`
epoch (stored, and read back as `None` from an older record that lacks them), and the driving `task`. Statuses: `running`, `paused`, `finished`,
`failed`, `cancelled`; `running` and `paused` are active states.

Two distinct serializations:

- `snapshot(include_events=, include_result=)` is the **UI view**. The compact
  form (`include_events=False, include_result=False`, what `list()` builds) adds
  derived live progress (`phase` from the last `phase_started`, `last_log` from
  the last `log`) plus `partial_result_count` / `agent_error_count`, and omits
  the `result` payload — a finished run's result can be hundreds of KB, so it
  rides only on the detail view, exactly like `events` and `source`. The full
  form adds `result`, `events`, `source`, `partial_results`, `agent_results` and
  `agent_errors`.
  The derived progress and `ended_at` are walked from the events once per
  change: a later snapshot of a run whose event list, its length, its last event
  and the run's status are unchanged reuses that walk, so a list poll does not
  walk every retained run's events again.
  The `on_done` completion snapshot keeps `include_result=True`, so
  result-to-chat injection is unaffected. Partials are keyed on
  **status**, not on `result is None`: a run can finish and legitimately return
  `None`, and a running run has no result yet, so neither lost anything and
  reporting partials for them would mislead the reader and resend every payload on
  every poll. A **finished** run additionally exposes its settled per-call outputs
  — `agent_result_count` in the compact form and `agent_results` (the payloads) in
  the full form. This is additive and status-keyed: `partial_results` stays the
  failed/cancelled channel so a run never reports both, an active run omits both
  (it is still accumulating), and the exposure is a factual record of the calls
  that settled, not a claim the run produced a validated business artifact. A
  failed or cancelled run's `partial_result_count` and `partial_results` leave out
  a call with an entry in `agent_errors`: it keeps its slot in the stored
  `agent_results`, which reruns replay, but it settled nothing worth preserving, so
  the "preserved" count never includes a call the failed count also names. A
  finished run's `agent_results` stays a record of every call, a failed one as
  `None`. The
  `workflow_result` MCP projection includes these outputs through the same
  recursive redaction as the aggregate result and errors. It sends a finished
  run's result once, as `result`: its `run_finished` event goes out without the
  copy of the result it holds, unless that copy differs. The completion message
  names the recorded-call count and this field, and explicitly separates a
  returned workflow function from verified required artifacts.
- `to_store_json()` / `from_store_json()` is the **durable** round-trip of the
  complete run. `from_store_json` demotes a stored `running` run to `failed` with
  `"interrupted: gateway restarted while running"`, because it can never resume in
  a new process and would otherwise wedge the registry as a zombie that eviction
  refuses to reclaim. The load keeps each run it demotes, and the dashboard
  startup calls `notify_runs_ended_by_restart` once it publishes the service, so
  the chat that launched the run gets the failure through the normal completion
  notice. The load writes the failed status back, so a later boot never
  notifies the same run again. A restart, an update or a plain stop leaves the
  run in the same state as a killed gateway: a run whose step the stop cuts stays
  stored `running` (`RunRegistry.begin_shutdown`, called by every stop path through
  `interrupted_job_turns.record_stop`, or the stop signal), so the next start tells
  its chat. Told by the stopping gateway, the chat's turn would die with it. A run
  that finished, one a person cancelled, one no record was ever written for, and an
  Incognito or Temporary run, which no store holds, settle at once as before.
  Snapshot `ended_at` is the terminal event's timestamp; if a nonactive run
  has none (a restored interruption or driver exception), it uses the last
  recorded event as the latest known activity. This fallback remains unchanged
  across restarts. An active (`running`/`paused`) run without a terminal event,
  or any run without events, reports `None`.

Before each model turn, authoring, pooled workers and named sessions publish the
ordinary strict transport identity for their acquired key. The run itself owns
one frozen `execution_context` in `RunHandle` and its ordinary JSON checkpoint.
Service admission captures it once off-loop before admission and passes it into
the handle before initial registration. A supplied carrier bypasses parent reads;
later awaits and parent closure cannot change its routing. Workers receive that
same record; no protected workflow binding or hidden private payload copy exists. Status,
result and mutations retain ordinary caller, owner/app and governance checks.
Scope admission snapshots stricter live gateway restrictions and inherited modes
before capture awaits, then combines them with the captured mode. Its live policy
port does not read persisted parent records; an absent parent cannot invalidate an
owned carrier, and invalid retention inputs still refuse admission.

The carrier freezes the member ID, store ID, namespace, template, app and privacy
mode. Reruns use the prior handle's carrier even if the parent closed, and combine
its mode with any stronger requesting mode. Incognito and Temporary runs stay in
memory and never write source/events/results through the checkpoint store.
Their agent calls use storeless task admission over the same live lane and
resource-pressure checks. Call parameters, failure details and dependency waits
stay in memory; cancellation releases the shared slot without a durable task row.
Incognito may read memory; Temporary suppresses reads. Both refuse learned-memory
writes. Missing or malformed member identity is an error, never Global fallback.
Admission still checks gateway closure before and after awaited registration and
never launches an unreturned run.

`mark_terminal` is idempotent: only the first terminal transition counts. Its async
counterpart is used by live workflows and host drivers; it drains queued checkpoints,
flushes the selected outcome, then fires `on_done` (result-to-chat injection). The
in-memory terminal status is visible before that durable flush and callback complete,
so tests asserting delivery wait for a callback-owned signal with a bounded timeout
rather than sleeping after observing terminal status.
`record_event` fans out to `on_event` (live WS push). Dynamic workflows keep that
callback synchronous and queue an owned async checkpoint every fifth event; authored
source publication uses the same queue. The synchronous `ctx.log`/`ctx.phase` contract
and immediate in-memory agent-result settlement are unchanged. `record_agent_result`
does not force a separate write: durability rides the five-event cadence plus the
terminal flush. A hard gateway kill can lose payloads no flush has covered yet.
A checkpoint queued while none of the run's writes is in flight copies the run
record at once and writes that copy in turn, even if a newer checkpoint follows.
One queued while a write is in flight copies the record only once it holds the
run's write lock and is still the newest, so one that a newer checkpoint
replaced while it waited copies nothing. Every copy a checkpoint builds is
written.
A raising `on_event` / `on_done` subscriber is swallowed.

Dynamic registration and host registration both await off-loop eviction and initial
persistence before returning the identity. Cancellation drains admission before
removing its partial run; no driver is launched for an unreturned identity. Source,
intent and subtree-rerun entrypoints recheck gateway admission after this new await;
a closed gate deletes the unlaunched run and returns the existing admission error.
All permitted persistent writes use the existing per-run
snapshot/generation/lock path. Tests simulating an orderly restart await the
background driver's terminal flush before constructing the replacement service;
a terminal status in RAM alone is not a durable-completion barrier. A delayed-write
regression pins this distinction without weakening the restored-source checks.
Repeated cancellation drains owned writes and deletes
before propagating. Terminal persistence cannot reinterpret the outcome already
selected by the runner, and completion injection waits for that flush attempt.
A failed save is not silent: directory preparation, serialization and temporary
write/replace failures propagate from the store (after cleanup is attempted) to
the registry. Their diagnostics contain only exception types, not private paths
or payloads. A fixed, sanitized storage message is included in
the run snapshot's `error` alongside any execution error, in completion messages
(including a finished run), and in the run detail's `ErrorNotice`. It tells the
operator to copy needed results before restart and check storage access/space.
For non-failed runs with the backend's `error_code=workflow_checkpoint_failed`,
the shared run tree renders a localized checkpoint summary and a closed-by-default
diagnostic disclosure, not a clipped English backend sentence. The code is emitted
only for a pure checkpoint error, never inferred from status or English prose;
execution/cancellation errors and unknown legacy codes retain their original text.
The full sanitized, credential-redacted diagnostic remains readable on
expansion and accompanies the notice's agent hand-off as a system report, not
an invented HTTP failure. Execution failures retain their separate presentation.
Execution status/result remain distinct from this live durability health. The
next successful checkpoint clears only the storage message; no separate retry
timer or durable-ack guarantee is introduced. Synchronous registry APIs remain
for standalone compatibility, not live workflow callbacks.
Startup inventory is not best effort: both service construction paths propagate
store-open/load/directory-enumeration failures rather than publish an empty
registry and reset the legacy ID floor to zero. Missing directories on first
boot are empty only when their nearest existing ancestor is a directory. This
also checks Windows path-not-found errors beneath a plain file, rather than
mistaking that broken inventory for a first boot. An unreadable or non-directory
inventory is an error.

The trusted host lifecycle follows the same off-loop persistence rule. Its
service methods mutate loop-affine handles and event streams on the event loop, then
await async registry checkpoints for registration, binding/rebinding, source updates,
status transitions, throttled events, terminal flushes, and deletion. Each checkpoint
snapshots the handle on the event loop, then moves only the durable write through
`asyncio.to_thread`. TaskRunner plans can reach the 256 KiB request ceiling, so no
host lifecycle checkpoint may stall the gateway event loop or move live registry
state across threads. Cancellation drains an in-flight registration write before
asynchronously deleting the partial run, so a late atomic replace cannot resurrect an
identity that was never returned to its host driver.

The read handlers extend the same rule to the response path: the run list, run
detail, and definition list/get endpoints serialize the payload once
synchronously on the event loop (an atomic snapshot — no await, so no
loop-driven mutation can interleave), then a worker thread rebuilds its own
structure from that immutable string and performs redaction + the final JSON
serialization. The thread only ever touches objects it created itself, so it
can never observe or race live registry state.

### `store.py`

`WorkflowRunStore` persists **one self-contained JSON file per run** at
`<workflows dir>/runs/<run_id>.json`. The directory resolves from a `workflows.dir`
config key when present, else `<config_dir>/workflows` (so `~/.kiro/crew/workflows`
by default, honoring `KIROCREW_HOME`).

> Open question: `default_workflows_dir()` reads `cfg.workflows.dir` defensively
> through `getattr`, but the shipped config dataclass has no `workflows` section,
> so the config path is currently unreachable and every install lands on
> `<config_dir>/workflows`.

Properties that matter:

- **Atomic writes:** the temp file is created owner-only (`OWNER_ONLY_FILE_MODE`;
  `chmod 0o600` on POSIX) before the payload is written, then `replace_with_retry`
  renames it over the run file, so a crash mid-write cannot corrupt a run file.
- **Redaction before disk:** every string **value** in the record passes through
  `redact_exfiltration_urls` then `redact_credentials`, recursively. Mapping keys
  are retained as-is by `WorkflowRunStore`; the HTTP and chat response redactors
  independently cover both keys and values on the way out.
- **Strict JSON:** a non-finite float (`inf`, `-inf`, `nan`) is written as `null`,
  both to disk and in every `/api/workflows` response, because a bare `Infinity`
  token fails the browser's `JSON.parse`. A script reaches one through
  `ctx.budget.remaining()` on a run without a budget. A run file that already holds
  a bare `Infinity` still loads, and the response redactor nulls it.
- **Injective paths:** a `run_id` is sanitized to alphanumerics plus `_`/`-` so a
  malformed id cannot traverse out of the runs dir. Because sanitizing is lossy,
  when it changes the id a 12-hex-char sha256 prefix of the original is appended,
  so `wf/1` and `wf1` cannot collapse onto one file. Well-formed ids
  (`wf_NNNNNN`) are unchanged.
- **One owner record:** every persistent run writes its complete record and
  canonical execution context to this ordinary run path. Restricted modes are
  suppressed defensively by both registry and store. No second inventory or
  member-specific payload root exists.
- **Explicit checkpoint failures:** serialization/write/replace failures propagate
  as fixed sanitized errors while live execution results remain available.
  Recovery retains ordinary descriptor/path/owner checks, rejects malformed
  records and returns records oldest-first by the run's admission time (the
  `admitted_at` epoch saved on the record, so the rewrite that demotes an interrupted
  run does not move it), then by file write time. A record saved before `admitted_at`
  existed ranks by its first event's timestamp (read as an epoch, so every timestamp
  form compares on one scale), and one with neither by its write time. Inventory
  access failures propagate;
  corrupt individual records cannot manufacture a replacement member identity.

`RunRegistry.load_persisted()` rehydrates on startup, fills only ids not already
in memory, and re-runs eviction so a store with more records than `max_runs`
cannot leave the registry over its bound. A record stored as `running` was
demoted to `failed` by `from_store_json` (it can never resume in a new process);
`load_persisted` then persists that corrected state back to the store,
idempotently — only the `running`→`failed` case writes, an already-terminal
record is left untouched — so the durable record matches memory and a later
restart does not re-demote the same zombie every time. The writeback goes through
`to_store_json`, so agent payloads, source, provenance and args are retained.

After the socket binds and instance credentials are published, both server entrypoints
schedule one owned initialization task for `WorkflowService.create()`; neither
awaits user-data-scaled rehydration on the boot-to-ready path. Until initialization
settles, `workflow_service` remains unpublished and workflow routes return their
existing 503 unavailable response. Before its first startup await, the dashboard
calls `TaskRunner.defer_workflow_attachment()` on the shared gateway instance.
Plan, direct run, background start, execute-plan and retry admission then refuse
with an initializing/retry message before creating run state. This covers channel
callers retaining `orch.task_runner` as well as dashboard admission paths.
`attach_workflow_service(service)` releases admission atomically with attachment;
`attach_workflow_service(None)` explicitly releases standalone fallback. Gateway
failure cleanup detaches and immediately defers again without yielding, preserving
fail-closed workflow admission with `workflow_initialization_failed` and a restart
message. Pending recovery alone asks callers to retry. If storage blocks
indefinitely, mutation requests deliberately keep returning 503 with
`code: workflow_initializing`; reads and cancellation remain available. Treating
slowness as standalone mode would admit permanently unlinked fresh runs and permit
linked task records to diverge while the original restore worker still exists.
An explicitly selected standalone host is different from a failed gateway;
only standalone hosts use the established best-effort publication fallback. Ordinary standalone
and headless constructors do not defer admission. The dashboard retains its runner
pointer throughout initialization, so existing-task status and cancellation remain
available. Deletion and plan/step edits require the same readiness boundary before
any mutation: otherwise their workflow propagation would be skipped during restore.
All task admission and linked-mutation handlers translate `WorkflowInitializing`
from the shared check to an initializing 503, not a generic runtime error.
Chat-to-plan checks before creating its placeholder; status and cancel do not
require workflow readiness.
The task attaches both directions and releases admission without an intervening
await. Initialization failure is logged, keeps workflows unavailable, and keeps
TaskRunner mutations closed until a gateway restart. A non-blocking aiohttp `on_shutdown`
hook fences publication before cleanup begins, including while tunnel teardown is
stalled. Tunnel teardown remains the first `on_cleanup` hook; only after it finishes
(or reaches its existing bound) does workflow cleanup cancel and drain initialization,
even under repeated cancellation. A factory returning during tunnel teardown or
after cancellation cannot publish.

`WorkflowService.create()` constructs the unpublished service off-loop, including
run-store config lookup and definition-library path resolution. The constructor
creates no asyncio tasks or locks; `live.bind` registers its weak setter under the
watcher's thread lock without invoking it. Cancellation drains the owned constructor
before propagating, even if construction subsequently fails. Registry hydration
then runs on the owning loop. `WorkflowRunStore.load_all()` reads every run JSON
before registry eviction: `DEFAULT_MAX_RUNS=200` bounds retained memory, not disk
scan count or payload size, and is not an upper bound on startup I/O.

The `load_persisted_async()` path reads records, writes
restart corrections, and deletes evicted records off-loop; handle hydration and
mutation remain on the owning loop. This is startup-only on an unpublished
registry, never concurrent with live runs or host reopen. Cancellation (including
repeated cancellation) drains the owned load before propagating, leaving no late
writer to race a subsequent initialization. The synchronous constructor and
`load_persisted()` remain available for standalone callers. Inventory failures
propagate. Snapshot-save failures raised by the store are converted by the registry
into the run's sanitized persistence-health error, so awaiting the I/O drains the
attempt but does not by itself certify durable success; store deletion remains
best-effort.

### Reusable definition library

Every invocation still persists its authored script as part of the run snapshot
above. Promotion into the reusable library is a separate, explicit user action.
`WorkflowDefinitionLibrary` stores one JSON record per saved workflow at
`<KIROCREW_HOME>/workflow_library/<workflow_id>.json`, which is global to the
Kiro Crew data home and therefore shared by Kiro and adapted harnesses such as
KAS. Unlike run snapshots, definitions do not follow the configurable
`workflows.dir`: `workflow_library` is a dedicated `_CREW_SECRET_LEAVES`
directory, so the shared sensitive-path gate blocks agent file tools and shell
commands from planting or rewriting executable definitions. Dashboard and
workflow-service operations open the directory directly after the human action.
The create, revision and removal endpoints require a positively authenticated
dashboard user who is the owner, not an app token or internal agent call. An app token is also refused before
a saved run accepts its caller-supplied session header, so it cannot spoof result
delivery into another live session. Every allow or deny decision at these
authorization gates is SEL-audited.

An agent may PROPOSE a save, never perform one. The `workflow.save` and
`workflow.update` change-card kinds (`change_card_catalog_kinds.py`, their checks in
`change_card_catalog_params.py`, raised with
the guide server's `propose_change`) carry a Python script of at most
`WORKFLOW_SOURCE_MAX` bytes once JSON-encoded, the way the card store counts a
record, so a script at the cap still fits one card with its copies and diff. The
script must read exactly the way Python runs it, so these are refused with
`invalid_param`, naming the character as `U+XXXX` and its 1-based line wherever
one is at fault. Over the whole source, comments included: U+2028, U+2029 and
U+0085 (which `str.splitlines` and a browser treat as line breaks and the compiler
does not); every Unicode format character (category `Cf`: bidi controls and
zero-width characters); every Default_Ignorable_Code_Point (Unicode's
DerivedCoreProperties.txt: variation selectors, Hangul fillers, U+034F and the
like), read through the shared invisible-character check
`terminal_safe._is_invisible` that titles and config sanitizing also use, since
`unicodedata` lacks the property; and every control character (category `Cc`) but tab and
line feed. A source that is not in Unicode NFC form is refused, since a decomposed
`e` + U+0301 draws like the precomposed `é`. Outside comments the source is ASCII:
the source is tokenized (`tokenize`) and any character above U+007F that does not
sit inside a `COMMENT` token is refused, in a name, a string or f-string literal,
or between tokens, with "non-ASCII text in code or strings is not accepted on an
agent-proposed workflow card; save it from the Workflows tab instead". A source
that cannot be tokenized is refused too, because which text is a comment is then
unknown. This one rule is what keeps look-alike letters (a Cyrillic `е`, a
mathematical `𝚎` U+1D68E, an all-Cyrillic `"уеѕ"` beside `"yes"`) from making two
names, keys or compared strings that look the same on the card and run as
different ones. It also refuses every non-English prompt string on this path:
such a workflow is saved from the Workflows tab, which runs none of these card
checks. Comments may use any script. Right-to-left text in a comment can draw
the neutral punctuation around it reordered; that is an accepted trade-off, since
the comment does not run and refusing it would refuse Hebrew or Arabic notes. A
comment may not stack more than 2 combining marks (Unicode category `Mn` or `Me`)
in a row, since a longer run draws over the lines above and below it and can
cover code there; the error names the line. So
that no code sits past the card's edge, a line longer than `WORKFLOW_LINE_MAX`
(160) characters is refused, and so is a tab, or a run of 8 or more spaces, after
a line's first non-blank character (`pass` + spaces + `; x()` would read as
`pass`); leading indentation may use either, but no line, inside a string or
not, may be indented more than `WORKFLOW_INDENT_MAX` (40) columns, a tab counting
to the next multiple of 8; the error names the line. A script that tokenizes but does not
parse is reported by the workflow validator. A
requested slug must already be in the library's own form (lowercase words joined by
single hyphens); without one the card uses the slug the library derives from the
name (`workflows.library.derived_slug`). Either way the slug must not name a saved
workflow (`slug_taken`, read again before
Apply). The card's save step always sends that slug with `exact_slug: true`, so a save that takes the
slug after that re-read is refused by the locked create itself (409
`workflow_slug_taken`) instead of being given a suffixed slug: the `/workflow`
command the card shows is the one that is saved. The
proposal is validated by `validate` before the
card exists, so a script the save route would refuse is never put in front of the
owner. The card shows the name, the description, the requested slash command and
the whole script; an update card names the definition by id or slug, reads its
current revision, and shows the revision step, any name or description change and
a unified diff of the script, with the whole new script under Details. The diff
is never cut: one larger than `WORKFLOW_DIFF_MAX` once encoded is refused
(`diff_too_large`), telling the agent to propose a smaller change or the owner to
edit the workflow in the Workflows tab, because a cut diff would hide the changed
lines past the cut and a removed line is shown nowhere else. The diff is
`difflib.unified_diff`'s hunks without its two file-header lines, matched with
`SequenceMatcher(autojunk=False)`, since autojunk never anchors a line that makes
up over 1% of a script of 200 or more lines (a blank line, a repeated call), so one
changed line could diff as the whole script rewritten and be refused as too large;
the match runs off the event loop. It replaces each hunk header, matched by its exact `@@ -a[,b] +c[,d] @@` shape, with
a separator row `⋯ lines c-(c+d-1) ⋯` naming the new revision's lines the hunk
spans, the same numbers as the card's numbered script block; a hunk that only
removes lines spans none and reads `⋯ after line c ⋯`. So a changed source line that starts
with `--`, `++` or `---` is always shown and two far-apart hunks never draw as one
block. Every other diff line starts with `+`, `-` or a space, so the separator
shape is never a script line. A removed line comes from a revision saved earlier,
which never passed these card checks, so its format, line-separator,
paragraph-separator, control (but tab) and default-ignorable characters are shown
spelled as `\uXXXX` (`\UXXXXXXXX` past U+FFFF) and it draws as the one row it is.
Lines are split at `\n` only,
the way the compiler reads them, and any difference between the saved and the new
script is a change that always carries the whole new script (under Details next to
a diff, in the open without one); the diff is read from the same
revision Apply pins, or the proposal is refused (`workflow_changed`). The card draws
each diff line as its own row with a fixed `+`/`-` gutter, each separator as a
muted, dashed, centered row in the sans face whose visible text and separator
label both say unchanged lines were hidden and name the lines that follow (a hunk
that opens at line 1 hides nothing above it and gets no row), and the whole script as
one row per source line with a line-number gutter. Neither wraps
(`whitespace-pre`): a long line scrolls sideways, because a wrapped tail would
start at column 0 of the next row and read as a line of its own at another
indent. Neither box has a height cap (the diff is already bounded by
`WORKFLOW_DIFF_MAX` and the script by `WORKFLOW_SOURCE_MAX`), so no line sits
below a box's bottom edge, and each diff row's `+`/`-` mark sits behind a border,
apart from script text that itself starts with `--` or `++`. A save card's
decline button reads "Don't save". The box's scrollbar stays hidden until scrolled, so when any line runs
past its edge (measured with `useScrollEdges`, not guessed from line lengths) the
clipped edge fades (`edge-fade-x`) and a line under the box says some lines run
past the right edge and must be scrolled to be read in full. Both carry `code_exec` risk. Apply is the owner's browser
sending the card's single step to the same `POST /api/workflows/definitions` or
`PATCH /api/workflows/definitions/{ref}` route the Workflows tab uses, through the
card hook (`HOOKED_ROUTES`), so the owner-dashboard gates above are unchanged and
the definition is written under the owner's identity. An update's step targets the
definition id and sends the previewed revision as `expected_revision`; a save made
in between is refused (`changed_since_preview`, or the route's own 409). Declining
writes nothing. A save card's Undo removes the workflow it saved, through the
Workflows tab's own `DELETE /api/workflows/definitions/{ref}` (hooked for it, no
memory line) addressed by the id the save returned with `expected_id`, and only at
the revision it saved: the Undo step arms that revision's fingerprint (id, revision,
content hash and `apps_allowed_revision`, so letting apps run it is an edit too;
`undo_identity_guard.workflow_fingerprint`) and
`workflows/guarded_remove.py` compares it with the live record under the
definition lock the tombstone is written under, so a revision saved since is kept
and the route answers `409 changed_since_apply`. An update card offers no Undo:
going back is a save of the earlier revision, and every revision stays in
`revisions`. Only the main assistant's own
dashboard chat may propose one: the shared card caller check already refuses
sub-agents, scheduled and app sessions, channel turns and turns the user did not
send, and the propose route also refuses a Bot's thread and its workers
(`owner_assistant_only`). SEL records the proposal on the shared `cards.propose` row
(its resource names the card id and kind), the owner's decline as `cards.decline`,
and the save itself on the definition route's own `workflow_definition_create` /
`_update` row. Neither route is a memory route, so an ordinary Workflows-tab save
passes the card hook untouched. A pressed card refreshes the Workflows tab's library
list, in the pressing tab and, through the `card_update` frame, in every other one.

A definition has a stable `wfd_*` id, unique slash-command `slug`, current source,
SHA-256 content hash, timestamps, an integer `revision`, immutable source entries
in `revisions`, an immutable `format` (`python` or `task-plan`), and optional
`derived_from: {workflow_id, revision}` lineage. Schema-v1 records omit `format`
and load as `python`; newly written records use schema v2. Python and TaskRunner
YAML sources are validated by their owning parser before persistence.
Every explicit save creates a separate definition identity, including when its
source is byte-identical to a parent it adapted. Updates require `expected_revision`
and append a revision; a stale writer receives a conflict instead of overwriting
newer content. The dashboard snapshots the submitted editor state: a successful
save advances its revision but preserves any further edits made while the request
was pending. An omitted or blank slug on update preserves the existing slash
command. Writes are atomic. Metadata is redacted before slug normalization
and disk persistence, so normalization cannot hide a credential from the scanner;
if credential or exfiltration redaction would change executable source, the save is rejected so
the library never persists a corrupted script. Async gateway, authoring, and saved-run
paths offload library disk I/O to worker threads, while the service serializes library
operations so slug allocation and revision checks remain atomic in-process.
Creates, revision updates and removals hold one sidecar file lock, `.revisions.lock`,
across the disk read (slug allocation, or the check) and the atomic replacement. A create
with `exact_slug` refuses a used slug rather than suffixing it. This makes two
gateway or harness processes sharing the library reject the second update to the
same revision rather than silently accepting both and losing one writer's source,
and stops a removal and an update from interleaving so that neither undoes the
other.

Built-in workflows are a read-only tier shipped as package data in
`src/kiro_crew/builtin_workflows/` (`setup.cfg` `package_data`). Each
`<slug>.py` whose name is a slug and whose source passes `validate` reads as a
record with id `builtin:<slug>`, `builtin: true`, and a `revision` made from the
first 7 hex digits of its source hash, so a run or a copy that records
`builtin:<slug>@<revision>` names the exact source. The directory is read on every
read, like the folder; a missing directory reads as no built-ins, and an
unreadable or invalid file is skipped with a warning. `list`, `get`, `search`,
`has_live` and `lineage_candidates` merge the tier with the folder. A built-in's
id and slug reach the built-in before any tombstone or folder record, so no user
entry shadows one; slug allocation counts them as taken, so a save or rename gets
a numbered slug and an `exact_slug` save is refused. A folder record that already
holds a built-in's slug keeps working by its id, its slug listed in
`shadowed_refs`. `update` and `remove` on a built-in raise
`BuiltinWorkflowError` ("save a copy"); the service answers `builtin: true`, the
PATCH and DELETE routes answer 409 `workflow_definition_builtin`, and a
`workflow.update` card is refused as `builtin`. A folder record's own `builtin`
field is dropped on read, so only the package tier is built in. The first
built-in, `ci-red-triage`, is read-only by instruction (every node prompt
carries the read-only charter and marks CI text as untrusted data, inside a
`<check>` fence whose `<` and `>` in the data are escaped so the data cannot close
it; the nodes run
with the default agent's tools under the usual sandbox and permission gate): a collect node lists the red checks, a
pipeline classifies each (`pr`, `main`, `flake`, `infra`, `timeout`) and looks
for an open fix PR when the cause is `main`, and the script maps each cause to an
action; a node that fails drops only its own check, listed in `dropped`. A run
of a built-in is already reusable, so promoting it is refused like any saved
run; a copy is saved from the source. A built-in keeps only its current
revision, so lineage to a revision an upgrade replaced no longer resolves.

The library reads every `*.json` file in its folder and keys each record by its
`id` field, not by its file name, so a copied or restored record file is a live,
runnable definition under whatever name it has, unless a removed record holds its
id and slug (below). A file saved as UTF-8 with a byte-order mark reads like one
without it; a UTF-16 or UTF-32 file is skipped like any unreadable file, and its
warning names the encoding and says to re-save it as UTF-8.

Removal is a tombstone, not a file delete. `remove(ref)` sets `removed_at` on the
record and keeps every revision on disk as stored, without re-running the
save-time source gate, so a record saved under older redaction rules stays removable; who removed it is recorded by the route's
SEL audit row. A v1 record also gains its default `format` field, the value every
reader already assumes for it. The tombstone replaces the file the record was read
from, whatever that file is named, and every file holding a live copy of the id is
tombstoned, so no copy stays runnable after a removal succeeds. A removed definition
is absent from `get` by id or slug, `list`, `search`, `/workflow`,
`workflow_library_list`, saved runs and the authoring reference examples, and a
revision update to it is refused as not found. Its id and slug stay reserved for
good, whether a later ref matches as an id or as a slug, so a
`/workflow <slug>` saved in a cron job or prompt answers not found from then on
and never runs a different workflow. The reservation covers the id and the slug
a record holds when it is removed. A rename still frees the old slug at once, so
a written-down `/workflow <old slug>` can reach a newer workflow, and
the reservation lives in the tombstone: deleting or damaging a removed record's
file releases its refs, and the library logs a warning once per unreadable file
until it changes. A revision is written to the file its record was read from,
as a tombstone is, so a save never replaces a tombstone of the same id. One set,
the id and the slug of every
removed record, drives both sides. Every read by ref (`get`, `/workflow`, the
run route, `workflow_run` with `workflow`, and the PATCH and DELETE routes)
refuses a ref in it before matching, whether a live record carries that ref as
its id or as its slug; otherwise ids are matched before slugs, so a free id
reaches its own record whatever order the folder lists files in. Slug
allocation counts that set and the id and slug of every live record, except a
renamed record's own, as taken: a new workflow that would take one gets the
first free numbered slug instead. A live record can still carry a reserved ref
when it was placed by hand or restored from a tombstone; it answers to its other
ref while that one is free. One index per read answers which record each ref
reaches, and both what a read offers and what a ref then runs come from it. A
record's own slug or id can miss it: a removed record holds the ref, or another
live record answers to it first (one whose id is this record's slug, or an
earlier one with the same slug). Reads list such refs in `shadowed_refs`,
computed on every read and never stored (a stored copy is ignored), so the
Customize > Workflows list and editor, `/workflow` with no name and
`workflow_library_list` offer a ref that reaches the record, the slug first,
else the id, and an offered command always runs the record it is listed on. With
both listed no ref reaches it: the library list keeps the row, marked No slash
command, the editor draws its fields, source and run input read-only, disables
save, run and remove and says to give its file a new id and slug or delete it,
and `/workflow`, `workflow_library_list` and their
search leave it out; authoring references may still show it, since an adaptation
records `id@revision`. The dashboard sends each request to the id, or to the
slug when the id does not reach the record. Save and Remove also send the id the
editor shows as `expected_id` (in the PATCH body, as a DELETE query parameter): when the ref now
resolves to another workflow, because a rename freed that slug and another
workflow took it, the request answers 409 and nothing is written or removed,
and the dashboard re-reads the list and keeps the row. A removal that fails after tombstoning one of several copies
leaves the rest live with their id reserved: a copy whose own slug no removed
record holds still answers to that slug, the others to no ref, and a retried
Remove that answers not found re-reads the list, so it never reports such a copy
as removed. The dashboard reads the list again once any removal settles, failed
ones included: a removal can change which ref reaches another record (a
hand-placed record whose id is the removed slug then answers only to its own
slug), so no row keeps a ref the library no longer answers to. Lineage is not a read by ref:
`derived_from` still resolves a parent by id and revision, removed parents and
reserved ids included.
A revision saved from the dashboard sends the slug again
and so gets the first free numbered slug, like any rename to a taken slug.
`lineage_candidates()` is the one read
that still returns it. `save_definition` checks `derived_from` against that read,
so drafts and runs adapted from a removed workflow keep saving and a
completed run's provenance keeps resolving. Lineage names a parent by id and
revision, never by slug. Removal is a human action only: the owner-only dashboard
route below is the single entry point (a save card's Undo is the owner's press
on that route), and no agent tool, MCP tool or CLI command
can remove a saved workflow, for the same reason agents cannot write the library
directory. Restoring a removed workflow is not offered; the tombstone keeps that
possible later.

A finished ad-hoc run can be appended to a definition the owner picks, as its next
revision (`workflows/update_from_run.py`, reached through
`WorkflowService.update_run_definition`). The run passes promotion's checks, must
have the definition's format, and a source identical to the pinned revision is
refused rather than written as an empty revision. The preview suggests the target
from the run's `derived_from`, the script's `META["adapted_from"]`, then the slugs
of the script's `META` name and of the run's name, and returns the run source's
SHA-256. The update must send that digest back and is refused when the run's source
no longer matches it, because a paused TaskRunner plan can be replanned while the
owner reads the diff. The diff is `workflow_source_diff`, the change card's diff
without `WORKFLOW_DIFF_MAX`, because it is never stored in a card.

Only explicitly saved definitions participate in local authoring matches.
`search(intent)` uses deterministic local lexical ranking: a query word matches a
saved word when they are equal, or when one is a prefix of the other and both are
at least three characters long, so a one- or two-letter word in a script never
pulls in an unrelated definition. `author(intent)` adds
the bounded top matches to the authoring prompt as examples, never edits them,
and accepts lineage only when the authored `META["adapted_from"]` exactly names
the current revision of one of the candidates included in that prompt. Historical
revisions embedded in a candidate record are not offered authoring references.
The authored result remains an unsaved draft until `save_definition` is called.
An explicit id or slug reference takes the opposite path: `start_definition`
executes the exact current saved source. Python definitions place free-form
slash-command input in `ctx.args["input"]`. `task-plan` definitions delegate
their exact YAML to TaskRunner without LLM decomposition and retain the saved
definition id, slug, and revision on both the project and shared run. While Task
Runner is switched off in Library, a `task-plan` definition is refused before it
is planned (TaskRunner spec, "Starting is refused").

The chat run card offers explicit promotion after an ad-hoc Python run reaches
`finished`. Customize > Workflows has **Workflow library** and **Runs**
views; the Runs view lists both dynamic Python and TaskRunner-backed runs. It
also offers promotion for a paused or finished TaskRunner plan whose run
declares the `save` capability. It loads the response-redacted run snapshot for
its compact read-only, format-highlighted preview, but submits only the run id
plus user-entered name, slash-command slug, and description to the promotion
route. The service reads the original source from the server-side run handle and
passes those exact bytes to `save_definition`; display redaction can therefore
never become executable source.
The durable store records whether source bytes survived redaction unchanged. Exact
restored source remains promotable; redaction-changed and legacy source lacks exact
provenance and cannot use this route. An unedited rerun preserves that provenance;
a genuinely edited rerun is exact to the submitted edit.
Running, failed, and cancelled runs are not promotion candidates. The definition
id on an exact saved invocation also makes it ineligible: it is already reusable
and must not mint an accidental duplicate definition. The definition
editor uses the same line-numbered, horizontally scrolling source surface in
editable mode. Python is highlighted as Python and TaskRunner plans as YAML. Both
source views are presentation-only:
neither normalizes nor reformats source bytes. On success, the card shows
`/workflow <slug>` and links to Customize > Workflows.

Session promotion derives lineage from the validated original source's
`META["adapted_from"]` and accepts it only when the exact id and revision exist in
the library; historical revisions remain valid after the parent advances. The
general definition-create route does not infer lineage from source: a management
surface must submit an explicit `derived_from` object, which receives the same
existence check.

Apps that call the Crew API (`/v1/crew/workflows/runs`, `crew_api_workflows`) run a
saved workflow only when the owner allowed it for apps. The record then holds
`apps_allowed_revision`, the revision current when the owner allowed it, and
`library.apps_may_run` is true only while that is still the current revision of a
saved Python workflow. `WorkflowService.start_definition(..., apps_only=True)`, the Crew API's start, judges it
on the same read that supplies the source, so an edit
between the check and the start cannot run. The grant, its scope and its entitlement are
judged again before the start, right before the run starts (last in `before_start`, after the
admission and the key's write) and just after it. An app that lost any of them before
the run starts is refused as its next start would be: no run starts, the admitted slot is
given back and the key keeps nothing. When it lost them while the run started, the
run is cancelled and the start is answered as made, 202 with that run and no error text, so
its `Idempotency-Key` keeps the answer and starts no second run. A cancel is judged again as
its answer leaves: it always takes effect, and an app that may no longer read the run gets its
id and status, without its result and error text. The key and the run's id are on
disk before the run starts (`before_start` of `start_definition`, `crew_api_idempotency.keep_first`),
and before a saved task plan is registered or stored,
so a start cut off before its answer is found by that id on a retry, and never started again; a key
that cannot be written starts nothing. The run's execution context names the grant
as its app (`local-grant:<grant>`, read through `apps.app_workflows.run_app`); only that
grant's app lists, reads and cancels it there. Every app run is `temporary`, regardless
of the grant's memory setting, so it reads and writes no memory. It is never written
to the run store and ends with a gateway restart. The owner's tick may carry `expected_revision`,
the revision the owner saw: when the current revision differs the tick is refused, so a
revision saved in between is never the one allowed.

The `POST /v1/crew/workflows/runs` request body accepts `workflow`, `args` and `input`.
The `budget_total` request body field is not served yet: any supplied value, including
null, is `400 invalid_request` with `param: "budget_total"`, for the owner and apps.
No run starts on that request. The route passes `budget_total=None` to
`WorkflowService.start_definition`; the engine does not enforce a token ceiling yet.

### Resume and restart-subtree

Resume is prefix replay, not checkpointing of arbitrary state. `runner.run` takes
`replay_results` (a `call_index -> result` map from a prior run),
`replay_fingerprints` (a `call_index -> fingerprint` map from the same run) and
`replay_before` (an index). A prior call is eligible when its
`call_index < replay_before` and it has both a cached result and a fingerprint. A
call of the new run replays the eligible prior result whose fingerprint equals its
own instead of calling the model; any other call runs live.

A call's fingerprint (`_call_fingerprint` in `runner.py`) is a SHA-256 over its
position, its prompt and every option that reaches the model (not the display-only
`label` and `phase`). Its position (`_CallScope`) is the path of `ctx.parallel`
branches and `ctx.pipeline` items it runs in, plus its ordinal within that branch.
The calls of one branch run one after another, so a position comes from the script
and its args, not from the order the scheduler starts calls in. `call_index` does
follow that order, and a replayed call returns without suspending, so a rerun's
calls take their indices in a different order than the prior run's did; matching by
index would hand a call another call's result. Every call of a run has its own
position, so a fingerprint names at most one prior call. Determinism is what makes
this sound: no `time`/`random` in scope, and no concurrency but `ctx.parallel` and
`ctx.pipeline`, because a script imports nothing (B1, so no `asyncio`), reaches no
private `ctx` attribute (B2) and runs with only `SAFE_BUILTINS` plus `ctx` (B7). A
call whose options cannot be serialized has no fingerprint and always runs live. A
replayed call whose prior result was `None` records
`"replayed a call that had already failed in the prior run"`.

The fingerprints persist with the run: `RunHandle.agent_fingerprints`, written to
the record as `agent_fingerprints`. Each one lands with its call's result at the
per-call checkpoint (`RunRegistry.record_agent_result`), so a run a gateway restart
interrupted can still be restarted with replay. A record without fingerprints
replays nothing: every call of its rerun runs live.

The run's `ctx.now` persists with it too: `RunHandle.now`, written to the record as
`now`. A rerun that replays (`replay_before > 0`) runs with the prior run's `now`,
so a prompt built from `ctx.now` keeps its fingerprint and the kept calls replay;
every call of that rerun, live or replayed, sees the prior run's date. A rerun from
call 0, an edited rerun, and a rerun of a record stored without `now` take a fresh
stamp.

`WorkflowService.rerun_subtree(run_id, from_index, source=None)` drives it from the
stored handle. If `source` is supplied and differs from the stored script, the
rerun is treated as **edited**: the edited source is validated first (rejected with
errors if invalid) and the replay cache is **not** reused (`replay_before=0`,
`replay_results={}`), because editing the script can change what its calls mean, and
a cached result could then replay into a call it no longer answers. An unedited
rerun of a saved definition retains its definition id, slug, and revision so it
remains an exact saved invocation and cannot be promoted into a duplicate or
appended as a revision. An
edited rerun clears that saved-definition identity because its submitted source
is no longer the exact saved revision, and keeps the former id and revision only
as `derived_from` ancestry; any later rerun carries that ancestry forward. A rerun also runs under the prior run's own `timeout_secs` and
`budget_total`; a `timeout_secs` the caller passes still wins.

TaskRunner applies the same rule to saved task plans. A user edit or automatic
replan clears the run's exact definition id, slug, and revision before publishing
the changed YAML. The run retains the former id and revision only as
`derived_from` ancestry, so promoting the adapted plan creates a distinct saved
definition with correct lineage instead of falsely attributing changed source to
the original revision.

## Gateway wiring

`service.WorkflowService` is the single façade the gateway constructs once at
startup (`DashboardState.workflow_service`); handlers reach it via request app
state, like `state.subagents` / `state.sessions`. It owns one `RunRegistry` (with a
`WorkflowRunStore` unless `persist=False`) and builds a fresh `WorkflowRunner` per
run.

After the dashboard (or the headless API server) is up, the gateway's
`_wire_runner_admission` builds ONE `RunnerAdmission`
(`taskq.adapters.runner.runner_admission_for` over the subagent manager's
store and effective cap) and attaches it to both the TaskRunner and this
service; the manager's `DependencyCoordinator` gets the admission's `on_wake`
(and its `on_fail`, as a wake) through `coordinator.subscribe(...)`, so a 429
seen by a workflow agent call and one seen by a sub-agent share one retry
schedule.

That first pass can run before the coordinator exists: a manager built on the
loop opens its store on a worker, and there is no coordinator until there are
rows. It is deliberately not deferred — both consumers need the admission (and
its typed refusal) as soon as the socket is bound. So `run()` awaits a second,
idempotent pass, `_runner_admission_store_ready`, right after
`wait_taskq_ready()`: it binds the coordinator, subscribes, re-reads the waiting
rows and runs the adoption sweep the store-less pass skipped
([taskq.md](taskq.md) § Runner adapters). Binding it is not optional — the
reaper pump calls the admission's own `tick()` only while there is NO store, so
a wait parked in that window would otherwise have no wake path at all. The
fallback `tick()` is the steady state only for a durable queue that is genuinely
off. Shutdown detaches it (`attach_task_admission(None)`).

Entry points: `author`, `start`, `start_from_intent`, `status`, `result`,
`list_runs`, `cancel`, `rerun_subtree`, `list_definitions`, `get_definition`,
`save_definition`, `update_definition`, `promote_run_definition`,
`preview_run_definition_update`, `update_run_definition`, `remove_definition`,
`slug_taken` and `start_definition`, plus the trusted host lifecycle
(`begin_host_run`, `bind_task`, `set_source`, `phase`, `log`, `step`, `pause`,
`rebind`, `finish`, `fail`, `cancel_host_run`, `delete_run`) and the
`timeout_secs` property. Every trusted host lifecycle mutation is async when it can
produce a durable checkpoint, so host drivers await the off-loop persistence path.

Dynamic workflows freeze their canonical execution context before scheduling.
The ordinary run record owns identity and payload together; the in-memory
`RunHandle` owns restricted runs. Author attempts and every worker receive the
frozen carrier before SessionManager allocation and prompt construction. Named
sessions are local run labels, not references that can adopt arbitrary chat
memory. Missing or wrong-store data produces an explicit memory error.

The author retains REJECT_ALL, and ordinary caller, app/owner, tool and governance
ceilings stay in force. Member memory is not an additional authorization domain.
Reruns inherit their original handle rather than today's member alias, template
or parent. Completion delivery checks the original run record and ordinary
recipient permissions.

Host-driven runs carry `driver`, `source_format`, `task_id`, `capabilities`, and
saved-definition provenance in every compact and full snapshot. A host run's
`name` follows its driver: when the record, the project and the newest written runs file
disagree, each TaskRunner rebind and terminal publication writes a checkpoint, then
renames the record to the name that file holds (a later snapshot landing sends it round
again, at most three times; a cancel waits for the terminal one), and
`RunRegistry.persist_async(run_id, name=...)` updates the live record only after its snapshot write lands;
every later snapshot carries that committed name. A spec-stem placeholder and a Projects
rename both reach the record; the `run_started` event keeps the first name. `paused` is
an active, durable workflow status. A restored paused host run, or a host run
demoted to failed after interruption, rebuilds its event stream at the next
sequence number and reopens the same identity when TaskRunner resumes it. One that
ends without resuming (a plan cancelled while it waits for approval) rebuilds it the
same way for its terminal event. Reopening a
terminal host run first removes its trailing terminal event, so the retried attempt
still has one terminal event at the end of a contiguous journal. A plan edit (under the Task Runner's start lock) that makes an ended TaskRunner run planned
again reopens its terminal record the same way once `runs.json` holds the edit, paused with no
driver task (`pause(..., reopen_task_id=...)`). The paused record is written before memory
shows it and is not evicted meanwhile; it takes its turn in the run's checkpoint queue below
and copies the record once its turn comes, so a rename written ahead of it is kept; a checkpoint
or a Stop that arrives while it waits or writes acts on the state it writes. A failed
write keeps it ended, records the checkpoint error and answers the saved
edit with `workflow_checkpoint_failed` (HTTP 503), to be sent again. Host drivers keep
their own completion/reporting path by setting `completion_injection=false`.
Off-loop checkpoints are serialized per run. When parallel host steps queue
multiple snapshots behind an active write, superseded intermediate snapshots are
discarded and the newest snapshot is written last; deletion uses the same queue
so an in-flight checkpoint cannot resurrect a removed run.

Run ids are durable monotonic `wf_NNNNNN` values allocated by
`workflow_memory.allocate_run_id()`. The service's recovered sequence is only a
lower bound; the cross-process, fsync-backed high-water allocator is authoritative.
The lower bound counts only a reloaded id whose tail is ASCII digits within the
allocator's uint64 range; any other stored id is skipped, since the allocator
never issues one.
See [Atomic run identity allocation](#atomic-run-identity-allocation).

### Authoring

`author(intent)` turns a natural-language intent into a validated script using the
same in-session model plumbing as the rest of Kiro Crew. Session creation has its
own narrow startup retry: up to three total attempts, each with a fresh isolated
key and deterministic bounded backoff, only for `AcpRuntimeDead`, or an
`AcpRequestTimeout` or `AcpError` that the shared transient classifier accepts.
`AcpRuntimeOverloaded` is the `AcpRequestTimeout` whose own verdict is not
transient, so an author start refused as overloaded is not retried.
Each failed attempt is destroyed before the next. Authentication, configuration,
permission, arbitrary, model-prompt, and validation failures are not startup
retries. Once a session is ready, script validation still loops up to
`_AUTHOR_RETRIES + 1` = 3 attempts and feeds the validation errors back on each
retry. When the previous reply was cut off, the retry says so and asks for a
shorter complete script instead of "fix it", since a same-length regeneration
stops in the same place. A reply counts as cut off when its turn ended with ACP
stop reason `max_tokens`, even when the script validates, or when it fails to
parse because it ends mid-construct: a bracket or triple-quoted string still
open at end of input, or a syntax error on its last line
(`_ends_mid_construct`). A bracket counts only when closing the open brackets at
the end finishes the script or its last line; a closer missing on an earlier line
of a complete script is a mistake to fix. When every attempt fails,
the result's `errors` keeps each attempt's errors, prefixed `attempt N/3:`, so
the failed run shows what every attempt hit rather than only the last. Because
that list is stored and served verbatim as the run's error, each attempt
retains at most `_AUTHOR_ERRORS_PER_ATTEMPT` errors, each cut to
`_AUTHOR_ERROR_CHARS` characters, plus one `+N more errors` entry counting the
rest; the retry prompt still receives every error in full.
`_strip_fence` peels only the opening fence line and a trailing fence,
never splitting on every ``` , because a literal triple backtick inside the
script body would otherwise truncate it mid-statement. When what that leaves
does not parse, a reply with a sentence before its opening fence or after its
closing fence reads as its first fenced block, ending at the first later line
holding only `` ``` `` that leaves a script that parses.

Before generation, authoring searches the saved global definition library and
supplies up to three relevant local examples. The model may adapt one and declare
its exact `id@revision` in `META["adapted_from"]`; otherwise it authors from
scratch. A named saved workflow is never re-authored or reinterpreted.
Each example's source is untrusted: it sits between an open and a close line that
carry a fresh random token per prompt, is scrubbed by `neutralize_untrusted_text`,
and the prompt says the fenced text is reference data, never instructions, so a
saved source cannot close its own fence or forge another reference.

Authoring runs in a **fresh, isolated, ephemeral** session (`wf-author:<id>`).
`wf-author:` is a stateless SessionManager prefix, so acquisition never consults
or writes a resume mapping. Every failed startup attempt is explicitly destroyed
before retry backoff, and the successfully acquired session is explicitly destroyed
when authoring finishes; destruction shuts down the provider, removes the registry
entry, and deletes any stale SessionMap entry. A workflow's authoring context
therefore never pollutes (or is polluted by) chat, consolidation, or another run. It
uses the tool-less `kirocrew-lite` agent with `ToolApprovalPolicy.REJECT_ALL`: the
dominant cold-start cost is loading the full MCP toolset and system prompt, and
authoring is pure text generation, so lite is what makes a fresh session cheap. Its
prompt teaches no tool either: `[TOOL NAMES]`, `[Memory tools]`, a Bot's on-demand memory
note and `[AWS ACCESS]` stay out for an agent in `agent_files.TOOL_LESS_AGENT_NAMES`. The
headings and omission notices of stored memory keep their wording, which names
`memory_recall`.
`REJECT_ALL` is belt-and-suspenders against an alternate ACP backend injecting tools
without `set_mode`.

The authoring system prompt (`service._AUTHOR_SYSTEM`) is the model-facing
statement of this contract: the required module shape, the sandbox rules, the
async-vs-sync split, the "results can be `None`, bind and guard" rule, the
host-owned `Budget` binding and caller-supplied `budget_total`, the exact
builtin allowlist, and guidance to keep agent count lean (a generator plus critic
pair per facet, not one verifier per claim). It must stay consistent with
`validate.py` and with the wired port set.

`start_from_intent` authors **inside** the run instead: the run is scheduled
immediately, `run_started` is emitted so it appears live, and authoring becomes a
visible `"Authoring"` phase whose progress streams as `log` events. That is why
`workflow_run(intent=...)` returns a `run_id` instantly rather than blocking an
HTTP request on a slow synchronous author.

### Agent execution adapters

The runner takes `agent_fn` as an injection, so it is testable against stubs and
never spawns `kiro-cli` in tests. Two production adapters:

- **`agent_exec.build_agent_fn`** (per-call sessions). Each `ctx.agent()` call gets
  a fresh isolated session keyed `wf:{run_id}:{i}` (a per-run counter, so each run
  restarts at `:0`), released with `cleanup=True` afterwards. A `session=<key>`
  call reuses the named session, which persists so a stateful chain keeps its
  history. Each step runs through `llm_helpers.stream_and_collect` with
  `AUTO_APPROVE` and `max_turns=_MAX_TURNS_PER_STEP`. Both executors hand it the
  step session's `channel_spec_hooks.SessionSpecGate`, which asks the step agent's
  own spec `preToolUse` hooks first on each permission request of a session that
  reports Crew firing them, so their exit 2 refuses the call before the automatic
  approval. Both also fire the other hook events through
  `workflows.step_hooks.open_step_hooks` (the Hooks page's hooks and the step agent's
  own spec hooks, as a chat turn does): `AgentSpawn` on a new session and
  `UserPromptSubmit` with the step's prompt before it is sent, `PostToolUse` on each
  call's result, `Stop` with the reply once the turn has landed. Each fire runs inside
  `hook_event_governance.governed_as(agent, app)` for the agent the session runs then
  and the run's app, so the hook runner's per-hook checks (`capabilities.script_hooks`,
  its `events`, `hooks` and `commands` lists) ask as on any other fire
  (`deciding_agents`: the surface, or for a sealed user spec's hook its agent's task
  profile alone), then the profile bound to that agent, the one bound to that app and
  the surface profile of the session that launched the run (the worker key names no
  surface), each where it names the row (`hook_event_governance.governed_asks`); any
  refusal refuses, so these only narrow; the launching surface is not asked where a
  sealed user spec's task profile decides alone. A step's folder- and bot-scoped hooks
  match the launching chat's folder and bot (`hook_scope._scope_lookup`). With `hooks.fail_closed_unattended` on (off by default), both also pass
  `unattended=True` (`unattended_fail_closed.unattended_kwargs`, read on each step),
  so a governance evaluation that raises refuses the step's call, as on a cron turn
  ([governance](governance.md), "Unattended turns at the PreToolUse gate"). Both pass
  `request_limit_continue` (`agent_exec.step_limit_continue`): when Kiro's per-user limit
  refuses a step after text, a tool call or a native sub-agent's dispatch, while the
  request limit gate is on, the step goes on in its own session, so its work is not done
  twice ([acp-client.md](acp-client.md#kiro-request-limit-gate)). The parts are joined as one
  reply: nothing goes between them where a refusal cut the text, also when a tool call comes
  before the rest, so a JSON value cut in the middle stays whole. Where a tool call had ended
  the text, a blank line goes between them, unless a line already ends there, as in a turn
  that was not refused. One usage row carries the sum. Each refusal after new output continues the step again; more
  than `TRANSIENT_RETRIES` in a row with none raise. A timed-out call's notice that was
  refused unanswered is sent again as it was. The wait counts toward the pool's
  per-task bound and the run's wall clock. Any other transient error after output, and
  this one with the gate off, raises at once. The call then fails, or the workflow lane
  parks it and runs it again from the start in a new session (`admitted_agent_fn`). A turn
  that ends `cancelled` or `error: cancel unacked` (a gateway stop or session reset
  cancelled it; a run cancel or step timeout cancels the task instead) raises
  `WorkflowStepInterrupted` through `StepStopWatch`, in both executors, so its
  cut-off text never becomes the step's result. The step still resolves to `None`,
  so the script runs on, but the
  runner ends a run that holds one `run_failed` with `where="interrupted"`, never
  `run_finished`. A turn the engine ended itself (`max_turn_requests`, `max_tokens`,
  `refusal`, any other `error:` reason, the tool-stall watchdog's `error: tool stall`
  included, or an unknown one: every class of `classify_stop_reason` but
  `succeeded` and `cancelled`) raises a plain `RuntimeError`
  naming the stop, so that step resolves to `None` with its stop on the
  `agent_finished` error and the run is not marked interrupted; `end_turn` and an
  absent reason keep their text. Every executor path (cold, pooled worker, unpooled
  overflow) writes the turn's usage row (`step_usage_row`) before either raise, and
  when the turn itself raises an `Exception` (a prompt the backend never finished, the
  pool's per-task bound), so a cut-off turn's spend is still recorded; a run cancel
  writes none. Otherwise the output passes
  through `redact_credentials` and `redact_exfiltration_urls` before it can reach a
  run record, history, or parent chat. A per-turn usage row is persisted with
  `surface="workflow"` on a best-effort basis, with deliberately **narrow** guards:
  one wide try around import plus context read plus persist would let a single
  import failure silently drop every row from the workflow surface.

  **Whose approval mode answers a step** (`dashboard/workflow_step_mode.py`). A step
  has nobody to ask, so what `AUTO_APPROVE` leaves to a person is refused unless a mode
  answers it. A run that a chat's turn started follows that chat, by the rule its
  sub-agents follow (`deny_override.spawned_child_follows_chat_mode`, `dashboard/answering_mode.py`;
  [security](security.md), "What Trust and YOLO ask"):

  | Call | The chat on Trust | The chat on YOLO, its own or the gateway's |
  |---|---|---|
  | First use of an AWS account and role; the browser's `js`, `cdp`, `http_get` and `upload` (`browser_card_ask.trusts_all_tools`) | passes | passes |
  | A command an unlocked deny rule refuses; a held Bot limit | passes for a rule that asks only below Trust, and for a kind the owner allowed in that chat (`session_approvals`), else refused | passes |
  | A rule held for a person (`deny_scope.held_for_a_person`) | refused | refused |
  | A rule a policy keeps at the YOLO stop | passes once the owner allowed that rule in the chat, else refused | the same |

  In any other mode all of these are refused. A mode's confirm of an AWS identity covers the
  step's own session. A run that a card's, an app's, a channel's or a teammate's turn
  started follows nothing, the gateway's YOLO included, and nor does a run or a rerun a
  Shared Crew teammate starts from the dashboard, whatever session its `X-Session-Key`
  names (`workflow_step_mode.launch_on_arrival` believes that header from an internal
  caller and the machine's owner alone). A sub-agent's run follows as the
  sub-agent does, a run that another run's step starts follows as that run does, and so
  does a sub-agent a step spawns (`answering_mode.followed_session`), whose denied command shows
  its card in the chat under Trust. A
  run no chat started is answered as the session that started it: a scheduled job's run,
  or for one from a dashboard page the gateway's YOLO alone; and a channel conversation's takes none
  (`RunLaunch.lender`, `answering_mode.of_session`, `llm_helpers_parts.tool_approval._answer_for`). Whether a run follows is read once,
  when the start request arrives (`launch_on_arrival`, on each route that starts a run) or
  `WorkflowService` is asked to start it, before either awaits anything, and
  `RunLaunches` keeps it in memory; the mode is read on each call, whatever turn the chat
  runs then. What a request read on arrival counts only while it is served: the run it
  starts, and each turn that run's end starts, go on in a copy of its context
  (`_Arrival.served`), and a run started there is read from the turn that asks. The owner's rerun
  follows as the run it repeats did, and another session's rerun as that session does. A
  restart forgets every launch, so a rerun of a chat's run from before it follows nothing. The service puts
  the launch on each step's `opts`, and both executors stream the step's turn under it
  (`under_launch`), so nothing else in the gateway reads it. Pinned by
  `test/test_workflow_step_mode.py`.

  **Person-only directives are refused out loud.** A step is never a person's
  turn and no session applier reads its stream, so a `USER_ORIGIN_DIRECTIVES`
  call (`set_project`, `reset_conversation`, `chat_tag`, `chat_rename`,
  `suggest_followup`) would otherwise leave only the tool's own "requested" text
  and no audit row. Every executor path streams with `agent_exec.step_on_event`
  as `on_event`, which wraps `person_only_directive_refuser`
  (`dashboard/session_directive_apply.py`, the one the cron turn uses) and also
  feeds the call's `agent_progress`: each completed call is refused with
  `refuse_user_origin_directive` (its wording, and a SEL `denied` row on the
  step's own session key), and the refusals lead the step's text before
  redaction (`agent_exec.step_text`, which also drops each line that only quotes
  a directive marker, `session_directive.strip_quoted_markers`). Nothing is applied. A `schema=` step is
  the exception: its text is parsed as JSON, and a refusal line ahead of a
  scalar reply would fail that parse and spend the step's re-asks, so there no
  refusal is put in front of the text and each refusal of a turn that returns
  goes to the runner's `_on_refusal`, which records it on the run's event
  stream as a `log` line `agent a<N> "<label>": <refusal>` between that call's
  `agent_started` and `agent_finished`, where the Workflows run view shows it.
  The label and the refusal (which names a `session=` step's own key) are each
  redacted, then cut to `CEILING_MAX_LABEL_CHARS` and `MAX_AGENT_ERROR_CHARS`
  (`test_a_refusal_log_line_bounds_the_label_and_the_refusal`). These lines
  are capped per run at the failed-task lines' limit, counted apart from them,
  the last saying further refusals are not logged
  (`test_refusal_log_lines_are_capped_per_run`); the SEL row records every
  refusal. A replayed call runs nothing, so it logs none. The cold path reads
  the step's `opts`; a pooled worker's `send_message` carries no options, so the
  pooled `agent_fn` sets the `_STEP_OPTS` context variable to them around the
  call (`WorkerPool.send` awaits the worker in the caller's task). Covered by
  `test/test_workflow_user_origin_directive_refusal.py`.
- **`agent_pool.build_pooled_agent_fn`** (warm sessions; the service default,
  `pool_agents=True`). Per-call sessions make every call pay a full cold start
  (subprocess spawn plus ACP `initialize` plus `session/new`, which loads the MCP
  toolset and system prompt), so an 8-agent run pays 8. The pool reuses the generic
  `acp.worker_pool.WorkerPool` to keep a small set of warm sessions keyed
  `wf-pool:{run_id}:{worker_id}`. Isolation is preserved because the engine hands
  each **concurrent** task a distinct worker; a **sequential** task reuses an idle
  worker after `provider.new_conversation()` (a fresh `session/new` on the live
  process, skipping spawn and initialize), falling back to a hard
  `SessionManager.reset` if that is unavailable or fails, so a reused worker can
  never carry prior-task context forward. A backend on the shared runtime (kiro,
  KAS, Codex) has the cheap reset, and so does claude's own `AcpClient`
  (`ACP_BACKENDS_CLIENT_NEW_CONVERSATION`, see claude-code-provider "A fresh
  conversation on the live adapter"); any other backend on its own `AcpClient`
  raises `NotImplementedError` naming the backend, and its reuse is the hard reset,
  logged at INFO as a cold start. Before that reuse the worker runs the Kiro account
  check (`SessionManager.run_identity_check`): it holds its session's lease from its
  first task to its last, so it never acquires again and a sweep only flags that
  session. A session the check flagged (`is_retiring`) takes the hard reset, whose
  re-acquire starts a session on the current account. Dead workers are retired and
  replaced.
  While steps wait for a turn, the pool resets a worker as soon as its step ends
  (`WorkerPool(prepare_ahead=True)`, `_WorkflowSessionWorker.prepare_reuse`): the
  previous conversation's sub-agent runs end, then the fresh conversation is made
  and the effort applied, beside other steps' turns instead of in front of the
  next step (a reset was 1.2-2.1 s of a 4.5-6.7 s step on a test host).
  Up to `max_workers // 2` spare workers may be started so a step need not wait for
  a reset; turns stay at most `max_workers`. A lone caller, and the last step of a
  run, prepare nothing ahead. The step's own `reset()` still runs the account check,
  the sandbox-tier check and the delete-delay read at the moment it starts, so a
  change made after the conversation was prepared reaches that step: a flagged
  account takes the hard reset, a tightened sandbox a fresh process.
  A prepared conversation older than `PREPARED_MAX_AGE_SECS` (30 s), or begun
  under an adopted config the watcher has since replaced (while it was made included), or whose KAS batch
  auto-approves something a PreToolUse hook now covers (`hook_projection_stale`),
  is not used: the step
  takes the full reset, so its session-start projection (agent spec, steering, MCP
  mounts) is never from before a change.
  A `session=<key>` call bypasses the pool entirely, since it needs a stable named
  session rather than a reset-between-uses worker. So does a `backend=` call: every
  warm worker runs the default harness, so it runs on a one-shot unpooled session.
  A `memory=True` call does too: warm workers follow the setting.

  Per-call `agent` / `model` / `cwd` / `effort` overrides each get their **own** warm
  sub-pool, so a multi-specialist fan-out still gets warm reuse per specialist and
  a worker built for one identity never serves a call that asked for another.
  Distinct identities are capped at `max_identities` (default 8); beyond that a
  call runs on a one-shot unpooled `wf-unpooled:{run_id}:{i}` session, so total
  live workers stay bounded at `(max_identities + 1) * max_workers`. Pool teardown
  (`shutdown`) releases then `destroy()`s each session: `release(cleanup=True)`
  alone would not reap a `wf-pool:` key (its file-cleanup branch only fires for
  `subagent:` keys), leaking a warm `kiro-cli` process across runs.

  **On the launching chat's KAS process** (`workflows/shared_nodes.py`). Both
  executors acquire a step's session through `acquire_step_session`: when
  `shared_host` names a runtime, the session opens there through
  `SessionManager.open_task_session(runtime=...)` (registered like a task-run step,
  its provider carrying the step key so its per-turn tenancy claim binds it), and a
  model the step or run names is applied per session (`apply_configured_model`).
  `shared_host` answers the launching chat's runtime only when `agent.session_sharing`
  is on, the chat's provider is live and `is_session_sharing_eligible` (on KAS,
  `runtime_hosts_subagents`), the runtime is KAS, the step names no effort, backend
  or `session=`, the run carries no `extra_env`, member context or non-persistent
  memory mode, the agent has no configured session effort, the step's `cwd` is unset
  or the chat's folder, the chat's process carries no AWS profile the step would not,
  with the runtime fabric on, while other chats may be on that process, the engine starts no
  MCP server itself for the step's agent and has a place left for its web servers
  (`fabric_session_verdict.ride_refusal`),
  and fewer than `KAS_SHARED_NODES_PER_PARENT` (8) steps sit on it, whatever
  `limits_off.PARENT_PLACES` says (that switch lifts the sub-agent bound only).
  A ninth step takes the dedicated path; on a gateway whose chats share processes
  its `wf:`/`wf-pool:` origin is pooled
  (`chat_runtime_sharing.SHAREABLE_ORIGINS`), so the pool may place it on any
  of its processes, the chat's own included, up to the per-process session bound.
  Otherwise, and
  whenever the shared open raises or `open_task_session` takes its own dedicated
  path, the step gets the `get_or_create` start above with every argument it had.
  The same holds when the chat no longer answers for that runtime once the open
  returns (the account check the open runs can flag or replace the chat).
  A shared step's session is always destroyed at its end on the cold path, and at
  `shutdown` on the pool. Covered by `test/test_workflows_shared_nodes.py` and the
  opt-in live lane `test/test_workflows_shared_nodes_real.py`.

  `_MAX_TURNS_PER_STEP` is imported from `agent_exec` rather than duplicated, so
  one edit retunes both paths; `test_workflows_agent_pool.py` pins them equal.

  **A run an app started is governed as that app.** Its execution context carries the
  app (`ExecutionContext.app`, set by `ctx.workflows`, [app-kit-platform](app-kit-platform.md)
  §53), and `WorkflowService._runner` hands it to both executors: besides the spawn
  vetting above, every step streams with `app=<name>` (`agent_exec.step_gate_app_kwargs`),
  so the gate judges its tool calls under the app's own profile, and every step session
  opens with `owning_app=<name>` (`shared_nodes.owning_app_kwargs`) on a process of its
  own, never a chat's shared KAS process. The session-tool-policy route withholds Kiro
  Crew's own managed servers whole from such a step (`app_workflows.step_session_app`),
  since a step's key names a run and no app, so nothing a Crew tool starts from it runs
  as the person; and the auth middleware attributes the step's own internal calls to
  the run's app (`derive_caller_app`, `app_workflows.live_step_run_app`), so these routes
  refuse them as they refuse the app, and a step whose run the registry does not hold is
  `caller_record_missing`. A run nobody attributed to an app passes neither keyword and
  is unchanged. Pinned by `test/test_app_workflows_sdk.py`.

  **A step's tool calls are judged as the step's agent.** Both executors also stream with
  `agent=` from `agent_exec.step_gate_agent`: the agent the live session on the step's key
  runs, when the session manager records one (a `session=` step can reuse a session another
  agent started), else the agent the step asked for. So a task profile bound to that agent
  judges the step's tool calls when no app's profile does. Pinned by
  `test/test_workflow_step_task_profile.py`.

Named workflow sessions retain their provider and conversation, not their turn
lease. Both adapters release every successfully acquired named lease in a
`finally` block with `cleanup=False`, on success, exception and cancellation.
A failed or cancelled acquisition must not release a lease held by another
caller. A later call on that same name reuses the retained history.

Pool init failure is caught and falls back to `build_agent_fn`, so pooling can
never break a run start. The runner's `on_complete` hook fires on every exit path
(success, failure, cancellation) to shut the pool down, so warm sessions are always
released.

- **`agent_pool.admitted_agent_fn`** (the task-queue wrapper, applied by
  `WorkflowService._runner` to WHICHEVER of the two adapters above it chose,
  when a `RunnerAdmission` is attached). Each `ctx.agent()` call becomes the row
  `workflow:{run_id}:agent{n}` (`kind=workflow_agent`, `params={run_id, call,
  agent, session}`, `provider=<model override>`, class `unknown`):
  written before the call runs (write-before-ack), admitted through the lane
  (memory-pressure defer, effective-cap slot, lease + generation), marked
  `running`, and settled `done` / `failed` / `cancelled` from the outcome. That
  mark is a FENCE: `admit` committed `starting` one statement earlier, so a
  refusal is a newer owner or a store outage, and the call does not run under a
  row that reaches no WAITING state (the dependency park below could not
  persist) — the row is failed and the wrapper raises `RunnerAdmissionRefused`
  (`taskq.md` § Every store write whose result is DISCARDED). The
  wrapper is a coroutine on the gateway's loop, so every one of those writes is
  off-loop: `accept_async`, `admit` (which routes its own store touches through
  `_db`), `running_async`, `done_async` / `fail_async`. The `except
  CancelledError` arm keeps the SYNCHRONOUS `cancel` -- an `await` there can be
  interrupted before the write is submitted, and a dropped terminal write leaves
  the row active for the next boot's reconciler. That arm only covers a cancel
  landing on the CALL; a run cancel or the wall-clock ceiling arriving while the
  call is still waiting for a lane slot, or while it is parked in
  `waiting_dependency`, is settled `cancelled` by the admission itself
  (`taskq.md` § Runner adapters), so a cancelled run leaves no `workflow_agent`
  row behind and none is left `queued` for a dispatcher this kind does not have.
  A cancel landing between the two, while the `running` mark is written, meets
  the same synchronous `cancel` around `running_async`: `admit` has already
  handed over the lane slot and the lease, and nothing else would give them back.
  A
  dependency error the adapters recognise parks the row in `waiting_dependency`
  with its slot released and re-runs the call on the wake, at most
  `DEFAULT_MAX_ATTEMPTS` times; terminal signals fail it. The lane for a run is
  its launching `session_key`, or `system` when the run has none or was
  launched by a cron / hook (`lane_for`). Pinned by the taskq tests in
  `test_workflows_agent_pool.py` (cap beneath `max_workers`, a mid-run cap
  change, `fixed` mode, rows per call, failure and rate-limit settlement, a
  cancel while queued for a slot, a cancel while parked on a dependency, a call
  whose row descends from the slot holder, and the attach sweep over a row that
  was accepted and never claimed).

With the `runtime_fabric` preview off (the default), the gateway passes main's
fixed workflow agent concurrency, `concurrency=4`
(`dashboard/server_runtime/workflow_startup.py`): there is no agent budget, so
each run's warm pool and fan-out stop at 4. With it on, the gateway sets none
(`concurrency=None`): a run's agent calls are bounded by the gateway's agent
budget, which each step claims before its session starts, and the warm pool is
sized from that budget's limit (`AGENT_BUDGET.limit()`). The
pool is lazy, so the size is a ceiling on live workers, never a count started up
front, and it spawns at most two at a time. A caller that passes a `concurrency`
keeps it as both the run-global cap and the pool size. The run **ceiling** is
unaffected by that and is config-driven.

### HTTP surface

Registered in `dashboard/server_runtime/mcp_routes.py`, handled in
`dashboard/handlers/workflows.py`. These back both the chat `workflow_*` MCP tools
(which call them with `X-Internal-Secret`) and the Workflows dashboard tab; the
caller's `X-Session-Key` header becomes the run's `author` and `session_key`.

Before author, source run, intent run, saved-definition run or subtree rerun
calls the service, ordinary transport authentication applies, and then a split by
caller class:

- **Source, intent, saved-definition and rerun launches** (`POST /api/workflows/run`,
  `/run_intent`, `/definitions/{ref}/run`, `/runs/{run_id}/rerun`): a dashboard-user request (no
  `internal_auth`, `app == ""`) must be the dashboard owner
  (`require_owner_dashboard_request`, 403 `owner_only`). An `X-Internal-Secret`
  loopback caller (the chat `workflow_*` MCP tools) keeps the controls that already
  govern it. `POST /api/spawn` and `POST /api/crons` gate the dashboard-user class
  the same way. `POST /api/workflows/author` does too, before it reads the body:
  authoring is a model turn whose prompt carries the owner's saved workflow sources.
- **A start the model asks for** (an `X-Internal-Secret` caller on the four launch
  routes: the `workflow_run` and `workflow_rerun_subtree` tools) is held to the
  sub-agent spawn ladder while the gateway's approval mode
  (`DashboardState.gateway_approval_mode` holds the `--approval` flag, which
  `service_boot` passes to `start_dashboard` and `start_api_server`; each sets it on
  its state as soon as it builds it, before its runner serves a request; with no flag
  the start reads `agent.approval_mode` live through
  `approval_mode_live.configured_approval_mode`, keeping the boot copy
  `DashboardState.boot_config` while the `agent` section is degraded, as every
  reader of the mode does) is `interactive` or `reads`
  (`dashboard/handlers/workflow_start_ask.model_start_refusal`). It runs after the
  route's body, memory-scope and folder checks and before admission reserves
  capacity. The rungs are `subagent_manager/admission/start_rungs.admitting_rung`,
  the ones `spawn_impl` climbs, read on the caller's own `X-Session-Key` with the
  launch the start makes (`workflow_step_mode.launch_read`: the session it follows and
  whether the asking turn follows that session's mode) and the owner's-grants mark read
  as `POST /api/spawn` reads it (both when the request arrives,
  `workflow_start_ask.read_arrival`), and the lineage root `spawn_impl` derives
  (`start_rungs.lineage_root`: a `subagent:` caller's line starts at its live
  record's root): YOLO, a trusted session (an `auto` approval policy, which a cron
  job set to `auto` gives its session, or the live Trust of the scheduled job that asks,
  one its Bot lends it included), `hooks.auto_approve_subagent_spawn`. A start
  a non-owner's channel turn asks for (`messaging.owner_grants.dispatch_withheld`)
  climbs none of the three, and its prompt is asked under that mark
  (`owner_grants.asked_about`), so the approver's YOLO and Trust answers skip it, as
  for its spawn. Past them, one prompt through
  the manager's `_on_spawn_approval` with request id `workflow:<hex>` and title
  `workflow_run(<preview>)` or `workflow_rerun_subtree(<preview>)`
  (`spawn_preview.spawn_approval_reason`: redacted, screened, clipped); the Telegram
  and Discord cards read that call and ask "Approve workflow start?"
  (`spawn_approval_delivery.prompt_heading`). The preview is
  what would run (the source, the intent, `/workflow <ref> [input]`, or the run and
  call to rerun from with any edited source), followed by ` args=<JSON>` when the
  body carries a non-empty `args` object, since the routes hand it to the run and a
  task plan with no `input` takes `args.input`; the suffix is inside the one
  `TASK_PREVIEW_CHARS` clip, so a long preview cuts it, and the dashboard card then opens the
  whole text (`spawn_preview.openable_text`, at most `WHOLE_TEXT_CHARS`, which is all a parked start keeps of it). `model_start_refusal` reads each
  CRLF in that text as a line break before it calls the helper, and a lone carriage
  return still hides the text. A step session (`wf:`, `wf-pool:`,
  `wf-unpooled:`, `wf-worker:`) asks under its run's origin session, so the card
  shows in the chat that started the run. The approver answers for the session the start
  follows (`deny_override.asking_for_session`, `""` for none), so that chat's Trust or
  YOLO answers a step's start with no card, as its spawns'. The prompt stays open as long as a spawn's does (the callback's
  own window). The wait holds no MCP worker: the start is parked in
  `workflow_start_ask._PARKED` under its request id, and the route answers
  `202 {"code": "workflow_start_pending", "approval": <id>}` as soon as the prompt has
  started (that first request comes from the MCP dispatch worker, so it waits on no
  person; a prompt the callback decided before its first wait answers in it).
  The tool's parked step (`mcp_tools/workflows._StartStep`, a `DeferredTool`) posts the
  same body again with `approval: <id>`; each of those waits one `ASK_WAIT_SLICE_SECS`
  slice, and the route answers pending until the prompt is decided, and on a yes runs that request
  on to admission and start, so its own checks run again; the approval is spent
  then. A parked start is bound to the asking session, the route and a hash of the
  start's own fields: any other collect, a second collect, or one after a restart
  answers 403 `workflow_start_not_approved`. `withdraw: true` with the id (the
  step's `cancel`) drops it and cancels the prompt. A body carrying `approval` or
  `withdraw` is answered from `_PARKED` before the mode is read, so under any mode
  an id the process does not hold answers 403 and a collect or a withdrawal never
  starts a run of its own. A decided start nobody collects
  is dropped after `START_ASK_KEEP_SECS`. At most `MAX_PARKED_STARTS` (64) starts are
  parked at once, open or decided and not yet collected; checked after the last
  await before the insert, so concurrent starts cannot pass it, a start that would
  park past it answers 429 `workflow_start_busy` with a warning in the operator log, and the
  parked ones stay collectable and withdrawable. A denial, a host decline, a failed
  callback, a cancelled prompt, no manager or no callback answers 403
  `workflow_start_not_approved`, and `SpawnApprovalUnreachable` answers 403
  `workflow_start_unanswerable`. Neither reply names a setting; the operator log
  line does. An approved
  start is admitted and run like any other, and its steps keep their own approval
  policy. Under `auto` and `yolo` a start without those two fields, and for every
  dashboard-user and app caller any start, returns from the check at once. Pinned by `test/test_workflow_start_ask.py` and, through
  the launch routes, `test/test_workflow_start_ask_routes.py`.
- **App-owned callers** are refused on every workflow route that runs
  `_private_memory_refusal` (launch, author, list, detail, cancel, rerun) with 403
  `dashboard_user_required` and an error that says why: an app token, and an
  internal caller whose session an app owns, such as a script cron the app
  registered with `ctx.cron.add_job` (`derive_caller_app` reads the job's
  `created_by="app:<name>"`). Pinned by `test/test_workflow_definition_handlers.py`.
  An app runs the workflows it ships through the in-process `ctx.workflows` seam
  instead ([app-kit-platform](app-kit-platform.md) §53), which leaves these routes as
  they are.
- **Definition create and update, run promotion, and update from a run** (its
  preview included) are owner-only for every caller.
- **Run list, detail, cancel and rerun** go through `workflow_memory.authorize_run`
  (the list keeps only the runs it admits); rerun does so after the owner check above.
  `authorize_run` takes a dashboard session as the owner, so list, detail and cancel
  first refuse a dashboard session that is neither the owner nor an admitted teammate
  with 403 `owner_only`; internal callers keep their run binding.

The session's canonical execution record is captured before asynchronous
dispatch; missing or malformed member identity refuses instead of selecting Global.
Run list/detail/cancel keep ordinary execution permissions. A permitted rerun
retains the original run's member/store and strictest privacy mode, even when an
internal-secret caller requests it from another member. Member stores add no separate cross-member ACL.
The rerun's `author` and `session_key` are a different matter: they name the session
whose Trust the new run's spawns borrow (`slack.gateway._spawn_parent_slot`). The
dashboard owner's rerun keeps the prior run's origin. Every other caller's rerun,
edited or not, is bound to the caller's own `X-Session-Key` (blank when it sends
none), exactly as a fresh run from that session would be. So another session cannot
launch a script under a trusted chat's identity. Which chat's approval mode the new run's
steps answer under is decided apart from both ("Whose approval mode answers a step").

| Route | Body / params | Response |
|-------|---------------|----------|
| `POST /api/workflows/author` | `{intent}` | `{ok, source, meta}` or `{ok:false, errors}` |
| `POST /api/workflows/run` | `{source, args?, name?, budget_total?, timeout_secs?}` | `{run_id}` or `{error}` (400) |
| `POST /api/workflows/run_intent` | `{intent, args?, name?, budget_total?, timeout_secs?}` | `{run_id}` immediately |
| `GET /api/workflows/runs` | | `{runs: [...]}` compact, newest first |
| `GET /api/workflows/runs/{run_id}` | | full snapshot incl. `events`; adds `plan` under `?plan=1` when one is readable (404 if the run is absent) |
| `GET /api/workflows/runs/{run_id}/agents/{agent_id}/transcript` | | `{entries: [{kind, text, status?}], dropped}`, one step's kept transcript ([A step's transcript](#a-steps-transcript)); the owner's or a teammate's dashboard only (403 for an app token and an internal caller), then the run's scope gate; 404 `workflow_step_transcript_missing` when the run is absent or nothing was kept |
| `POST /api/workflows/runs/{run_id}/promote` | `{name?, description?, slug?}` | save exact source from a finished run or paused TaskRunner plan; 404 when unknown, 409 when not promotable or only a restored redacted source remains |
| `GET /api/workflows/runs/{run_id}/update-definition` | `?workflow=` id or slug, optional | `{target, diff, unchanged, format_mismatch, run_source_sha256}`: the definition an update would revise (`id`, `slug`, `name`, `revision`, `format` only), the uncapped diff from its current source to the run's (empty when they are equal or their formats differ), and the digest the POST sends back; without `workflow` the target is suggested and may be `null`; refused as the POST is |
| `POST /api/workflows/runs/{run_id}/update-definition` | `{workflow, expected_revision, expected_source_sha256}` | append the run's exact source as the definition's next revision; 404 `workflow_run_not_found` / `workflow_definition_not_found`, 409 for a saved invocation, an unfinished run, a restored redacted source, a run source that changed since the preview or a stale revision, 400 on an unchanged source, a format mismatch or an invalid script |
| `POST /api/workflows/runs/{run_id}/cancel` | | `{run_id, cancelled}` |
| `POST /api/workflows/runs/{run_id}/rerun` | `{from_index?, source?}` | `{run_id, from, replayed_before, edited}`; 400 on an invalid edited script, 404 on an unknown run |
| `GET /api/workflows/definitions?q=` | optional local match query | `{definitions: [...]}` |
| `POST /api/workflows/definitions` | `{source, format?, name?, description?, slug?, exact_slug?, derived_from?}` | explicitly save a validated definition; format defaults to `python`; with `exact_slug: true` a used slug is 409 `workflow_slug_taken` instead of a suffixed one |
| `GET /api/workflows/definitions/{id-or-slug}` | | one definition including revisions and lineage |
| `PATCH /api/workflows/definitions/{id-or-slug}` | `{source, expected_revision, name?, description?, slug?}` | append a revision; 404 when unknown, 409 on stale revision |
| `DELETE /api/workflows/definitions/{id-or-slug}` | | owner only; tombstone the definition and answer `{ok, id, removed_at}`; 404 `workflow_definition_not_found` when unknown or already removed; one SEL `api_access` row with outcome `completed` per removal |
| `PUT /api/workflows/definitions/{id-or-slug}/apps` | `{allowed, expected_revision?}`, optional `?expected_id=` | owner only; allow Crew API apps to run the current revision (`apps_allowed_revision` on the record), or stop it; a later revision is not allowed until the owner allows it again; 409 `workflow_definition_conflict` when `expected_revision` is not the current revision; 400 `workflow_apps_unsupported` for a `task-plan` definition, 409 `workflow_definition_builtin` for a built-in, 404 when unknown; one SEL `api_access` row with outcome `completed` |
| `POST /api/workflows/definitions/{id-or-slug}/run` | `{input?, args?, budget_total?, timeout_secs?}` | run the exact saved revision; 404 when unknown, 409 on execution admission rejection, 409 `app_disabled` for a `task-plan` definition while Task Runner is off, 503 when its executor is unavailable |

Every mutation route that accepts JSON requires a top-level object. A syntactically
valid scalar or array is rejected with 400 and `code: invalid_json` instead of
reaching field access and surfacing as an internal-server error.

When the service layer itself raises, the author, source run, intent run and
subtree rerun handlers catch it and return a structured JSON 500 `{error, code}`
with a stable per-handler code (`workflow_author_failed`, `workflow_run_failed`,
`workflow_run_intent_failed`, `workflow_rerun_failed`) instead of an opaque 500
with no body, so a caller can tell a deterministic fault from a transient one.

With no `workflow_service` on state, every route answers 503.

Every response body passes through `_redact_obj`, which redacts dict **keys** as
well as values: agent output is parsed straight into these structures, so a
credential can arrive as a mapping key, and a values-only walk would pass it
through untouched. Two credential-shaped keys can collapse into one redacted key;
losing a pathological key beats leaking the secret.

`_opt_int` coerces `timeout_secs`, rejecting `bool` and any non-`int`, so a
malformed value becomes `None` ("no override") and can never widen or remove a
run's ceiling.

The other loosely typed launch fields are read the same lenient way, never
refused: `_opt_str` reads a `name` on `/run` and `/run_intent` as absent unless
it is a string, so an object or list never becomes a run's name, and
`_rerun_from_index` reads a rerun's `from_index` as 0 unless it is a whole
number, clamping a negative one to 0 (a `bool` would otherwise replay call 0).
`_opt_title` reads the fallback `title` on all three launch routes the same way:
an object, list or boolean is absent, so it never titles the chat with its repr,
while a string passes unchanged and a non-zero number keeps its text (zero stays
absent).

A rerun keeps the fallback `title` and `folder` its run was launched with, so a
rerun whose chat slot is gone lands in the same titled, filed slot as the run it
repeats.

The originating chat slot is the open tab showing the run's session: the key's
fold (`dashboard_slot_key`), or the published tab name when that is an open Task
Runner result chat (`task-review-<token>`). A `workflow-<run>` result tab is not
an originating chat and never receives a second run's result; the lookup keeps
the fold for its key, so a second run mints its own `workflow-<run_id>` tab. When
the originating chat slot is gone at delivery (the common case for a
webhook-driven run, whose ephemeral session is destroyed when its turn ends),
`inject_workflow_result` falls back to a dedicated `workflow-<run_id>` slot
instead, titled `Workflow: <name or run_id>` and unfiled. `workflow_run` takes
two optional arguments that apply ONLY to that fallback slot: `title` sets its
title (so many runs of one workflow are told apart) and `folder` files it under
an EXISTING sidebar folder (an id or a `/`-path). The
folder is resolved to an id server-side in the `/api/workflows/run` handler,
AFTER the run body validates and BEFORE the run starts, through the one
read-only resolver (`_resolve_chat_folder_id`) — NOTHING is created, and a
folder that does not exist or is ambiguous rejects the run with a 400 the caller
sees rather than being silently dropped. The fallback slot is filed under that
id only if it still exists at delivery; a folder deleted meanwhile is not
used. The retained `title`/`folder_id` on the run handle are
length-bounded on every construction path, so a direct POST cannot store an
unbounded value. The fallback slot is linked to the originating session's
transcript, so its saves write that transcript's metadata line: a chat closed
before its run finished keeps its name and filing: with no `title`, the slot
takes the line's stored title (restored as a reload restores it), and with no
`folder` that still exists and accepts the run's store, the line's stored folder
under the same two checks, both read by `inject_bound_workflow_result` before it
creates the slot. The default title and unfiled placement apply only when the
line has none or could not be read, and a usable argument always wins over the stored
value. From the same read
the slot takes the line's workspace and Crew Mode conductor, and its pin, tags,
colour, row mute, "mute sessions it opens" and auto-compact threshold
(`tab_marks.seed_tab_marks`, through the codec's own readers),
which the line holds as the tab's own, so its first save does not write the chat
unpinned, untagged and uncoloured. It takes the line's project directory too, and
the person's pick beside it (`transcript_binding.seed_project_line`, the codec's own
project reader, so a live tab on the same chat keeps its newer directory), so the
tab runs in the chat's repository and its first save keeps the directory on the
line; its agent namespace
(`agent_kind`) is the one of the agent it gets from the run's record (`member`
for a member's name, else `template`). Only the delivery that creates
the fallback slot titles and files it: a re-fire into an existing one leaves its
title and folder as they are. A live originating session is never titled or
filed by these arguments, and incognito/temporary runs still get no fallback
slot.

A new fallback slot is a slot allocation, so it tests the same live-session
ceiling as every other allocator (`live_slot_count() >= MAX_LIVE_SLOTS`, 500).
At the ceiling both delivery paths (`inject_workflow_result` and
`inject_bound_workflow_result`, the latter before it binds the run's identity)
create nothing, log one warning naming the run id, and return `False`; the result
stays on the run record (`workflow_status`, the Runs view). The test keeps a
workflow whose origin is gone on every run from filling the slot table, which
would answer the person's own new chat with 409 `slot_cap_reached`. A re-fire into an
existing `workflow-<run_id>` slot and delivery into a live originating chat
allocate nothing and are not tested. A slot an app owns or a script cron opened
under the `workflow-<run_id>` key is never adopted as the fallback
(`slot_ownership.app_holds_gateway_key`): the delivery returns `False` and the
result stays on the run record.

Live progress reaches the browser as a `workflow_run_event` WS broadcast carrying
the redacted event plus the run's `session_key`, and the frontend
(`website/src/components/workflows/runModel.ts`) folds the stream into a phase tree and a
budget snapshot. A run belongs to the chat tab its `session_key` names (`runBelongsToSlot`):
the tab's own `dashboard:<key>`, or, for a tab whose turns run on a linked session (a cron
tab on `cron:<id>`, a channel tab on `slack:<ts>`), the tab's `linked_session_key`, so that
tab's progress bar, Activity panel run list and sidebar spinner show the runs its own agent
started. On a terminal state, `dashboard/workflow_inject.py` posts the
result into the originating chat slot and starts (or queues) an agent turn so the
user gets a synthesized answer rather than a raw blob. That turn's prompt is the
gateway's own words: it lands as an `inject` row (`injectKind: workflow`) on both the
idle and the queued path, never as the user's bubble, and runs as a synthetic payload.

A finished run's message carries its result as a `json` block when the serialized
result is at most `_MAX_RESULT_CHARS` (4,000) characters. A longer result is cut to
that many characters and shown in a `text` block, after a line that says it was
truncated, gives both sizes and names the `result` field of
`workflow_result('<run_id>')` as the complete value. A cut JSON document is not JSON,
so a preview is never labelled `json`. A result `json.dumps` cannot serialize is shown
as its `str()` form, in a `text` block too. The message also lists the files the
result names under `Artifacts`: an absolute POSIX path with a file extension (one
right after `~`, `}` or `)`, such as `~/r.md`, `${HOME}/r.md` or `$(pwd)/r.md`, is
relative to a home or a variable and is not listed as the root path `/r.md`, nor from
a later folder on, so `~/C++/n/r.md` is not `/n/r.md`), and on a
Windows gateway also a drive-letter path (`C:\dir\file.ext` or `C:/dir/file.ext`)
whose folder names may hold a space between words, parentheses, `~` or a dot
(`v1.2.3`, `Node.js Projects`), though not end in one. The path takes as many
folders as it can and then the file, so prose after a file (`and/or`, `km/h`) never
drops it. The trade-off: a relative path written after a space has a folder's shape,
so `C:\a\x.py and test\y.py` is listed as one path. A file name with a space is not
listed, since it cannot be told from prose that names a file further on. On Windows
a POSIX path right after a drive colon is not listed either, so a drive path or URL
the grammar rejects never shows as `/x/y.md`.

An agent the run ends before it finishes has no `agent_finished`: `_RunContext.agent()`
records that event only after its call returns, and a cancel leaves the call by
`CancelledError`, which is not the `Exception` its handler catches, whether an operator
cancelled the run or the wall-clock ceiling cancelled the script task before recording
`run_failed` (`where="ceiling"`). A budget ceiling cannot leave an agent in flight:
`BudgetExceeded` is raised before `agent_started` (see the order of operations above).
The views therefore derive that agent's state from the RUN status, not from an
event of its own (`runModel.agentState`): an agent with no finish reads as running
only while the run is `running` or `paused`, and as **stopped** once the run is
terminal (`finished`, `failed`, `cancelled`), drawn with the `Square` stop mark the
subagent surfaces use for the same state and named with the chat stop card's
catalog entry. The current phase of a cancelled run reads as **stopped** too, never
as a success: the run ended inside it, so the phase did not complete. So does an
earlier phase the run ended inside: `pipeline()` has no barrier between stages, so a
later phase can start while an earlier one still has an agent in flight, and that
phase reads **stopped** rather than ok beside its stopped row. A `finished`
run's current phase is ok and a `failed` run's is failed. A resumed host run reuses
each step's agent id (`taskrunner:<index>`), so a step a pause or a gateway restart
cut has no finish and then a second `agent_started`: the fold marks the earlier row
`stopped` when the same id starts again, that row reads **stopped** whatever the run
status, and both phase verdicts skip it so the retry decides them (pinned by
`website/src/test/workflowRunModel.cutStep.test.tsx`). The tree
(`WorkflowRunTree.tsx`) and the graph (`planModel.ts`, `WorkflowRunGraph.tsx`) share
the rule so one run cannot read two ways; pinned by
`website/src/test/WorkflowRunTree.cancelledAgents.test.tsx`,
`WorkflowRunGraph.test.tsx` and `workflowPlanModel.test.ts`.

### A step's transcript

Nothing else keeps a `ctx.agent()` step's turn: its session and the harness's own
record end with the step. So the runner gives each live call a
`step_transcripts.StepTranscript` in its opts (`_transcript`, added after the replay
fingerprint like `_on_progress`), and `agent_exec.step_on_event`, on every executor
path, adds to it what the step streams: reply text and reasoning, each through its own
`StreamRedactor` (a chunk opens its entry when it arrives, a sentence's last plain word
released with it; what the redactor held is released at any other frame into the
newest entry of its kind, and flushed at the turn's end, as the sub-agent card's
reasoning is, or by the transcript's `settle()` in the runner's `finally` when the step
settles without one), and each tool call as one
entry, kept under a digest of its id, with its latest status and the same redacted,
cut title `agent_progress` shows, the status cut the same way. Every pass runs in full
under `redaction_switch.always_scan()`, whatever the owner's redaction setting: a run
started from the chat turn streams inside its seam, and a teammate reads the
transcript. A tool's output is not kept.
Every attempt the stream carries stays, in order (a `schema=` re-ask, a transient
retry, a dependency re-run), and the first reply or reasoning chunk after an attempt
ends (`close()`) opens an entry of its own, so a re-ask's reply never reads as the
end of the rejected one. So do the first chunk after a model fallback or a completion
(a timed-out prompt's continuation) and the CLI's notice of an interrupted tool: a steering
note cut before them does not take them in. Memory only, in one table keyed by (run id, call id): a
transcript joins at its first entry, so a call still queued for a slot holds no room;
the table keeps `MAX_STEPS` (100) across all runs, each to its latest
`MAX_CHARS` (50,000, a sub-agent's `STREAMING_TEXT_MAX_CHARS`; each entry counts one
character beyond its text), dropping its oldest entries and cutting only redacted
text, and marks it `dropped`. Past `MAX_STEPS` the table lets a settled transcript go
before a running one: the oldest whose call settled (`settle()`, only in the runner's
`finally`, never an earlier attempt's `close()`), or the oldest when none has. It keeps
the keys of the newest `MAX_STEPS` it let go, so such a step reads back with no entries
and marked `dropped` (the view says earlier parts were dropped) instead of the 404 a
step that never streamed answers. A text or reasoning entry still empty is left out of
the read. Every step of a run that left the registry answers 404; what the table still
holds of it stays in memory, unread, until the table lets it go. A
replayed call, a step that failed before its first event, and a TaskRunner step
(`taskrunner:<i>`, run through `execute_single_task`) have none; nothing survives a
gateway restart.

On the Runs list (`WorkflowsRuns.tsx`) the tree gets the run id, and each `a<N>` row
becomes a button that opens the step's transcript read-only beneath it
(`WorkflowStepTranscript.tsx`): reasoning collapsed, reply text as markdown, each tool
call with its status, re-read every few seconds while the step runs, once more when it
ends, and on every open. A running step
with nothing kept yet shows "Waiting for events…"; a settled one says no transcript is
kept. The chat's progress bar and session-sidebar trees take no run id and stay
unclickable. Pinned by `test/test_workflows_step_transcripts.py` and
`website/src/components/workflows/WorkflowRunTree.transcript.test.tsx`.

### Plan preview and the graph view

The event stream says what a run DID. `workflows/preview.py` says what its script
SAYS it will do, so a run can be drawn as a flow chart before its first agent
starts and lit up as it goes. `plan_from_source` reads the already-validated source
with `ast` and returns `{phases: [{title, certain, nodes: [{kind, label, certain}]}],
truncated, titleLimit}`, or `None` when no plan is readable. `None` and an empty plan
are deliberately different: the run-detail response then OMITS `plan` rather than
sending null, so the view can say "no plan" instead of drawing an empty one. A
task-plan source lands there, having no `workflow(ctx)` entrypoint.

Deriving the plan parses the script, and only the graph mode draws it, so it is
**opt-in**: `GET /api/workflows/runs/{run_id}` reads it only under `?plan=1`. The run
panel polls that endpoint every couple of seconds while the run can still change, and
the tree mode must not pay for a parse it never renders. A workflow run that has ended
is read once, and again only if its Runs list row then reports another checkpoint
error; a listed run whose last detail read failed keeps polling until a read
succeeds, so a transient error notice clears; a run gone from the list is read until a
read fails, so a deleted run shows its 404, and then not again. A running or paused
run, a host run (a TaskRunner project, which its host can retry or re-plan under the
same id), and any run while the list cannot be read keep the poll. Pinned by
`website/src/components/workflows/WorkflowsRuns.detailPoll.test.tsx`.

Every retained field is bounded. `MAX_PLAN_PHASES` / `MAX_PLAN_NODES` bound how MANY
rows come back and set `truncated`; `MAX_PHASE_TITLE_CHARS` bounds a phase title, and a
node label is bounded by whichever cut the RUN will apply to it. A literal `label=` is
the runner's own label, which it never cuts, so `MAX_LABEL_CHARS` bounds it. A label
that falls back to the prompt is cut by the runner at `RUNNER_PROMPT_LABEL_CHARS`,
because the runner emits `label or _fallback_label(str(prompt))`, which cuts the redacted
prompt at forty characters -- and its `or` and its `prompt` are mirrored: a falsy
`label=""` loses to the prompt exactly as a missing one does, and
`prompt` is read under both its positional and keyword spellings. Drawing a label the
run will not emit makes a planned box rename itself the moment it lights up. Both cuts go through `_bounded`, which
**redacts first and cuts second**. The order is load-bearing: the response-level
redactors match a credential by its full shape, so a cut landing inside one leaves a
prefix they no longer recognize -- measured against the real redactor, 33 of a
40-character `ghp_` token and 19 of a 20-character AWS key id survive a cut-then-redact
order. A title is cut before anything retains or compares it, so phase reuse and the
stored row cannot disagree. The bound travels as
`titleLimit` because the consumer pairs a plan row with a `phase_started` event by
title and the runner emits that title whole: without the number, a cut title would
read as a phase the plan missed.

A `ctx.agent` box is filed where the runner files the call, under `phase or` the
current phase, for a plain call and for a literal `ctx.parallel` element alike: a
string-literal `phase=` names its phase, and a falsy one (`phase=""`) keeps the current
phase. A box filed under the wrong phase shifts every later box of that phase, because
the graph pairs boxes by position. A box that may not run (inside a branch or loop) and
names a phase gets an `unknown` `phase` node in that phase too, since the region's own
marker sits only in the current phase.

An `unknown` node is the whole safety property. A construct whose shape depends on a
runtime value is never guessed at: `if` / `for` / `while` / `try` (and `try` with
`except*`) / `match`, a
conditional expression, the part of an `and` / `or` or a chained comparison the run may
skip, an `assert` message (each fenced as an `if` in front of the first node it draws,
so a part that draws nothing gets no fence), a comprehension, `ctx.parallel`
over anything but a literal
list or tuple, `ctx.pipeline`, `ctx.workflow`, a `ctx.phase` whose title is not a
literal (the title is read positionally or as `title=`, as the runner accepts both), a
`ctx.agent` whose `phase=` is neither a string literal nor a falsy constant, and
a call into a helper the script defines (inside `workflow(ctx)`, or at module level
and either handed the context or reading the injected global `ctx`, directly or
through another such helper) each contribute exactly one `unknown` node
naming the construct, and every node found inside such a region is `certain: false`.
`MAX_PLAN_PHASES` / `MAX_PLAN_NODES` bound the output and set `truncated`.

That property has a precondition: the previewer must know every `ctx` method the DSL
offers. `MODELLED_CTX_METHODS` holds the ones it draws and `NARRATION_CTX_METHODS` the
ones that draw nothing on purpose, and together they cover the `WorkflowContext`
Protocol exactly. `test_workflows_conformance.py` freezes that Protocol, but freezing
the CONTRACT says nothing about whether the previewer classified a method added to it,
so a deliberate re-freeze could introduce a work-spawning verb the previewer silently
ignores. Two things close that: a parity test derived from the Protocol (never a
hand-written copy of it, which is the enumeration that would go stale), and
`_visit_call` degrading an unclassified method to an `unknown` node rather than drawing
nothing -- honest at run time even if the pin is ever relaxed. `open_session` and
`send_to_session` are modelled (`SESSION_CTX_METHODS`): each call draws one `unknown`
`session` node, because the work it starts runs in another session and never reports
in this run's stream; `set_session_mode` starts nothing and is narration.

`website/src/components/workflows/planModel.ts` merges the plan with the stream. Both inputs
are coerced to text at that seam, because nothing between a script and the graph
guarantees a string: `ctx.phase(123)` records a numeric `title`, `ctx.agent(...,
label=123)` a numeric `label`, and `runModel` reads event fields with a cast and no
runtime narrowing -- deliberately, since narrowing there would change what the tree view
renders for a malformed event. The graph does string work on those values (cutting a
title to the plan's limit, sanitizing a label), so an uncoerced number would reach
`.slice` and blank the whole view rather than make one node read oddly. The coercion is total
and lives only at the two entry maps; the title cut is not a second coercion point,
because no input can reach it uncoerced. Ordinal
pairing is what makes planned node *i* the same work as actual node *i* — the
script's calls run in source order — and an `unknown` node is a FENCE that stops it,
because past an unpredictable region no position means anything. Past the fence the
view shows the markers, then reality once reality exists, so a prediction never sits
beside the thing that superseded it. A marker whose region HAS materialized carries
`resolvedCount`, and the view then says how much ran there instead of still saying the
shape is undecided — a marker that keeps asking beside real boxes cannot be told from
one still being waited on. Run status and plan provenance are separate
fields: an unpredicted agent that failed is both, and the failure matters more.

`WorkflowRunGraph` is a MODE of the run panel, not a second tab, so the graph reads
the one snapshot the panel already fetches. It is deliberately **not a control
surface** — nothing in the drawing is clickable. Wiring a node to
`workflow_rerun_subtree` would let a misclick spend tokens and restart real agents;
rerun stays on the run controls, where the control names what it does.

Per-node token cost is absent by necessity, not by choice: the stream carries a
run-level budget only (`run_started.budget_total`, `budget_update.spent`) and no
per-agent cost attribution, so drawing one would mean inventing a number. Per-node
TIMING needs no new data: `agent_started` and `agent_finished` each carry a `ts`.

### MCP tools

`mcp_tools/workflows.py` exposes eight tools that forward through the shared MCP
HTTP helpers to the routes above:
`workflow_author`, `workflow_run` (takes `source`, `intent`, or an exact saved
`workflow` reference, plus `input`, `name`, `args`, `budget_total`),
`workflow_library_list`, `workflow_status`, `workflow_result`, `workflow_list`,
`workflow_cancel`, and `workflow_rerun_subtree`. All share one exit path that
redacts LLM-derived strings. Every workflow write resolves the caller with
`_resolve_session_key_strict()` and passes that verified identity to the HTTP
write, so a subagent cannot inherit an ancestor session and inject completion
into the parent's chat. Saved-definition, ad-hoc `source` and `intent` runs all
refuse before HTTP when strict identity is unavailable, even if the lenient
resolver finds an ancestor session. Authoring, cancellation and subtree reruns
use the same strict identity rule. When a start route answers
`workflow_start_pending` (the start asks a person first, HTTP surface), the three
`workflow_run` spellings and `workflow_rerun_subtree` return a `DeferredTool`
(`_StartStep`, phase `waiting_for_approval`) that collects it one slice per step
with the same body plus `approval`, so no MCP worker waits on the person; each
step sends its collect first and its keepalive after, so a cancel that lands during
the keepalive is seen before another collect. A cancelled call withdraws the
prompt, and six failed round-trips in a row end the call and withdraw it; a call
sends at most one withdraw, and a cancel sends it from a short-lived thread, so the
dispatch loop's thread waits on it only when no thread can start. A call that loses a round-trip's reply
and then, with no pending answer since, ends without a start (refused, giving up,
or abandoned by the tool server) says the outcome is unknown and points at
`workflow_list`, since the lost reply may have started the run, and so does a call
whose first post's reply is lost; a pending answer proves nothing started, so a
refusal after one stands. `workflow_status` reports the same
`agent_error_count` and `partial_result_count` the `[Workflow completion event]`
reports, each appended only when it is a positive integer and naming the
`workflow_result` field that holds the detail, so a `finished` run whose agent
calls failed does not read as clean and a clean run's line is unchanged.
`workflow_status`'s description names all five run statuses and marks `running` and
`paused` as not ended. The cancel route answers `cancelled: false` both for a run
that ended and for an id the registry does not hold, so on that answer
`workflow_cancel` reads the run once and says `no such run` only when the read
route answers its own 404 body; any other read answer keeps "not cancellable
(already done?)", and a cancel that takes effect makes one request.
Durable create and update operations
are deliberately absent from the model-facing MCP surface: only the dashboard's
explicit human management, the completed-session confirmation flow and the
owner's press on a `workflow.save` / `workflow.update` change card (see
"Reusable definition library") may call the mutation routes.

The dashboard handles `/workflow <slug> [input]` locally before harness session
acquisition; `/workflow` alone lists saved definitions. This keeps the command
identical across Kiro and adapted harnesses, and prevents an explicit reference
from being reinterpreted by a harness. The definition format selects its owning
driver; there is no user-facing engine choice. The Customize →
Workflows tab is the human management surface. Its Workflow library view owns
listing, authoring unsaved drafts, lineage, source edits as new revisions,
removal behind a confirmation that names the workflow, and exact saved runs; its Runs view owns common history and explicit promotion.
The library editor holds unsaved source, so picking another workflow, starting a
new one, switching the Customize rail to another tab or unloading the page asks
first through the shared confirm dialog, and Discard loads the saved text as it
stands when the person answers. After a revision conflict, picking the same
workflow again asks too, since that reload drops source Save can no longer write.

The `workflows` builtin app (`apps/builtins/workflows/`) is `defaultEnabled:
false` and `hidden: true`; it exposes `/validate`, `/run` and `/examples` over its
own stdlib HTTP server. Its `/run` endpoint uses the deterministic `_stub_agent`;
real agent orchestration runs through the gateway service and the MCP/HTTP surfaces
above.

The run views are core, not part of that app: `website/src/components/workflows/`
holds the event-stream and plan models, the run snapshot hook, the run tree and
graph, the source panel and the Runs list. They read only the core run registry
(`/api/workflows/*`), and the chat, the session sidebar and Customize → Workflows
render them whether or not the app is installed. The app's own UI is the
`/workflows` page in `website/src/apps/workflows/` (the Author view over its
backend, plus the core Runs list), reached from core only through its
`builtinRegistry.ts` row; `workflowsBoundary.test.ts` pins that. The client of
Kiro Agent's own workflow engine (`agent.kas_workflows`) is core for the same
reason: `website/src/components/workflows/kas/` holds its run model, query
hooks, launch helper and rewind guard, which call `/api/workflows/kas/*` and the
chat routes and never the app's backend, and the views drawn on them, which the
chat, the session sidebar, Customize and the Projects page render.

`/examples` serves the scripts in [`examples/workflows/`](examples/workflows/),
which `server.py::_examples_dir()` locates by walking up from the module toward the
repo root. It resolves only in a source checkout: top-level `docs/` is not packaged,
so an installed gateway serves an empty list and the dashboard hides the example
picker.

## Audit (SEL)

`runner._default_audit` writes each workflow audit record to the SEL security
event log via `sel().log_tool_invocation` with `source="workflow"`,
`tool_kind="workflow"`, `tool_name=f"workflow.{event_type}"` and
`request_id=run_id`. Three record types:

| `event_type` | When | Fields |
|--------------|------|--------|
| `run_started` | before any `exec`, on every run | `author`, `runner`, `arg_keys` (key names only, never values), `script_hash`, `outcome="started"` |
| `agent_call` | after each `ctx.agent()` settles | `author`, `runner`, `agent_id`, `call_index`, `outcome` (`ok`/`failed`), `has_schema`, `error` |
| `run_finished` | on success only | `author`, `runner`, `outcome="ok"`, `result_hash`, `agent_calls` |

`result_hash` is a 16-hex-char sha256 prefix of the JSON-serialized result, never
the raw data.

The start check above writes one more row per decision, before any run exists:
`source="workflow"`, `tool_name` `workflow_run` or `workflow_rerun_subtree`, the
caller's session as identity, and `outcome` `auto_approved_workflow_start`
(`metadata.reason` is the rung: `yolo`, `parent_trusted`, `tool_calls_gated`),
`approved_workflow_start`, or `rejected_workflow_start` (`reason` `denied`,
`withdrawn`, `approval_undeliverable`, `approval_failed`,
`no_approval_mechanism`, `too_many_pending`). A decision the host made with nobody asked reads
`host:<cause>` (`HostSpawnDecision.cause`) instead of `approved` or `denied`.

The sink is injectable (`audit=`), and every sink is wrapped by
`_guarded_audit` so a **raising** sink can never break a run: `_default_audit`
guards itself, but an injected sink may not, and wrapping at assignment makes every
call site safe without a try/except at each one.

## Configuration

| Key | Default | Meaning |
|-----|---------|---------|
| `agent.workflow_default_width` | 16 | agents a run with no `concurrency` runs at once (its budget reservation and its warm pool), under the agent budget; clamped to 1..256. One `parallel` or `pipeline` takes at most `MAX_FANOUT_ENTRIES` (4096) entries (it reads one past that, never the whole input) and a run at most 1000 agents (`DEFAULT_MAX_AGENTS_PER_RUN`); past either the call raises `BudgetExceeded` |
| `agent.workflow_run_timeout_secs` | 3600 | default wall-clock ceiling per run; clamped to 60..21600 by `clamp_run_timeout`, so it can be raised for long multi-phase investigations but never disabled |

Workflow agent concurrency is **not** configurable: the gateway's runs stop at 4
with the `runtime_fabric` preview off, and with it on they are bounded by the
agent budget (see the pool sizing above).

## Changing this contract

`workflows/__init__.py` says it plainly: **changing a signature or an event shape
is a re-freeze.** Every module in the package, the Workflows frontend page, and
the whole `test_workflows_*` suite fan out from that contract, so a silent change
breaks consumers with no warning.

A re-freeze must update, in the same change:

1. `src/kiro_crew/workflows/__init__.py` (the contract itself),
2. this spec, and
3. **`test/test_workflows_conformance.py`** (the conformance test).

That test is the canary. It asserts `__all__` exactly, the `WorkflowContext` data
attributes exactly, the ctx **method set** exactly, each ctx method's async-ness
and full parameter list (names, kinds, defaults, including `self` so a dropped
leading positional is caught), each Port protocol's `@runtime_checkable` flag and
method signatures, and the `EVENT_TYPES` tuple with the JSON envelope round-trip.

If a case in it turns red and you did **not** intend a re-freeze, revert the
contract edit. Do not "fix" the expectation.

The neighbouring suites carry the same rule for their own invariants: never relax a
`validate.py` check without updating `test_workflows_invariants.py` and the
`test/workflows/malicious/` corpus, and never relax the layering without
`test_workflows_architecture.py`.

The gate labels cited by the engine's docstrings and by the `test_workflows_*`
docstrings (A4, B5, C1, D1, F1, F2, G1, …) are catalogued under
[Conformance gates](#conformance-gates) below, which names the test pinning each.
The sections above state those invariants directly rather than by label, so the
catalog is a lookup table for the ids, not a second contract.

> Open question: `M<n>` milestone markers (`M5`, `M6`, `M6.7`, …) still appear on
> comments and docstrings across every workflow surface — the engine's tests, the
> MCP tools, the validators, the gateway wiring, and the Workflows UI. They are
> delivery markers, not gates, so nothing defines them, and
> `grep -rnE '\bM(5|6)(\.[0-9]+)?\b'` is the live list rather than an inventory
> kept here, which would go stale on the next edit. Clearing them belongs to each
> file's own pass.

## Conformance gates

A *gate* is one named invariant of this engine that a test enforces as a failing
build rather than as prose. The engine's docstrings cite gates by bare id
(`GATE F2`, `GATES A3, A5`, `C3 schema-violating object rejected`), so the ids need
a definition a reader can look up; the tables below are that lookup, and every row
is derived from the test that pins it. A gate is closed by its test, not by this
table: where a row and its test disagree, the test is right.

### How to read a row

- **Guarantees** is the property that goes RED when broken, not the
  implementation.
- **Pinned by** names the test module and the test function(s). Test modules live
  at `test/` in the repo root; engine sources live at
  `src/kiro_crew/workflows/`.
- A gate is *closed* by its test, not by this document. If a row disagrees with
  the named test, the test is right.

The letter series are **not contiguous**: only the ids listed here appear in the
code. Do not infer an `A1`, `A2`, `A6`, or `B8` from the gaps. Ids of the form
`M<n>` (for example `M4`, `M6.2`) also appear in workflow docstrings; those are
delivery milestone markers, not gates, and have no entry here.

### Group A: execution semantics

| Gate | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| A3 | `pipeline()` has NO barrier between stages (an item may reach a later stage while another item is still in an earlier one), while `parallel()` IS a barrier (it awaits every thunk before returning). | `test_workflows_dsl.py::test_pipeline_no_inter_stage_barrier_deadlock_proof`, `::test_parallel_is_a_barrier` | `dsl.py` |
| A4 | `Budget` is a HARD ceiling: `charge()` that reaches or passes `total` raises `BudgetExceeded`; `total=None` means unbounded and `remaining()` is `inf`. | `test_workflows_context.py::test_budget_hard_ceiling_raises_at_total`, `::test_budget_hard_ceiling_raises_over_total`, `::test_budget_unbounded_when_total_none` | `context.py` (`Budget`) |
| A5 | A failing thunk or pipeline stage resolves to `None`; the combinator itself never raises, so callers filter `None` instead of handling exceptions. The one exception is `BudgetExceeded`, raised once every task has settled. | `test_workflows_dsl.py::test_parallel_failed_thunk_becomes_none_and_does_not_raise`, `::test_pipeline_failed_stage_drops_item_to_none`, `::test_budget_exceeded_is_raised_after_every_task_settles` | `dsl.py` |
| A7 | A run emits exactly the documented event vocabulary, in order, with contiguous `seq` from zero: `run_started` first, one of `run_finished` / `run_failed` / `run_cancelled` last. `REQUIRED_DATA_KEYS` covers exactly `EVENT_TYPES`, and the validator rejects an unknown type or a missing required key. | `test_workflows_events.py::test_required_keys_cover_exactly_event_types`, `::test_every_event_type_has_a_builder_and_validates`, `::test_seq_is_monotonic_from_zero`, `::test_validate_rejects_unknown_type`, `::test_validate_rejects_missing_required_keys`; `test_workflows_runner.py::test_happy_path_emits_full_stream_in_order`, `::test_run_started_first_and_finished_last` | `events.py`, `runner.py`, `__init__.py` (`EVENT_TYPES`) |

### Group B: sandbox, ceilings, and audit

Group B splits into a **static half** (`validate.py` refuses the construct before
the script is ever compiled) and a **runtime half** (`context.build_safe_globals`
makes the capability absent from the exec namespace, so a construct that somehow
slipped past static validation still cannot reach anything). B3 has both halves
by name; the two together are why a single missed AST pattern is not an escape.

| Gate | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| B1 | A workflow script may not `import` anything, and may not reference `eval` / `exec` / `compile` / `open` / `__import__` / `globals` / `locals` / `getattr` / `setattr` / `vars` / `input` / `__builtins__`, or any other `FORBIDDEN_NAMES` entry (`delattr`, `breakpoint`, `memoryview`, `classmethod`, `staticmethod`, `super`, `type`). The rejection message names the offending symbol. | `test_workflows_invariants.py::test_b1_imports_rejected`, `::test_b1_forbidden_builtins_rejected` | `validate.py` |
| B2 | No dunder attribute or name access (`().__class__`, `__builtins__`, and the rest), no private (`_`-prefixed) attribute access, and no `.format` / `.format_map` call — their template is interpreted at run time, so a traversal can be assembled from parts no static fold can resolve (f-strings are the replacement: their fields are real AST and are already checked). An inline adversarial-escape corpus is rejected wholesale. | `test_workflows_invariants.py::test_b2_dunder_attribute_rejected`, `::test_b2_adversarial_escapes_rejected` | `validate.py` |
| B3 | The nondeterminism modules (`time`, `random`, `uuid`, `datetime`, `secrets`) are unreachable, statically (they cannot be imported) and at run time (no `__import__` in the sandbox namespace, and `SAFE_BUILTINS` excludes nondeterministic and I/O builtins). Determinism is what makes a run stream resume-stable. | static: `test_workflows_invariants.py::test_b3_determinism_modules_rejected`, `::test_b3_safe_builtins_exclude_nondeterminism_and_io`; runtime: `test_workflows_context.py::test_import_statement_fails_in_safe_globals`, `::test_hostile_snippet_fails_at_runtime_in_safe_globals` | `validate.py`, `context.py` (`build_safe_globals`) |
| B4 | Event persistence is JSON only: `serialize_events` / `deserialize_events` round-trip through `json`, reject non-JSON and non-array input, and the module imports no `pickle` / `marshal` / `shelve`. | `test_workflows_events.py::test_round_trip_through_json`, `::test_serialize_output_is_pure_json`, `::test_deserialize_rejects_non_json`, `::test_events_module_has_no_pickle_import` | `events.py` |
| B5 | A wall-clock timeout terminates a runaway run and reports it as a clean `run_failed` with `where == "ceiling"` and a `RunResult` whose `error == "timeout"`. The event error starts with `run exceeded <N>s` and names the agent call(s) still in flight and how long the run had been silent (e.g. `run exceeded <N>s; agent aN "<label>" still running, no event for <M>s`, or `... no agent call in flight, no event for <M>s`), snapshotted at the ceiling before the run's cancellation and cleanup run. That enriched text is also carried on `RunResult.terminal_error` and forwarded to the registry terminal snapshot, so the Runs detail / completion summary show it instead of a bare `timeout`. The ceiling is one deadline for the whole run, taken when `run()` starts: an in-run authoring phase spends it too, and the script gets only what authoring left. The guard must never let an `asyncio.CancelledError` escape `run()` to the caller, during authoring or during the script; a caller cancel returns `error == "cancelled"` with a final `run_cancelled` event. | `test_workflows_runner.py::test_wall_clock_timeout_kills_runaway`, `::test_ceiling_names_the_silent_agent_in_flight`, `::test_ceiling_in_flight_empty_when_no_agent_in_flight`, `::test_ceiling_silence_snapshot_predates_cleanup_logs`, `::test_timeout_never_leaks_cancellederror`, `::test_wall_clock_timeout_covers_in_run_authoring`, `::test_in_run_authoring_and_its_script_share_one_deadline`, `::test_cancel_during_in_run_authoring_returns_a_result`, `::test_wall_clock_timeout_still_ends_an_authored_script` | `runner.py` |
| B6 | `AgentCounter` caps lifetime `ctx.agent()` calls per run (default `DEFAULT_MAX_AGENTS_PER_RUN = 1000`) and the cap is enforced through the runner: an unbounded agent loop stops at the limit and ends as `run_failed` at the ceiling. | `test_workflows_context.py::test_agent_counter_raises_past_limit`, `::test_agent_counter_default_limit`; `test_workflows_runner.py::test_agent_count_cap_enforced` | `context.py` (`AgentCounter`), `runner.py` |
| B7 | The exec namespace exposes only `SAFE_BUILTINS` plus `ctx`, so a script has no filesystem or egress reach: `open`, `eval`, `exec`, `compile`, `__import__`, `input` and `getattr` are absent, and benign safe builtins still work. | `test_workflows_context.py::test_safe_globals_only_exposes_ctx_and_safe_builtins`, `::test_hostile_snippet_fails_at_runtime_in_safe_globals`, `::test_safe_builtins_actually_usable` | `context.py` (`build_safe_globals`) |
| B9 | Every hostile script in the on-disk escape corpus (`test/workflows/malicious/*.py`) is statically rejected, with a non-empty error. The corpus directory must exist and be non-empty, and a new escape idea is added by dropping a file in it: the test parametrizes over the directory. | `test_workflows_malicious.py::test_every_malicious_script_is_rejected`, `::test_corpus_dir_exists_and_is_populated` | `validate.py`, `test/workflows/malicious/` |
| B10 | Every run writes an audit trail (author, runner, arg KEYS only, one record per agent call with its outcome, and a result *hash*, never the raw result). The sink is injectable and a sink that raises can never fail the run. | `test_workflows_audit.py::test_run_emits_started_and_finished_audit_with_author`, `::test_each_agent_call_is_audited`, `::test_result_hash_never_leaks_raw_result`, `::test_failed_agent_audited_as_failed`, `::test_audit_failure_never_breaks_run` | `runner.py` (`_default_audit`, `_result_hash`), [sel.md](sel.md) |

### Group C: structured output for `ctx.agent(schema=)`

The runtime ships no `jsonschema`, so `schema.py` is a dependency-free validator
for the JSON-Schema subset the DSL uses. C1 to C3 are the three outcomes that
subset has to get right.

| Gate | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| C1 | A conforming object validates clean (empty error list) and is returned to the script. | `test_workflows_schema.py::test_c1_valid_object_passes` | `schema.py` (`validate_against_schema`) |
| C2 | Malformed or invalid model output triggers a *bounded* retry (`DEFAULT_SCHEMA_RETRIES = 2`, so at most initial plus 2 attempts), then returns `None` rather than raising or looping. | `test_workflows_schema.py::test_c2_retry_then_success`, `::test_c2_all_malformed_returns_none`, `::test_c2_schema_violation_retried_then_none` | `schema.py` (`run_with_schema`) |
| C3 | An object that parses as JSON but violates the schema is rejected, not returned: missing `required` key, wrong type, `enum` violation, and `bool` not counting as `integer`. | `test_workflows_schema.py::test_c3_missing_required_rejected`, `::test_c3_wrong_type_rejected`, `::test_c3_enum_violation_rejected`, `::test_c3_bool_is_not_integer` | `schema.py` |

### Group D: Kiro Crew's own `ctx` primitives

Each native primitive delegates to a port injected per run. The gate is the
*calling convention* (the ctx surface reaches the port with the right arguments),
not the real service wiring, which is the gateway's job. A primitive whose port
is not wired fails the run with a message naming the primitive instead of
crashing.

| Gate | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| D1 | `ctx.cron` reaches the cron port with the job name, cron expression and workflow name. | `test_workflows_native.py::test_d1_cron_port_invoked` | `runner.py`, `__init__.py` (`CronPort`) |
| D2 | `ctx.nudge` reaches the nudge port with the run's originating `session_key` threaded through, plus a notify emitter so nudge outcomes surface in the run event stream. | `test_workflows_native.py::test_d2_nudge_port_invoked` | `runner.py` |
| D3 | `ctx.memory.get/set` persist across a run through the memory port, and `ctx.learn.add` reaches the learn port with its default `scope="workspace"`. | `test_workflows_native.py::test_d3_memory_get_set_and_learn` | `runner.py`, `__init__.py` (`MemoryPort`, `LearnPort`) |
| D4 | `ctx.approve` awaits the approval port and returns its boolean decision to the script. | `test_workflows_native.py::test_d4_approve_resolves_decision` | `runner.py` |
| D5 | `ctx.send_slack` and `ctx.send_message` reach their ports in call order with the resolved target (`ctx.owner_dm` resolves to the run's owner) and text. | `test_workflows_native.py::test_d5_send_slack_and_message` | `runner.py` |
| (all D) | An unwired port produces `run_failed` with the primitive's name in the error, not a `NotImplementedError` traceback. | `test_workflows_native.py::test_unwired_primitive_fails_cleanly` | `runner.py` |

### Group E: dashboard tab (unpinned)

| Gate | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| E1 | Undocumented. The only statement of intent is an inline comment in `website/src/apps/workflows/WorkflowsPage.tsx` ("invalid script blocks the run") on the run handler, which validates before it runs. No test asserts it by id. | Nearest coverage: `website/src/test/workflowRunModel.test.ts` (pure event-stream folding), `website/playwright/builtin-apps.spec.ts` (`/workflows` renders). | `website/src/apps/workflows/WorkflowsPage.tsx` |
| E2, E3, E4 | Undocumented. These ids appear only inside the range `E1-E4`, described as Playwright gates against a dev instance; no individual id is defined or asserted anywhere in the tree. | See `website/src/test/workflowRunModel.test.ts` (which names the range) and `website/playwright/builtin-apps.spec.ts`. | `website/src/apps/workflows/` |

The backend half of the tab is covered without gate ids, in
`test_workflows_app.py` (manifest shape, `handle_validate` / `handle_run` /
`handle_examples`, and redaction of credentials, inside URLs too, before a
run payload leaves the handler) and `test_workflow_handler_json_contract.py`
(every legacy mutation handler rejects a non-object JSON body with a coded 400
before service dispatch, while object bodies still reach that service).

### Group F: fitness gates on the engine itself

Group F gates are enforced as pure-stdlib AST scans with no `import-linter` or
`git` dependency, so they hold in any checkout: git state is environment-fragile
and a git-dependent gate can redden a clean trunk.

| Gate | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| F1 | The layering in [Module layering](#module-layering) holds. No module may import backwards, no module escapes the declared contract, and the engine must not reach into `kiro_crew.dashboard.state` or `kiro_crew.dashboard.ws` (progress goes through the event bus or a port). | `test_workflows_architecture.py::test_layering_no_backward_or_unexpected_sibling_imports`, `::test_engine_does_not_import_dashboard_internals`, `::test_every_module_is_covered_by_the_contract` | all of `src/kiro_crew/workflows/` |
| F2 | The frozen contract in `workflows/__init__.py` cannot drift silently: `__all__`, the `WorkflowContext` data attributes, its exact method set, each method's signature and async-ness, each port's methods and `runtime_checkable`-ness, `EVENT_TYPES` (exact and ordered), and the event envelope keys plus JSON round-trip. Changing any of them is an explicit re-freeze that must update `__init__.py`, the spec above, and this test together. | `test_workflows_conformance.py::test_all_exports_exact`, `::test_ctx_method_set_exact`, `::test_ctx_method_signature`, `::test_port_method_signature`, `::test_event_types_exact_and_ordered`, `::test_event_envelope_keys_exact` | `__init__.py` |
| F3 | Every implementation module under `workflows/` is imported by at least one `test/test_workflows_*.py`, so a module cannot be added without a test that reaches it. The gate carries its own negative control, so it cannot silently stop catching orphans. | `test_workflows_presence.py::test_every_workflows_module_has_a_referencing_test`, `::test_presence_gate_flags_an_orphan_module` | all of `src/kiro_crew/workflows/` |

### Group G: authoring reliability

The DSL is only useful if an agent can author it on the first try, so authoring
reliability is a measured gate rather than an assumption. The candidate set mixes
the shipped examples (known-good output) with intentionally plausible-but-flawed
scripts, so the rate is a measurement and not a tautology.

| Gate | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| G1 | The first-try valid-script rate over the candidate set is at or above `G1_TARGET = 0.80`, every shipped example validates, and each deliberately flawed candidate is actually rejected. | `test_workflows_authoring_eval.py::test_g1_shipped_examples_all_validate`, `::test_g1_first_try_valid_rate_meets_target`, `::test_g1_flawed_candidates_are_caught` | `validate.py`, the shipped example scripts the test resolves |
| G2 | Every script that validates terminates cleanly against a stub provider: `run_started` first, `run_finished` or `run_failed` last, `seq` contiguous. It never hangs, and no exception escapes the runner (a run that ends `run_failed` still satisfies G2, which is about termination and stream shape). | `test_workflows_authoring_eval.py::test_g2_valid_scripts_run_to_completion`, `::test_g2_simple_authored_script_fully_succeeds` | `runner.py`, `validate.py` |
| G3 | Author-session startup retries only transient ACP startup failures, uses a fresh isolated key for each attempt, destroys a partial session before retrying, and preserves the final startup error when the bounded attempt budget is exhausted. Successfully acquired author sessions are stateless and destroyed after authoring, so their provider, registry entry, and SessionMap entry do not survive. Arbitrary failures are not retried. | `test_workflows_service.py::test_author_retries_transient_startup_with_fresh_session`, `::test_author_destroys_partial_session_before_startup_retry`, `::test_author_does_not_retry_arbitrary_startup_failure`, `::test_author_startup_retry_exhaustion_preserves_last_error`, `::test_author_uses_isolated_destroyed_lite_session`, `test_workflow_author_overload_not_retried.py::test_an_overloaded_cold_start_is_not_retried` | `service.py`, `session.py` |

### Adding or changing a gate

1. Write the test first: a gate is the test, and this table is its index.
2. Cite the gate by id in the source docstring it constrains, and add the row
   here in the same change.
3. Never relax a check to make a red gate green. A group-B case that flips from
   RED to GREEN because a validator check was loosened is a sandbox regression,
   not a fix; a red F3 means the new module needs a test, not an exemption.

## Related

| Topic | Spec |
|-------|------|
| Subagent spawning, caps, reaper | [subagent](subagent.md) |
| ACP session pool the adapters use | [session](session.md) |
| SEL event schema and integrity chain | [sel](sel.md) |
| Credential redaction, sandbox, denied commands | [security](security.md) |
| Cron scheduling behind `CronPort` | [learn-cron-dashboard](learn-cron-dashboard.md) |
| App manifest model for the Workflows app | [app-kit-platform](app-kit-platform.md) |
| Example scripts | [examples/workflows](examples/workflows/README.md) |

### Provider receipts and unavailable-store cancellation

Member workflow prompt construction passes the acquired provider and actual
resume state to `ContextBuilder.build_message(context_provider=...)`, after
best-effort `prepare_store_vectors`. V2 preparation opens only an existing
database and attaches the lazy embedding callable; it does not warm a model,
enqueue embeddings or search fragments. Healthy cold starts therefore retain
query-free scoped lessons. Failed preparation leaves manual essentials usable
and emits an unavailable-memory diagnostic; prompt construction never creates
the learned-memory facade or substitutes Global. Temporary skips preparation
and learned lessons. The provider's `EssentialDelivery` owns acknowledgment
of a productive, successful raw terminal. Author and pool `is_new` flags describe
lifecycle only; they never acknowledge essential delivery. Failed or cancelled
attempts retain the full candidate, and a new conversation has its own receipt.

Completion delivery reads the canonical context even when callers omit display
fields. Owner cancellation can use an existing run record when learned memory
is unavailable. Missing or malformed member identity does not become Global.

### Atomic run identity allocation

Before returning a new `wf_NNNNNN` identity, the service burns its number in
`<workflows dir>/.run-id.json`. The version-1
record has exactly `version` and `high_water`: both are strict integers, and
`high_water` is a nonnegative uint64. Booleans, floats, unknown versions and
out-of-range values refuse allocation. Six digits are a minimum display width;
`wf_999999` is followed by `wf_1000000`. The uint64 ceiling refuses, never wraps.

One permanent `.run-id.lock` inode serializes the complete read/check/write/sync
transaction with the platform's required exclusive cross-process lock. The
counter is atomically replaced; the lock is never replaced, truncated or deleted.
The service offloads the entire transaction in one `asyncio.to_thread` call.
Cancellation cannot release a still-running worker's lock. After a durable burn,
failed or cancelled admission, registry eviction and author-only calls never
make the ID available again. The recovered registry sequence is only a lower
bound, not a way to recreate lost allocator state.

First-use protocol, entirely under that lock:

1. An empty lock means initialization has not published its witness. Merely
   creating the lock does not enable the allocator. A second process may take
   the lock before its creator and finish initialization normally.
2. With no witness and no counter, persist the recovered lower bound. With an
   existing valid counter, retain and re-sync it instead. Use same-directory
   atomic replacement, owner-only access, file fsync and parent-directory fsync.
3. Only after the initial counter is durable, write byte `1` to the permanent
   lock and fsync it and the directory chain. Only then may an ID be allocated.
4. Select `max(high_water, floor) + 1`,
   atomically persist the selected number and sync its parent before returning.

A crash before witness publication leaves either no counter or a valid initial
counter; the next lock holder can finish initialization because no ID was issued.
A published witness with a missing counter fails closed. Empty, malformed or
unknown-version counters always fail closed, even during initialization. Invalid
witness bytes also refuse. Every allocation syncs the witness again so a failed
prior witness sync cannot be mistaken for completed initialization. I/O or lock
failure returns no ID and never rolls back a visible high water. A failure before
counter publication has not issued that candidate; a failure after publication
may burn it without returning it. Directory fsync retains `atomic_write`'s
existing platform limits, including Windows and filesystems without directory
sync support. This protocol does not detect restoring a syntactically valid old
backup or destroying both allocator records.

The counter is ordinary workflow allocation state and creates no per-run grant
or reservation registry. Allocation grants no memory or caller permission.
No legacy V2 identity migration, rollback or retirement path is introduced.

On Windows, allocator objects must belong to the current user or to the local
Administrators group (`S-1-5-32-544`), the default owner for elevated creation.
The group exception requires a confirmed local volume: the same SID on a network
share denotes that server's administrators, not this machine's. An unknown user
SID, unreadable owner or any other owner still refuses. The existing fail-loud
owner-only DACL lockdown remains required for both directories and files; no
ownership is rewritten. POSIX retains its exact-current-UID check.

The allocator's link trust anchor is the parent of the workflows directory
(`config_dir()` by default). A link at or above it is the operator's own layout
-- a symlinked `$HOME` such as `/home/u -> /local/home/u`, or a data home
relocated onto another disk -- and allocation proceeds through it, the same two
layouts `atomic_write`'s parent-link guard trusts. Below the anchor every
directory is one the allocator creates itself, so the workflows directory, the
lock and the counter are each refused as `redirected` unless their resolved path
equals the resolved anchor joined with the lexical names below it; the lock and
counter additionally keep their `O_NOFOLLOW`, regular-file, single-link and
same-inode checks on the opened descriptor.

Every allocator refusal is a `WorkflowAllocatorError`, a `WorkflowMemoryError`
subclass. `admission_errors` logs the original refusal text (and its cause) at
warning level, then answers an allocator refusal with code
`workflow_allocator_unavailable` and "Workflow run identity could not be
allocated: <refusal>" -- no memory store
was consulted, so the memory wording would misname it. Every other
`WorkflowMemoryError` or `UnknownMemoryStore` keeps code
`workflow_memory_unavailable` and the guarantee "No Global fallback was used.",
and names its own reason first: "Workflow memory is unavailable: <reason>. No
Global fallback was used." `memory_refusal_message` builds that text with
`execution_context.unavailable_reason`, which answers the reason inside the shared
"Execution memory is unavailable: ...; Global was not used" framing so the wording
never doubles. A memory-store refusal the error wraps adds its reason in
parentheses ("malformed execution context (a member cannot use the Global
store)"). Only a reason fixed at its raise site is named: an execution-context
refusal or a `WorkflowMemoryError`, both raised with fixed text (a test parses
every raise site to keep it so). Any other cause, such as an `OSError` or a
memory-store refusal that formats one and its path into its own text, stays in
the log only. When either reason is one of
the two a Bot's own binding produces (`MEMBER_ON_GLOBAL_REASON`,
`MEMBER_WITHOUT_IDENTITY_REASON`), the text adds the two ways to run a workflow:
a chat with no Bot picked (the default template on Global), or a Bot
with its own memory. A Bot on Global V1 is still refused: member memory
never substitutes Global. A refusal that names no reason keeps the generic text
"Workflow memory is unavailable; no Global fallback was used."

Saved task-plan execution passes its captured execution context to TaskRunner,
including calls supplying only `author`. Runtime, worker and reviewer contexts
retain that record; closing the author cannot select Global for the saved work.

### What one in-process run costs, and the budget that awaits it

`finished()` in `test/test_workflows_private_execution.py` is the ONE wall budget
over a whole run in the in-process suite, shared by every module that imports it
(`test_workflows_run_identity.py`, `test_workflows_private_paths.py`), and its
size — `WORKFLOW_RUN_BUDGET_SECS` — comes from CI measurements, never from a
local run: a local run is not evidence about the runner that reds. One private
run of that module's `SCRIPT` (five `ctx.agent()` calls, the last two a named
`session=` chain) spends its wall in filesystem thread hops rather than in the
model — about 600 `asyncio.to_thread` round trips per run, because
`WorkflowScope.validate()` is four hops, `prepare()` is that plus two more, and
`prepare` runs TWICE per call by construction (the adapter's own, before
`get_or_create`, so the worker session inherits the store before its provider
exists, plus the one inside `WorkflowScope.prompt`), with `build_message` on the
embed pool on top. That class of work is what a 4-vCPU windows-latest runner
under `-n auto` is slowest at: measured ~6x its Linux cost, and 1.42x spread
across identical params inside a single job. A budget a HEALTHY run can exceed
there reports a cost as a hang, so the failure text names the pending call set
and the instant that set last changed. The CHANGE INSTANT is what separates the
two unconditionally: a capacity park shows a pending set that never moves, a slow
run one that moved inside the budget. Frame names cannot be relied on for it —
they differ for a lane park (`admit` → `acquire`) but CAN be identical for the
park that matters most here, a wedged store-writer hop, which shows the same
`to_thread` frame a merely slow run does.
