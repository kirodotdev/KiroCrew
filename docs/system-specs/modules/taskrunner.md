# TaskRunner Module

## Overview

Autonomous task executor that reads a spec file, decomposes it into
ordered steps via LLM, and executes each step through ACP sessions
with test verification, retries, and progress checkpointing.

TaskRunner is a product-layer superset of the workflow run substrate. It keeps
ownership of planning, approval gates, retries, replanning, test verification,
git/worktree coordination, persistence, pause/resume, and cleanup. The workflow
service supplies the common run identity, event history, source/provenance, and
saved-definition invocation used by all workflow-like execution. It does not
replace or reinterpret TaskRunner execution.

Supports multiple concurrent tasks, interactive tool approval, per-step session isolation with full memory injection, git-coordinated step commits and reverts, independent review via actual diffs, cycle detection, disk persistence across restarts, activity-aware stall detection, and semaphore-bounded parallel execution to prevent resource exhaustion.

## Module Architecture

Each task captures `execution_context` before asynchronous planning: stable
member/store identity, template, retention mode and application provenance.
Async entrypoints offload persistent session capture with `asyncio.to_thread`
before further planning or request-body awaits; a supplied carrier bypasses capture.
They first snapshot live retention restrictions through the shared workflow
admission helper, so parent closure during capture cannot loosen the child's mode.
The task's own record carries it through steps, review, retry and restart.
Changing or closing the parent chat cannot select another member. Each child
receives that same context before provider allocation. Explicit member selection
uses the existing member's store; a missing member never falls back to Global.
Ordinary tasks without a member retain their existing V1 memory behavior.

A run that names no `agent` runs its steps, review and decompose as the agent of
the chat that started it: `workflow_memory.inherited_step_agent` reads the
captured carrier, and a `template` record not bound to a member gives its
`template_id`. So a `task_run` or `/task run` from a custom agent's chat keeps
that agent's MCP servers, tools, hooks and prompt, and a resume, retry or restart
keeps it too, because the carrier is persisted. The `kirocrew` floor (a default
chat, or a dashboard start with no origin), a carrier bound to a member, an app's
own agent (`apps.manager_lookup.owning_app_for_agent`: its chat runs the app's
registered spec through a launch copy no step session carries), a template with
no user-level spec (neither `agent.session_agent_spec_path` nor the linked reader
`member_essential_context.linked_global_template_spec` finds one, as a session's own
spec read looks, or two differing specs claim it with no pin: a name only a
checkout's `.kiro/agents` declares may resolve to nothing in the run's own
working directory) and no carrier give `""`, the
configured default agent. An explicit `agent` still wins. A request that carries
an installed app's claim and names no agent is refused before that default
applies (see the app caller's rule below).

The inherited agent is resolved per run, each time one of those sessions opens:
a step or review reads `run.execution_context`, and decompose (a replan too)
reads the carrier bound to the run's runtime key, because `plan` decomposes
before it registers the run. It is never written to `Project.agent`, which
holds only the run's explicit agent, so `status()` and `runs.json` report the
explicit pick and runs going at once from different chats each keep their own
chat's agent. Lesson extraction runs the explicit agent or the default one.

Persistent tasks store one complete task record. Incognito and temporary tasks
keep their bodies, steps, outputs and execution state in memory only: checkpoints,
progress files, task history and failure-lesson extraction do not retain them.
Temporary tasks also skip memory preparation and automatic lessons. Restricted
mode cannot be weakened by a retry or child. If reading the task registry fails,
the runner reports incomplete recovery and refuses to overwrite unknown records.

Internal HTTP callers inherit their authenticated execution. A named `X-Session-Key`
the transport does not attest is refused 409 `member_identity_unavailable`
(`internal_memory_scope`), so no run is filed under another chat; a caller naming
none starts a run with no origin. A sandboxed internal caller reaches only the runs
whose origin is its own session ([dashboard-token-auth.md](dashboard-token-auth.md)). Request labels and
arbitrary database paths cannot override it. Normal source-file checks, tool
allow/deny rules, application permissions and owner-only aggregate controls remain
independent. Cancellation resolves a canonical task ID once and operates on that
same task. Member scope itself is not a confidentiality permission.

The task runner is split into an orchestrator, whose `TaskRunner` binds its members from the `taskrunner_parts/` owners (§ TaskRunner owner modules), plus 7 focused helper modules under `src/kiro_crew/`:

```
taskrunner.py        (orchestrator: the TaskRunner class)
├── taskrunner_parts/ (TaskRunner member bodies, bound back by name)
├── task_models.py   (data models + constants)
├── task_planner.py  (LLM decomposition + task parsing + parallel grouping)
├── task_prompt.py (the step prompt)
├── task_executor.py (task execution + retries + tests + self-review)
├── task_model_retry.py (asks the planner or reviewer again after a throttle)
├── task_review_verdict.py (how a self-review reply's verdict is read)
├── task_test_program.py (the test command's pre-spawn check)
└── task_reporter.py (status + notifications + progress checkpoints + resume context)
```

### Module Responsibilities

| Module | Class/Functions | Responsibility |
|--------|----------------|----------------|
| `task_models.py` | `TaskStatus`, `Task`, `WorkingMemory`, `Project`, constants | Shared data types and configuration constants |
| `task_planner.py` | `decompose()`, `parse_tasks()`, `normalize_cross_group_deps()`, `group_parallel_tasks()`, `plan_to_chat_context()`, `update_plan_tasks()`, `auto_name()` | LLM spec decomposition, task parsing, dependency normalization, parallel grouping, plan-to-chat formatting |
| `task_prompt.py` | `build_task_prompt()`, `checkout_note()`, `task_trigger_text()` | What a step is told; `task_executor` re-exports both |
| `task_executor.py` | `execute_task()`, `self_review()`, `run_tests()`, `check_context()` | Task execution with retry/recovery budgets, prompt building, context compaction, test running, self-review |
| `task_model_retry.py` | `retried_when_throttled()` | Asks the planner or the reviewer again, on a fresh session, after a throttle or another transient backend error |
| `task_review_verdict.py` | `read_review_verdict()`, `no_diff_review_prompt()`, `rejected_step_hint()` | Reads the verdict of a self-review reply, asks for one when there is no diff, and tells a rejected step's re-run what is already done (see Self-Review) |
| `task_test_program.py` | `_test_command_start_problem()` | The test command's pre-spawn check (the work directory; on POSIX also the program) |
| `windows_programs.py` | `windows_batch_argv()` | The test command's Windows batch-file lookup (see Test verification), shared with `kirocrew config edit`'s editor |
| `task_reporter.py` | `NotifyCallback`, `notify()`, `build_status()`, `save_progress()`, `load_checkpoint()`, `load_checkpoint_steps()`, `build_resume_context()`, `format_completion_summary()` | Notification contract, status reporting, TASK_PROGRESS.md checkpointing, resume context |
| `taskrunner.py` | `TaskRunner` | Orchestrator — the class, its constructor and properties; its run lifecycle, `_try_replan`, watchdog and run persistence (`_persist_runs`/`_load_runs`) are bound from the `taskrunner_parts/` owners below; delegates decomposition/execution/reporting to the helper modules |

### TaskRunner owner modules

`TaskRunner`'s own behaviour lives in the `taskrunner_parts/` package, one
responsibility per module. A member's body is a module-level function there whose
first parameter is `self` (annotated `TaskRunner` for type checkers only), and the
class binds it by name under one comment header per owner (`_execute_tasks =
_run_steps._execute_tasks`, `staticmethod(...)` for a static method). Every member
stays an attribute of the one class, so a patch of a method on the class or on an
instance reaches every caller, a `TaskRunner.__new__` build works, and the run state
stays on the instance; each owner's docstring names the instance fields its members
write and read. A bound member's `__qualname__` and `__module__` name its owner
(nothing reads them); a class an owner defines (`WorkflowInitializing`,
`WorkflowRunPublisher`, `_MonotonicAge`) keeps `kiro_crew.taskrunner` as its
`__module__`, so error chains and tracebacks name the path callers import it from.
Owners log under the `kiro_crew.taskrunner` logger, which they all import from
`taskrunner_log.py` beside the facade, never import `taskrunner.py` at run time, and
import only owners listed before them in `_OWNERS`. `taskrunner.py`
keeps every project import it had and every name the tests patch through it (stdlib
imports that only moved code uses live in its owners) and serves the module-level
names it defined from their owners; a write through it reaches every owner binding the
same object (`kiro_crew._facade_mirror`). `test/test_taskrunner_bindings.py` pins the
member inventory, the binding and the reach.

| TaskRunner owner | Owns |
|---|---|
| `taskrunner_parts/run_inputs.py` | what a run is started from: the `workspace_dir` gate, the spec read gate (`_read_spec_text`, `_read_spec_prefix`), audited YAML decomposition and the unattended sources that may not fall back from it, and the live `taskrunner.*` config each run entry adopts (`_refresh_from_config`, `_clamp_parallel_steps`, `_live_config_with_cap`) |
| `taskrunner_parts/run_scope.py` | what belongs to one run: its session namespace, execution identity and history key, the per-run auto-approve grant, and teardown of its sessions and runtime (an executed run's at its cleanup; the runtime a decomposition started, also when the plan fails, a planned run is cancelled, or a run is deleted, `release_unexecuted_run_runtime`; a deleted run's cancelled driver and its cleanup are waited for first, `release_run_runtime_after`) |
| `taskrunner_parts/workflow_port.py` | the shared workflow-history port: `WorkflowRunPublisher`, `WorkflowInitializing`, the attach/defer gate, and begin, plan, rebind, finalize and delete publication |
| `taskrunner_parts/taskq_bridge.py` | the durable task queue: attaching admission, adopting orphaned rows, the run's container row and each step's admission |
| `taskrunner_parts/run_registry.py` | the `runs.json` registry: ordered snapshots, restore and crash recovery, the `TASK_PROGRESS.md` checkpoints and the status view |
| `taskrunner_parts/run_reporting.py` | notifications routed to the originating conversation, each step's history line, and failure lessons |
| `taskrunner_parts/run_steps.py` | running the plan within the run's bounds: groups and the parallel cap, step admission and publication, replanning, the token budget, the run-age clock (`_MonotonicAge`) and the watchdog |
| `taskrunner_parts/plan_mode.py` | plan mode: decomposition, building and editing a planned project, saved-definition starts and the plan views |
| `taskrunner_parts/run_lifecycle.py` | every way a run starts or stops: start admission and the concurrent-run cap, `run`, `start_background`, the resumable-workspace guard, cancel, pause and delete; `execute_plan` and `retry_from_task` stay `TaskRunner` methods in `taskrunner.py` (mypy narrowing, below), and a new start or stop entry point still goes here |

`taskrunner.py` keeps the `TaskRunner` class with its constructor, properties and
`_RUNS_FILE`, the `Step` / `StepStatus` / `TaskRun` aliases and the re-exports, and two
run drivers as methods: `execute_plan` and `retry_from_task` read, in their background
closures, the run their guard narrowed, and mypy keeps that narrowing only in a method
checked after the class's bindings (an owner function is checked before them). New
`TaskRunner` behaviour goes to the owner whose row names its responsibility, bound in
the class under that owner's header; new module-level code goes to that owner, never
to `taskrunner.py`.

### Workflow substrate attachment

The gateway attaches its singleton `WorkflowService` and `TaskRunner` only after
complete workflow recovery. Both server entrypoints launch this recovery as a
tracked background task after the listener binds and its credentials are published,
never from `on_startup` or an awaited pre-bind step. The existing async factory
retains complete run restoration, off-loop disk reads and eviction, and
owning-loop handle hydration. Authenticated workflow routes and TaskRunner mutation
requests receive HTTP 503 until recovery and both attachments succeed; TaskRunner
status and cancel remain available. The canonical `defer_workflow_attachment()`
gate also rejects non-HTTP mutations. Initialization failure unpublishes both ports
and keeps this gate closed, with code `workflow_initialization_failed` and a message
to restart the gateway; only pending recovery asks callers to retry.
Shutdown closes admission, cancels and drains initialization, and forbids late
publication even if the factory returns after cancellation.

The dependency is optional so CLI, tests, and headless callers outside the gateway
retain the existing TaskRunner behavior when no workflow service is present.
An async dashboard host first calls `defer_workflow_attachment()` on the shared
runner before yielding during startup. While deferred, `plan`, `run`,
`start_background`, `execute_plan`, and `retry_from_task` reject new admission;
`delete_run`, `update_plan`, and `update_task` also reject while deferred so a
persisted task cannot be changed without propagating to its restored workflow.
The shared check raises `WorkflowInitializing` (a `RuntimeError` subtype).
Dashboard start, plan, retry, execute, delete and update handlers catch that type
around the actual operation and return an initializing 503 with the stable code
`workflow_initializing`, or, from `update_plan` when the reopened workflow record
could not be written, `workflow_checkpoint_failed`, so the same edit can be sent again;
unrelated runtime errors retain their existing handling. Chat-to-plan retains an early check before
allocating its own placeholder or directory and catches the same typed exception.
The projects API's delete alias applies the same typed 503/code mapping around
`delete_run`, while preserving its existing not-found and source behavior.
Status and cancel
remain available. These checks run before creating or mutating run state, including
calls from messaging channels
that retain the gateway's runner reference. Attachment releases that gate;
explicit attachment of `None` releases standalone fallback. Gateway failure cleanup
immediately defers again without yielding, so a failed gateway never opens
that fallback. Cancellation or slow I/O does not release the gate. Standalone and headless
callers that never defer attachment retain their existing admission behavior.
Workflow publication is best-effort once attachment has settled: an absent or
failed publication service cannot fail standalone planning or execution. Pending
initialization is not that fallback: admitting even a fresh run would permanently
omit its workflow identity because attachment does not backfill already-started
runs. A retryable refusal preserves that evidence without a new reconciliation
mechanism. Every host lifecycle checkpoint — registration, source,
rebind, phase/step events, pause, terminal state, and deletion — awaits the workflow
service's off-loop durable mirror, so a maximum-size YAML plan cannot block the
gateway event loop while its shared run record is written. Registration also awaits
old terminal-run eviction off-loop, using the same per-run write/delete fence as
checkpoints. Repeated cancellation drains this work before removing an unreturned
registration. This changes only the workflow mirror; TaskRunner still acknowledges
its ordinary task snapshot before finalizing the linked workflow.

The chat-to-plan dashboard route registers its placeholder project with this
port before applying steps, and the dashboard delete route delegates to
`TaskRunner.delete_run`, so those established entrypoints cannot leave an
unlinked or orphaned common run.

Each `Project` persists `workflow_run_id` plus optional saved-definition
provenance (`workflow_id`, `workflow_slug`, `workflow_revision`). Planning
registers one host-driven workflow run, publishes the exact canonical plan YAML,
and pauses that same run while the project awaits execution. `execute_plan`,
retry, and restart recovery rebind the existing run rather than allocating a
second identity. A terminal project marks the linked workflow run terminal;
deleting the project removes the linked workflow record. The common terminal
transition occurs only after TaskRunner has written its durable state and
completed git/worktree finalization, so the shared view cannot report completion
ahead of the product-layer owner.

Task execution emits common workflow lifecycle and agent-step events around the existing `_execute_tasks` path. Step result summaries use the workflow event contract's bounded summary field; complete TaskRunner results remain in TaskRunner storage. Cancellation binds the workflow handle to the actual TaskRunner asyncio task. The workflow handle disables chat completion injection because TaskRunner retains its existing reporting and notification path, preventing duplicate completion messages.

Direct `run()` setup performs workflow registration, task binding, and the initial
TaskRunner registry write inside the same lifecycle `try` block as execution. A
cancellation at any of those awaits therefore reaches the established cleanup and
terminal-projection path; neither the TaskRunner project nor its shared workflow run
can remain `running` after its driver task exits.

Planning treats workflow publication plus the first TaskRunner registry write as one
ownership handoff. If cancellation or persistence failure occurs before that handoff
commits, TaskRunner removes the in-memory placeholder, its owned plan directory, and
the linked workflow run. A workflow identity therefore cannot survive as active when
the corresponding project was never returned or durably registered.

Retry and recovery preserve the linked workflow identity when it remains available.
If eviction or an incompatible restored record requires a replacement, TaskRunner
durably writes the replacement `workflow_run_id` before rebinding or publishing more
progress. A gateway crash therefore cannot leave the project pointing at the rejected
identity while the replacement survives as an orphaned workflow run.

Background admission uses the same ownership rule: its placeholder is durably written
before the execution task is registered, and rollback deletes the linked workflow run
before removing the placeholder. Cancellation at that persistence await cannot leave
an active workflow with no TaskRunner task capable of driving it.

The placeholder's `spec_content` is a bounded prefix of the spec (`_read_spec_prefix`,
4000 characters, on a worker thread). The spec path passes `hooks.validate_file_path`
first, but that judges the NAME, so the prefix is read through
`hooks.safe_read_file_bytes_nolink` rather than by re-opening the validated name: the
gate opens first (refusing a link at the final component), `fstat`s that one descriptor
and refuses `st_nlink > 1`, a non-regular inode, and a sensitive or out-of-root real
path, then reads the same descriptor — so a hardlink alias of a protected file planted
under an innocent spec name yields no bytes. `within_root` is the spec's own directory,
which is what carries the guarantee onto Windows, where `O_NOFOLLOW` does not exist.
The byte cap is `4 * max_chars` with truncation allowed (a UTF-8 code point is at most
four bytes), the decode is strict — an incomplete sequence at EOF raises like any other malformed UTF-8 and the caller maps it to the empty prefix — except that a full-length result, the one case the byte cap itself may have cut mid code point, holds the dangling tail back (every complete character before such a cut already lies past `max_chars`), and newlines
are normalized as the text-mode read they replace did. Every refusal, like every read
error, becomes an empty prefix, so admission is no oracle for whether a path is
protected.

The prefix is not the only spec read the gate covers. Every read of a task spec goes
through the one gated reader, `_read_spec_text(path, max_chars)`: the bounded
4000-character placeholder prefix above, and the whole-spec reads in `TaskRunner.run()`
and `TaskRunner.plan(source="file")`. The whole-spec reads pass no byte cap of their
own and are bounded by the gate's own `hooks.MAX_FILE_BYTES`; a spec past that cap
raises `hooks.FileTooLargeError` rather than coming back as a silent prefix. Where the
placeholder prefix maps a refusal to an empty prefix, a refusal of a whole-spec read
raises `PermissionError`, so the run fails rather than proceeding on a spec the gate
withheld — the alternative is the aliased target's bytes in the LLM prompt, the
persisted run and the review context. The two reads share one function so the gate
cannot hold at one and lapse at the other, and in both `within_root` is derived from the
canonical path (`hooks.validate_file_path`), not from the spelling the caller hands over,
so a `~` or a relative path names the same directory the descriptor lands in.

Saved definitions whose immutable `format` is `task-plan` are invoked through
`TaskRunner.start_workflow_definition`. The saved YAML is parsed exactly; it is
not re-decomposed by an LLM. The resulting project then follows the normal
TaskRunner execution pipeline, including `requires_approval` and
`force_approval`. Free-form `/workflow` input is recorded as the project's
original input for run context and provenance; it does not mutate the saved plan.
If execution admission rejects the invocation, TaskRunner deletes the newly planned
project and its linked workflow run, then returns the admission error to the workflow
caller so chat can complete normally without exposing an orphaned run.

### Import Graph (no cycles)

```
task_models ← task_planner
task_models ← task_prompt (+ task_planner for parallel grouping)
task_models ← task_executor (+ task_prompt)
task_models ← task_reporter (+ task_planner for parallel grouping)
task_models ← taskrunner_parts (+ all above modules)
taskrunner_parts ← taskrunner (an owner never imports taskrunner at run time)
```

### Backward Compatibility

The domain model was renamed `Step` → `Task`, `StepStatus` → `TaskStatus`, and
`TaskRun` → `Project`. `taskrunner.py` re-exports the real symbols from
`task_models` and also defines back-compat aliases so existing imports keep working:
```python
from kiro_crew.task_models import Task, TaskStatus, WorkingMemory, Project  # noqa: F401
from kiro_crew.task_reporter import NotifyCallback  # noqa: F401

# ── Backward-compat re-exports ──
Step = Task
StepStatus = TaskStatus
TaskRun = Project
```

`taskrunner.py` therefore re-exports `Task`, `TaskStatus`, `WorkingMemory`,
`Project` and `NotifyCallback` (which `task_reporter` owns) and keeps the
`Step` / `StepStatus` / `TaskRun` aliases, so an import from `kiro_crew.taskrunner`
needs no change.

## Public API

### `TaskRunner`

```python
class TaskRunner:
    def __init__(
        self,
        sessions: SessionManager,
        context_builder: ContextBuilder | None = None,
        on_notify: NotifyCallback | None = None,
        auto_test: bool = True,
        auto_commit: bool = False,
        work_dir: Path | None = None,
        conversation_log: ConversationLog | None = None,
        consolidator: HistoryConsolidator | None = None,
        lesson_store: LessonStore | None = None,
        fresh: bool = False,
        global_timeout: float = 0.0,
        token_budget: int = DEFAULT_TOKEN_BUDGET,
        on_approval: Callable[[Task], Awaitable[bool]] | None = None,
        max_parallel_steps: int | None = None,  # None/0 -> memory-sized host ceiling
        workspace_dir: str = "",
        workflow_service: WorkflowRunPublisher | None = None,
        test_cmd: list[str] | None = None,  # taskrunner.test_command; see Test verification
        require_verification: bool = False,  # taskrunner.require_verification
    ) -> None: ...

    # Delegates to module-level functions: task_planner.decompose(),
    # task_executor.execute_task()/self_review(), task_reporter.build_status()

    def attach_workflow_service(self, service: WorkflowRunPublisher | None) -> None
    async def plan(self, input_text: str = "", source: str = "text", spec_path: str = "", agent: str = "", workspace_dir: str = "", workflow_name: str = "", workflow_id: str = "", workflow_slug: str = "", workflow_revision: int = 0, workflow_source: str = "", session_key: str = "", execution_context: ExecutionContext | None = None, start_priority: StartPriority = BACKGROUND) -> Project
    async def run(self, spec_path: str | Path, task_id: str = "", name: str = "", source: str = "", workspace_dir: str = "", auto_approve: bool = False, input_content: str | None = None) -> Project
    async def start_background(self, spec_path: str | Path, agent: str = "", name: str = "", source: str = "", workspace_dir: str = "", auto_approve: bool = False, *, session_key: str = "", execution_context: ExecutionContext | None = None, input_content: str | None = None, task_id: str = "") -> str
    def cancel(self, task_id: str | None = None, *, exact: bool = False) -> None  # None = cancel all
    def pause(self, task_id: str) -> None
    def status(self) -> dict

    @property
    def running(self) -> bool
    @property
    def current_run(self) -> TaskRun | None

    # Mutation APIs await fsync-backed persistence off the event loop.
    async def update_plan(task_id: str, tasks: list[dict]) -> TaskRun
    async def update_task(task_id: str, index: int, updates: dict) -> dict
    async def execute_plan(task_id: str, agent: str = "", fresh: bool = False, workspace_dir: str = "", auto_approve: bool = False, adopting: bool = False) -> str
    async def retry_from_task(task_id: str, from_task: int, agent: str = "") -> str
    async def delete_run(task_id: str) -> bool

    # Internal but accessed by handlers for read-only projection
    _runs: dict[str, TaskRun]
    async def _apersist_runs() -> None
    _persist_runs() -> None  # synchronous compatibility/testing helper only
```

### Task Source & Visibility

`TaskRun.source` tracks where a task was started from. The dashboard Tasks page
filters runs by source (`dashboard/handlers/taskrunner.py`, `visible_sources`) to avoid showing cron-triggered background tasks:

```python
visible_sources = {"text", "spec", "file", "chat", "dashboard", "mcp", "yaml"}
```

| Entry Point | Source Value | Visible on Tasks Page |
|-------------|-------------|----------------------|
| Dashboard UI | `"dashboard"` | ✅ |
| Chat `task run <spec>` / `/task run <spec>` | `"chat"` | ✅ |
| MCP `task_run` tool | `"mcp"` | ✅ |
| CLI `kirocrew run` | `""` (`runner.run` without `source`, in a process-local runner) | ❌ (not the gateway's runner) |
| `plan()` API | `"text"`, `"spec"`, `"file"` | ✅ |
| Cron job | must pass `source="cron"` | ❌ (filtered out, unless Smart notification is on and a stored note says the run was paused, or said so when the page last listed it: `task_run_notices.runs_the_bell_leads_to`) |

The status response derives its top-level `running` flag from the runs that remain
visible after the source filter. Hidden cron work cannot make an otherwise idle
result set report that one of its returned projects is running. Caller admission
and visibility filtering remain unchanged.

### Decomposer Selection

`run()` picks the decomposer from the spec's suffix, not from the caller. A spec whose
path ends in `.yaml`/`.yml` is decomposed deterministically by `decompose_yaml` for
every `source`, so a cron- or MCP-started workflow spec produces the same task DAG as
the same file started from the dashboard. Inline YAML submitted with `source="yaml"` is
likewise decomposed deterministically. Any other spec is decomposed by the LLM.

Deny-by-default governs the invalid case, and it is keyed on whether anyone is
watching. When an **unattended** run's `.yaml`/`.yml` spec is not workflow-shaped —
`source` in `_UNATTENDED_SOURCES` = `{"cron", "mcp"}` — the run fails and is never
retried through the LLM decomposer. Every other source — including `chat`,
`dashboard`, `file`/CLI, and an unsourced run — falls back to the LLM decomposer because
it is not in the unattended set. Testing the two explicit unattended values rather than
source truthiness preserves the existing attended paths. The SEL `decompose_yaml`
`error` event is recorded either way.

"Not workflow-shaped" includes a document YAML cannot parse at all. `decompose_yaml`
raises `ValueError` for every rejected spec, its own shape checks and a `yaml.YAMLError`
out of `safe_load` alike, and this gate catches `(ValueError, KeyError)` — so a syntax error,
the most ordinary way a hand-written spec is wrong, takes the same branch as a semantic
one instead of failing an attended run that would otherwise have been given the LLM
fallback.

Every `decompose_yaml` audit event carries the run's provenance — `source` and
`spec_name` in its metadata, and the source as its caller identity (`dashboard` for
unsourced runs), so a denial is attributed to the surface that started the run.

A planning turn, a replan's included, that ends on a throttle or another transient
backend error is asked again on a fresh session, up to `TRANSIENT_RETRIES` times
(`task_model_retry.retried_when_throttled`). `plan()`'s own 180 s limit covers the waits.
An LLM decomposition that fails for good returns an empty plan (`run()`: `Failed to decompose spec
into tasks`; `plan()`: `Could not generate a plan. Try rephrasing.`; a replan: `Re-plan
failed after task N`). A sandbox refusal (`SandboxUnavailableError` or
`SandboxCeilingUnsealable` from a run's decompose) gives the same failure, through
`run_reporting.decompose_recording_refusal`, so `run.error`, its notices, `runs.json`,
`TASK_PROGRESS.md`, the workflow run record and the task-queue record carry exactly that
text, and the stack trace is logged at DEBUG only. The refusal's own text names the host's
remedy and is stored nowhere. It reaches two live readers alone: `kirocrew run`'s stderr
line, through `run_reporting.live_error` (a `ContextVar` of the task that awaited the run,
read only while `run.error` is still the failure it stands behind), and `POST
/api/taskrunner/plan`'s answer to the machine owner (`plan()` raises
`PlanSandboxRefused`, a `ValueError` whose text is the ordinary one and whose `refusal`
is the host text). The run list and the task review sent to chat show `run.error` to every
reader.

A YAML plan with no workflow name, no `# ` line and no path is named after its first
step's title (`auto_name`'s `first_step`), not after its first line, a YAML key such as
`agents:`.
Credentials are taken out of the spec and the step title before a line is chosen
(`credential_cut.without_credentials`), and the name is cut by `credential_cut.cut_head`
at 60 characters. A long run with no space (a file name, a link), which that cut drops
whole, keeps its first 60 characters instead: it was already cleaned with the whole
text. A spec with no usable line gives an empty name, and a run is then shown by its task
id or spec file name.

### Data Types

Named `TaskStatus`/`Task`/`Project` live in `task_models.py`; `StepStatus`/`Step`/`TaskRun`
remain as back-compat aliases exported from `taskrunner.py`. The excerpt below shows the
execution-critical fields, not the complete dataclass constructors; the source also
carries execution identity, source/UI metadata, estimates, timestamps, and git state.

```python
class TaskStatus(Enum):
    PENDING, IN_PROGRESS, REVIEWING, PASSED, FAILED, SKIPPED, CANCELLED

@dataclass
class Task:
    index: int
    title: str
    description: str
    status: TaskStatus = PENDING
    attempts: int = 0
    error: str = ""
    result: str = ""  # updated during streaming (partial results visible)
    verification: str = ""  # VerificationStatus value; "" until a verdict exists (see Test verification)
    resume_hint: str = ""  # "resume, do not restart" after a death that may have run the prompt
    superseded: bool = False  # a revised plan replaced it; execute_plan and retry_from_task never reset it
    uncommitted_work: bool = False  # its commit failed while the worktree held changes; the next commit clears it; persisted when True
    requires_approval: bool = False
    force_approval: bool = False  # blocks even in YOLO mode
    status_file: str = ""  # where the step reports its own outcome (see Declared step status)
    depends_on: list[int] = field(default_factory=list)

@dataclass
class Project:
    spec_path: str
    spec_content: str
    tasks: list[Task]
    started_at: float
    finished_at: float
    status: str  # pending/planning/planned/running/pausing/cancelling/paused/completed/failed/cancelled
    current_task: int
    error: str
    tokens_used: int
    replan_count: int
    memory: WorkingMemory
    task_id: str
    agent: str             # the agent every session of the run opens with ("" = default); persisted
    work_dir: str
    last_task_time: float  # tracks activity for watchdog
    branch_name: str       # git branch for task (e.g. kirocrew/task/{task_id})
    base_branch: str       # original branch before task started
    commit_hashes: list[str]  # per-step commit SHAs
    worktree_path: str     # git worktree path (empty for a non-git folder)
    repo_root: str         # original repo root (for worktree cleanup)
    keep_worktree: bool = False  # found off the run's branch: finalize keeps the worktree; cleared by the next commit there and by a new worktree; persisted when True
    progress_kept: bool = False  # the Windows path-length check stopped the run: nothing that ends it writes TASK_PROGRESS.md; persisted when True
    auto_approve: bool = False  # per-run trust: auto-approve tool permission requests
                                # (deny-lists + force_approval gates still apply)
    workflow_run_id: str = ""   # shared workflow-run identity
    workflow_id: str = ""       # exact saved-definition provenance
    workflow_slug: str = ""
    workflow_revision: int = 0
    derived_from_workflow_id: str = ""  # saved ancestor after an edit or replan
    derived_from_revision: int = 0
```

When a step's stream runs to its end, `Task.result` holds its answer without kiro-cli's
complete `[STEERING steer-…]` acks (`messaging.driver.strip_steering_markers`): the line
acknowledges a steer the host sent, such as a deny's reason, and is protocol, not the
answer. Each line that only quotes a directive tool's marker is dropped the same way
(`session_directive.strip_quoted_markers`). The snapshot taken while the turn runs stays raw, so a step whose stream
raises (a dead process, a context overflow) keeps that snapshot as it is. Neither
carries the alternation placeholder the model repeats at the start of a turn after
one that ended on a tool result: each prompt of the step streams through
`alternation_echo.drop_echo` ([messaging](messaging.md)).

## Concurrent Tasks

- `_runs: dict[str, TaskRun]` — keyed by task_id
- `_tasks: dict[str, asyncio.Task]` — background asyncio tasks
- `start_background()` accepts optional `agent` param, returns a collision-resistant task ID (`{spec_stem}_{time_ns}`)
- The agent belongs to the run, not to the runner: `plan()` and `start_background()` store it on `Project.agent`, `runs.json` persists it, and every step, review, decompose (including a replan) and lesson session of the run reads `run.agent` when it opens. Starting another run, resuming, retrying or a gateway restart therefore never changes the agent of a run already planned or in flight. `status()` reports each run's `agent`; its top-level `agent` is the latest run's. `retry_from_task(..., agent=...)` re-targets the retried steps only when an agent is given; `POST /api/taskrunner/{task_id}/retry` passes none, so a retry keeps the run's agent
- `_start_lock` serializes concurrency admission, completed-run pruning, ID allocation, durable planning-placeholder persistence, `_tasks` registration, and a plan edit (`update_plan`) from its checks through its `runs.json` save, publication and the reopen of an ended run's record
- `_edit_locks` holds one lock per run for that run's plan and step edits: `update_plan` takes the run's edit lock, then `_start_lock`; `update_task` takes only the run's edit lock, so another run's step edit never waits for it. Nothing takes an edit lock while holding `_start_lock`. A plan edit refuses a run whose start is reserved, whose driver has not finished or whose Stop is still settling ("Cannot update plan while the run is starting, running or stopping"), and a step edit whose step a plan edit queued ahead of it replaced is refused ("Task {index} changed while the edit waited"). A Retry that waited for its start reservation is refused when a plan edit queued ahead of it replaced the run's steps ("Run ... changed while the retry waited")
- Step, review and decompose sessions are opened through `sessions.open_task_session(..., agent=...)` so the task runs with the run's explicit `run.agent`, or, when there is none, the template its own captured carrier names, resolved per run as each session opens (`inherited_step_agent`, § Module Architecture); `get_or_create()` is only the lesson-extraction fallback when there is no runtime key
- A fresh Codex session on the run's shared runtime applies Crew's model and reasoning settings before it is registered for a turn. When Crew's model resolution yields no pin, the adapter selects the model. Crew applies the configured effort if that model offers it and leaves the adapter's effort in place otherwise. If Codex refuses a model pin or an offered effort, startup closes the session and reports the setting that failed before sending a prompt.
- A fresh KAS session on the run's shared runtime (planner, step, review, lesson) starts on the model and effort a chat on the same agent gets, applied before the session is registered. A pin the account is not served, or an effort KAS refuses, is logged as a warning and the run goes on with the model the session has.
- Each step gets its own session: `taskrunner:{task_id}:task{N}` (fresh per step, reset after)
- Each spec path gets its own work dir: `{work_dir}/{spec_stem}-{hash}/`, the hash being 8 hex characters of the spec's full path, each part spelled as its folder lists it so two spellings of one file that differ in case or Unicode form, which a macOS volume opens as one file by default, give one folder; the old `<spec stem>` folder is named from the spec as given (`run_lifecycle._spec_work_dir`), so two projects' `TASK.md` never share one and a run of the same spec again finds the files its earlier runs left. A spec whose earlier runs worked in the old `{work_dir}/{spec_stem}/` (its checkpoint is beside it, whatever that run's status or text, since its `**Spec:**` line alone ties it unless a `**Folder:**` line shows that run worked in the runner's own folder, `task_reporter.checkpoint_names_spec`, or the registry lists a run of it that started there: its `work_dir`, or for a run `git_coord.init_workspace` moved into a worktree its `Project.start_dir`, saved with the run; a worktree run saved without it is found by its checkpoint only) keeps that folder while it has none of its own; no folder is moved. A run in that old folder treats it as the user's, since it may have been a workspace the user set (`Project.owns_task_dir` is False, `run_lifecycle._spec_work_dir_owned`), so a repository there gets a worktree as on main. A run in the runner's own folder writes that folder's name on its checkpoint's `**Folder:**` line and the spec's absolute path, as run and with no file system call, on a `**Ran for:**` line (`task_reporter.save_progress`), so a spec moved with its checkpoint, whose path now hashes to a folder that does not exist, resumes in the folder it ran in (`load_checkpoint_folder`; only a `{spec_stem}-{hash}` name is used, never another name or a link or junction, and only while the `**Ran for:**` path is gone or is the spec itself, so a moved spec keeps the folder on every later run while a copy, whose original is still there, gets a folder of its own; a spec path that is not UTF-8, or that holds a line break, is written escaped and marked, names no file, and so reads as gone, as main's one shared folder would have it). A checkpoint whose `**Ran for:**` path is another spec file still on disk came with a copied project, so a run of the copy does not take its passed steps and starts from step 1 (`load_checkpoint_steps`); the original's checkpoint and folder are left as they are. A `**Ran for:**` path that is the spec itself as run is trusted with no probe, wherever it is (a share or a WSL path included). Any other path that is not a local absolute one (a network share in any spelling `hooks.is_unc_shape` knows, `//` and `\??\UNC\` included, or a relative path) is never probed, since a stat of a share is a network logon on Windows, so it counts as another spec's: the run takes neither the folder nor the steps and starts fresh. On Windows a linked ancestor is read through the shared screen (`hooks.screen_windows_linked_ancestors`) and the path probed at its vetted local target; a link the screen refuses, or a linked leaf, counts as another spec's too. Elsewhere a stat through a link is harmless and the path is probed as written, so a project moved with a link left at its old path resumes in its folder. A header with a `**Folder:**` line but no readable `**Ran for:**` line keeps neither the folder nor the steps. The checkpoint is read off the event loop. A spec path the file gate refuses (`hooks.validate_file_path`: a share on Windows, a sensitive location) gets `{work_dir}/{spec_stem}/`, named from the file name with no file touched, as on main, since the hash and the checkpoint reads would probe the path. Every spec path the folder pick resolves goes through that gate first (`run_lifecycle._listed_spec`): the spec being started and each saved run's, so a saved run of a refused path is skipped unresolved when another spec with its stem starts. A set `taskrunner.workspace_dir` (or a run's `workspace_dir`) is used as it is. `start_background` binds the folder (`_configured_work_dir` resolves a moved setting off the event loop; with none set, `_spec_work_dir_owned` finds the spec's folder off it too, `Project.owns_task_dir` set only for its own `{spec_stem}-{hash}` folder) and its `run` uses that folder, also when the setting moves in between. It is not the folder of the spec or of the chat, so a start names it: `POST /api/taskrunner` answers it as `work_dir`, the `task_run` tool's reply tells the agent to pass it on, and the `Task started` notice (which `kirocrew run` prints) says `Started for:`. All are sent before `git_coord.init_workspace`, so they name the folder the run was started for and say that in a git repository the steps work at the top of a separate checkout of the whole repository, on a new branch, also when the run was started for a subfolder, and straight in the folder when that checkout cannot be made
- `cancel(task_id)` cancels specific task; `cancel()` cancels all. A cancel sent while a pause is still in progress (`pausing`) wins: the run ends `cancelled` with its unfinished steps cancelled, as a cancel on a running run does. A stop-frozen run whose pause `_settle_stopped_run` is already writing keeps that pause
- Completed cron runs are pruned on new start, except a held one (below); other completed runs retain bounded history: a start keeps the `_FINISHED_RUNS_KEPT` (10) finished runs (completed, failed or cancelled) whose `started_at` is newest and drops the rest from the registry and `runs.json`, oldest `started_at` first, equal stamps in insertion order. A restart, a resume and a plan's execution stamp the run anew, so it is kept as the newest, as the run rail lists it. A finished run with no stamp (a plan cancelled before it ran) is treated as no newer than the stamped finished run just before it, any finished run inserted after it, or its own cancel (`finished_at`), and goes before a stamped run it ties with, so it is never kept over the stamped run just before it or any run after it. A held run, one whose restart or resume is already reserved (`_start_ids_in_flight`) or whose stop is still being written (`_stop_settles`), is never pruned, though it still reads finished; a held non-cron run keys the runs around it as any other does, and a held cron run keys none of them. A restart or resume reads its run before it waits on `_start_lock`, so `_reserve_start` refuses it (`Run <id> not found`) when a start that held the lock first pruned that run. The prune leaves the run's work directory on disk.
- `_tasks` cleaned in `finally` block (no leaks)
- Each run logs its steps under its own history key, `taskrunner:run:{task_id}` (`_bound_history_key`). A key holds one execution and each chat has its own, so the key is never built from the spec's file name: a second chat could then not run a file of a name the first one used. Binding it is part of the run: a refusal ends the run `failed` with the reason
- `start_background()` and `execute_plan()` enforce `_MAX_CONCURRENT_TASKS` before changing run state, so rejected admission cannot leave a partially started run. With a task admission attached (below) the guard is skipped: the lane meters the steps, so an over-limit run queues instead of being refused.
- Replanned steps also reset sessions after execution (no leaks in `_try_replan`)
- Installing a revised plan marks every failed step (a parallel group can fail more than the one handed to `_try_replan`) and the original plan's steps that never started `superseded` (the latter also `PENDING` → `SKIPPED`); `execute_plan` never resets a superseded step, so a later resume runs only the revised plan. The failed step keeps `FAILED` and its error, and the review chat (`to-chat`) still lists it but reads the run's outcome only from the steps that were not superseded; `superseded` is persisted in `runs.json`

## Durable task queue (`taskq.adapters.runner`)

`attach_task_admission(admission)` routes the runner through the shared task
store (`docs/system-specs/modules/taskq.md`, § Runner adapters). `None` (the
default, and every test that does not attach one) keeps the legacy behaviour.
Incognito and temporary executions use the admission's existing in-memory path.
They share the same live lane and memory-pressure checks with persistent steps,
but create no run container or step row, event, dependency-coordinator entry, or
terminal retry write. Their handles release the lane normally on completion or
cancellation. Restricted executions are not resumed from durable queue rows;
restart recovery has no restricted task body to replay.

For persistent executions with an admission attached:

| Unit | Row | Lifecycle |
|---|---|---|
| a run | `taskrunner:<task_id>` (`kind=taskrunner_step`, `params={task_id, name, spec_path, steps, safe_retry}`) | `_taskq_begin_run` (an `async def`: `accept_async` + `claim_only_async` + `running_async`, every store touch on the writer thread) accepts + claims it with no lane slot -- the run executes nothing itself -- right before `_execute_tasks`, so `safe_retry = bool(run.branch_name)` is known. A refused `starting → running` mark on this row is answered by the row's STATE, not by the refusal (below), and a cancel landing during the mark cancels the row synchronously, since the handle is not in `_run_handles` yet for `_taskq_end_run` to settle; `_taskq_end_run` (also `async def`) settles it from the final status: `completed → done`, `failed → failed`, `paused` / `cancelled → cancelled` (an operator decision ends this execution; a resume is a NEW row, so the adopter never restarts what the operator stopped) |
| a step | `taskrunner:<task_id>:task<N>` (child of the run row, `params={task_id, index, title, safe_retry}`, `scope_ref={auto_approve, agent}`) | `_taskq_admit_step` accepts it through `accept_async` (write-before-ack; a refused write fails the step closed, it never runs off the record) and `await admission.admit(...)` -- memory-pressure DEFER, a lane slot by effective cap, `claim` under a lease -- BEFORE the step opens a session; `_execute_single_task` marks it `running` and settles it `done` / `failed` / `cancelled` — once the step is RUNNING. That mark is a FENCE, not a notification: `admit` committed `starting` one statement earlier, so a refusal is a newer owner or a store outage, and the step body does not run under it (the row is failed and the step returns False) because a row left `starting` reaches no WAITING state and could not persist the first dependency or input wait the turn needed. A cancel that lands earlier, while `admit` is still waiting for a lane slot (a run cancel, a pause, the global timeout), is settled `cancelled` by the ADMISSION instead: `_execute_single_task` catches only `RunnerTaskCancelled` there, and a `queued` row left behind would never be claimed again because `taskrunner_step` has no dispatcher (`taskq.md` § Runner adapters). A cancel that lands after `admit` returned and before the body runs (while the `running` mark is written, or while the workflow view is told the step started) is `_execute_single_task`'s to settle: the mark has its own synchronous `cancel` arm and the start publication sits inside the body's `try`, because the handle already holds the lane slot and the lease. The normal arms await (`done_async` / `fail_async` / `cancel_async`); the `except CancelledError` / `except BaseException` arms use the SYNCHRONOUS write, because an `await` there can be interrupted before the write is submitted and a dropped terminal write leaves the row active for the next boot's reconciler |

A step re-run after a failure (retry, replan, resume) gets `~N` suffixed ids so the
earlier outcome stays on the record. The lane is `system` for a run whose
`source` is `cron` or `hook`, else the session the run was started from
(`_run_session_keys`).

The run row's slotlessness is what keeps this parent/child pair off the lane's
self-block fence: a step is a DESCENDANT of the run row, and the lane refuses a
descendant whose own ancestry holds every slot ([taskq.md](taskq.md) § A
descendant is never parked behind its own ancestor). A container row that took a
slot would be exactly that ancestor, so its steps would be refused instead of
queued at cap 1.

**The container row's `running` mark is read for the row's STATE, never for the
refusal itself** (`_taskq_begin_run` → `_taskq_row_state`), and that is the one
place this row is deliberately unlike a step row. A step fails closed on the same
`False` (the cell above, and `workflows/agent_pool.py` on the workflow path)
because it holds a lane slot and must reach a WAITING state, which `starting`
cannot; this row holds no slot and enters no wait, and `TRANSITIONS[STARTING]`
carries every active terminal, so `_taskq_end_run`'s write still commits from
`starting` -- measured: a `database is locked` on that one write leaves the row
`starting` for the whole run, the run completes, the terminal write commits
`done`, and the next boot's reconcile examines nothing. What the lost mark costs
is the `{phase, steps}` progress marker. Failing the run over it would also be
incoherent with the same function's other arms, which run the plan with NO
container row at all when the accept or the claim does not commit. A TERMINAL
state is the case that does end the start (`RunnerTaskCancelled`, no handle kept,
so the run's exit path writes nothing over the outcome): the unfenced
`unknown_side_effect` a second incarnation's `reconcile_on_boot` writes for an
active row it does not lease can land in exactly that window, and a plan must
never execute under a row that already has an outcome. An unreadable state reads
the same as an absent one -- a read that could not be taken is never why an
accepted run is refused. Pinned by
`test_a_run_whose_container_row_already_ended_does_not_start` and
`test_a_lost_run_row_mark_keeps_the_run_and_still_settles_the_row`.

Inside a step (`task_executor.execute_task(..., taskq=handle)`):

- **Stop reason.** `EVENT_COMPLETE` goes through `classify_stop_reason`; a
  non-success raises `_TurnNotCompleted` inside the attempt. `stalled` /
  `recovering` consult the recovery ladder's L3 rung
  (`admission.decide_recovery`, or `default_ladder()` when no ladder is
  attached): a `retry` decision writes the row `running → recovering` with
  `next_run_at = now + delay`,
  releases the lane slot, waits `_recovery_delay(delay)` (a module seam), then
  `reclaim`s the row under a NEW generation -- the interrupted turn's late
  writes are fenced as `stale_result` -- and re-runs the turn with a prompt that
  names the stall. A turn that ends because a call's own silence timer ran
  out never reaches this arm while its continuation budget lasts, unless the
  engine leaves the stall's cancel unanswered: that turn ends `stale_recover`,
  so the step resets the session and re-runs as after any stall (see
  [acp-client](acp-client.md), "The stall end waits for the cancel's answer").
  Otherwise `continue_timed_out_calls`, which the step's stream runs through,
  tells the same session the call timed out and goes on with the model's answer
  inside the same turn, at most `STOP_RECOVERY_MAX_RETRIES` times, the
  completion's usage summed over both prompts. `execute_task` is a coroutine on the gateway loop, so every
  handle write it makes goes through an `*_async` seam (`recovering_async`,
  `running_async`) and every answer read through `recorded_answer_async` /
  `consume_answer_async`: the DB half runs on the store's writer thread, the
  slot release and the in-memory bookkeeping stay on the loop. An exhausted rung ends the step FAILED with `task.result`
  (the partial) kept and `task.error` saying so. `cancelled` and a
  non-retryable `failed` end the step FAILED at once, partial kept; a retryable
  `error:` goes through the ordinary bounded retry ladder. Without a `taskq`
  handle the stall goes through that same ladder immediately (no delay), which
  is what `test_subagent_stop_reason_consistency.py` pins.
- **A stall and a logic failure spend DIFFERENT budgets, because they are
  different in kind.** A logic retry is a fresh attempt at work that WAS
  attempted and came back wrong; an in-place stall recovery is the same attempt
  continuing -- the backend went away, the work has not finished being attempted
  once. `MAX_RETRIES` therefore bounds the logic failures only: each approved
  stall recovery raises the loop's ceiling by its own turn
  (`attempt < MAX_RETRIES + stop_recoveries`) rather than spending one, so two
  ordinary failures can no longer consume the budget a later stall needs, and
  three stalls can no longer take the retries an ordinary failure after them
  needs. `attempt` stays the TURN ordinal, which is what keeps the re-run's
  prompt naming the stall and continuing from the partial instead of re-running
  bare.
- **The ceiling on in-place re-runs is the step's own, not the ladder's.** The
  ladder's L3 count is per-unit and DECAYS after `cooldown_secs`, so a stall
  once per cooldown is approved for ever; `STOP_RECOVERY_MAX_RETRIES` -- the
  same in-place budget the chat slot's `_tool_stall_retries` and the sub-agent's
  `_stop_recovery_used` spend -- bounds one step's re-runs whatever the ladder
  forgets. Both bounds apply: the ladder refuses first in one incident,
  the ceiling holds when its count has decayed.
- **Every durable write on the recovery path is a PRECONDITION, and its refusal
  is an in-band step outcome.** A refused `recovering` write leaves the row
  `running`, which the re-claim would find under another owner and RAISE on --
  unwinding an accepted run over one step -- so the step ends FAILED with its
  partial instead. Same for a `reclaim` that raises (`RunnerTaskCancelled` from
  an operator cancel during the backoff, `RunnerAdmissionRefused` from the
  store) and for a refused `running` mark after the re-claim: `starting` reaches
  no WAITING state, so a turn re-run under one could not persist the first
  dependency or input wait it needed, and the mark may have been fenced by a
  newer owner. Pinned by `test_task_executor_stall_recovery.py`, one case per
  refusal.
- **A refused ADMISSION is the same kind of outcome: a failed step, in band.**
  `_execute_single_task` catches `RunnerAdmissionRefused` beside
  `RunnerTaskCancelled` and returns False, so the step is FAILED with the
  refusal named and the run reaches `_try_replan` — the runner's whole answer to
  a step that did not land. Every refusal that gets there is covered by the one
  arm: the accept the store would not take, a `claim` that hit an outage, the
  fenced `starting` write, and `RunnerLaneSelfBlocked` (a
  `RunnerAdmissionRefused` subclass) when the lane is held end to end by the
  asking row's own ancestors. It has to be caught HERE and not in one branch of
  `_execute_tasks`: the parallel branch's `gather(return_exceptions=True)`
  absorbs a raise while the sequential branch has no such net, so a refusal
  there would unwind the accepted run past the replan — and even in the parallel
  branch the absorbed exception left the step `pending` with no error to show.
  `task.error` has ONE writer for this outcome (`_taskq_admit_step` re-raises
  without writing it), so an operator never reads the message the other one
  overwrote. Pinned for both branches by
  `test_taskrunner_taskq.py::test_a_refused_admission_fails_the_step_and_reaches_replan`.
- **Dependency signal.** An exception `taskq.dependency.classify_exception`
  recognises (or one carrying `dependency_signal`) parks the row in
  `waiting_dependency` (`admission.yield_dependency`), slot released, the
  session resident; the coordinator's wake (or `admission.tick()` at
  `retry_at`) re-admits it through capacity and re-runs the turn without
  spending an attempt. Terminal signals (auth, permanent parameter error) and
  more than `DEFAULT_MAX_ATTEMPTS` waits fail the step. A sign-in error is
  answered before the classifier runs and fails the run too (see Cycle
  Detection).
- **Input wait.** The runner adapter's `waiting_input` / `answer_input` pair
  (`taskq/adapters/runner.py`) parks a row with its lane slot released and
  wakes it with the operator's answer; a step re-dispatched after a crash
  replays a persisted, not-yet-consumed answer
  (`admission.recorded_answer_async`) under `## Operator input` and marks it
  consumed (`consume_answer_async`) only once the step has durably completed. No TaskRunner caller enters `waiting_input`: the executor never parks a step
  in this wait on its own. Never auto-answered.

### Adoption after a restart

The boot reconciler has no adapter for `taskrunner_step`, so it only drops the
dead lease and stamps `awaiting_adapter`; `legacy import` rows arrive
`recovering`. `attach_task_admission` schedules one `adopt_task_rows()` sweep
(a concurrent explicit call joins it rather than adopting twice), which runs
`taskq.adapters.runner.adopt_orphaned_rows`. The sweep resumes each run through
`execute_plan(..., adopting=True)`, which re-checks under the start reservation that
the run is still `paused` or `planned`: a run cancelled while the sweep set up an
earlier run stays cancelled, and the sweep ends that run's adopted queue row
(`cancelled`) instead of leaving it `recovering`. The sweep is armed only when the
admission ALREADY has a store: the gateway attaches once while the manager's
store may still be opening off the loop (so both consumers can refuse typed
from the moment they serve) and again at the store-ready boundary, and the
store getter is live — an attach that armed a sweep with no store would adopt
on the loop pass after the store landed, concurrently with the sweep the second
attach arms, and two sweeps over one set of rows can settle a row the other has
already handed back to its run. The store-ready attach does not wait for workflow
recovery, so a sweep that reaches its resumes while attachment is still deferred
holds them until the service attaches (`await_workflow_attachment`) instead of
having `execute_plan` refuse them as `workflow_initializing`; after a failed
initialization, or a deferral made once the gateway is stopping, each resume is
refused and logged, and the run stays `paused`:

| Row | Verdict |
|---|---|
| run row, `is_safe_retry` (`params.safe_retry`, i.e. the run had a git worktree, or class `none` / `idempotent_key`) | `recovering`, then `execute_plan(task_id)` -- only steps that did not PASS re-run (`runs.json` / `progress.md` is the checkpoint); a "Resumed after a gateway restart" notice follows a resume that started |
| run row, not safe (legacy import, no worktree) | `unknown_side_effect`; the run stays `paused`, a "Run not auto-resumed" notice tells the operator to review and resume by hand |
| run row, safe, that `model.RECOVERY_MAX_ATTEMPTS` (3) earlier gateway lives already resumed | `failed` (`adopted: lost_owner_limit`, listed in `AdoptReport.lost_owner_limit`); the run stays `paused`, a "Run not auto-resumed" notice says the limit counts every gateway stop, a routine restart as much as a crash, and the operator resumes by hand (which opens a new `~N` row) |
| step row, safe | `failed` ("interrupted by a gateway restart; re-run on resume") -- the resume creates a fresh `~N` row for it |
| step row, not safe | `unknown_side_effect` |
| any row still `queued` (accepted, never claimed: the crash landed while it waited for a lane slot) whose `params.accepted_by` is a DEAD incarnation | `cancelled` ("never started") -- nothing ran under it, and a resume re-accepts a new row, so leaving it claimable would only park it forever: `taskrunner_step` has no dispatcher |
| still leased by this incarnation, or `queued` under THIS incarnation (its owner is parked in a live `admit`) | skipped |

Pinned by `test/test_taskrunner_taskq.py` and `test/test_taskq_runner_adapter_durability.py`.

## Pause / Resume

Tasks can be paused and resumed without losing progress:

- `pause(task_id)` — sets `run.status = "pausing"` and cancels the asyncio task gracefully; the `_execute()` `finally` block promotes `"pausing"` → `"paused"` after session cleanup
- Resume is not a dedicated method — call `execute_plan(task_id, agent="", fresh=False)` to restart a run whose status is `"planned"`, `"paused"`, `"cancelled"`, or `"failed"`. It resets incomplete (non-passed/non-skipped) tasks to `PENDING` and re-runs from there (with `fresh=True`, resets all tasks)
- `execute_plan`'s `agent` applies only to a run that has not begun (`"planned"`), the same rule as its `workspace_dir`; an empty one keeps the planned agent. A paused, cancelled or failed run resumes on the agent it ran with, whatever the caller sends (the Projects page sends its agent selector with Resume as well as Execute)
- Paused status visible in dashboard UI as distinct color/icon
- API: `POST /api/taskrunner/{task_id}/pause`, `POST /api/taskrunner/{task_id}/execute` (resume/restart) — there is no `/resume` route

### Crash Recovery

On gateway restart (`_load_runs`), a run left in an active state is settled so no run appears active without a backing asyncio task:

| Persisted status | Becomes |
|---|---|
| `running` / `pausing` with tasks | `paused`; an `IN_PROGRESS` task returns to `PENDING` with its attempt refunded |
| `running` / `pausing` with no tasks | `failed` (crashed before decomposition completed) |
| `planning` | `failed` (re-plan to continue) |
| `cancelling` | `cancelled`; open tasks (`IN_PROGRESS`, `PENDING`, `REVIEWING`) become `CANCELLED` |

A run recovered from `running`, `pausing` or `cancelling` also has `auto_approve` cleared and its auto-approve scope deactivated, so the user re-affirms trust on resume. Its `agent` is restored from `runs.json`, so the adoption sweep's `execute_plan(task_id)` resumes it on the agent it ran with; an entry written before the field existed loads with `""`, the default agent.

A graceful gateway stop or restart ends active runs the same way a crash does. `_shutdown` calls `TaskRunner.begin_shutdown()` before it stops memory, the MCP broker or any session, because those stops break the step that is running; a set `shutdown_event` (the stop signal) counts the same from the moment it is set. From then on a run that is still `running` is not re-planned, a replan already under way that the stop cuts short does not fail it, and a failure or an exception the stop causes does not mark it `failed` or `completed`. A cancellation (`CancelledError`) is always a cancel, never read as the stop, because some cancel paths (Workflow Runs) cancel the driver without setting `cancelling` first. Its driver's `finally` saves its progress with the status still `running` and skips `_taskq_end_run` and `git_coord.finalize`, so the run row stays for the adoption sweep and the worktree stays on disk; the restart settles the run by the table above and resumes it from its checkpoint. A run the operator was pausing or cancelling (`pause()` and `cancel()` set the status before they cancel) still ends as before. A run whose driver already exited at the stop is listed in `_stop_frozen`; a later `pause()` or `cancel()` schedules `_settle_stopped_run` (held in `_stop_settles`, apart from `_tasks`, so a repeated cancel cannot cancel it), which writes the `paused` or `cancelled` outcome and ends the queue row as the driver's `finally` would have. A Workflow Runs cancel of a TaskRunner-driven run reaches it too: `WorkflowService.cancel` also calls `TaskRunner.cancel(task_id, exact=True)` when the registry accepts the cancel. A paused run has no driver task, so nothing would end it: `WorkflowService.cancel` calls the awaited `TaskRunner.cancel_paused(task_id)`, which returns True only once the named run is `cancelled` and persisted, and False for a run that is neither `paused` nor `planned` (a new plan waiting for approval is `planned`, with its Workflows run paused, and has no worktree yet) or that has a start or a settle already running. It takes `_start_lock`, registers its settle in `_stop_settles` before releasing it, where `_reserve_start` refuses a restart while that settle is running, so a resume cannot begin while the worktree is being finalized; it ends the unfinished steps `cancelled` and settles through `_settle_stopped_run(run, finalize_git=False)`: the pause already cleaned up the worktree and a run recovered as paused keeps it for a resume, so a cancel never removes a worktree a second time. If persisting fails, the run goes back to the status it had with its steps and the error propagates, so the cancel can be repeated. `cancel()` with or without an id still leaves paused runs resumable. `_admission_closed()` refuses new runs once `begin_shutdown()` has run.

- Prevents zombie tasks that appear running but have no backing asyncio task
- User can resume manually from dashboard
- Persisted via `runs.json` — status survives restart
- With a task admission attached, a git-coordinated run is resumed automatically from its checkpoint by the adoption sweep (§ Durable task queue); one without a worktree stays paused for the user
- A step that fails once the stop began, in a run still `running`, sends no `Error: Task N/M failed` notice and extracts no failure lesson: the restart runs it again. A step of a run the operator was pausing or cancelling, and a step that fails with no stop, still notify and learn

### Force Approval Gates

`task_executor.execute_single_task()` evaluates task-level approval before agent execution.

- With an `on_approval` callback, either `requires_approval` or `force_approval` prompts the owning surface; a denial pauses the project for editing, and `_try_replan` plans nothing for a `paused` run.
- A plan reply, a plan edit and a pending-task edit read both flags with `task_planner.approval_flag`: the texts `true` and `false`, in any case, are the booleans, and any other value keeps its truthiness, so an unclear flag asks for the approval.
- `on_approval` is called as `on_approval(task)`. Before the call the executor sets `task.run_task_id` to its run's `task_id`, so a gate can name which run it holds: up to three runs execute at once and their task indexes overlap.
- Without that callback, `requires_approval` logs a warning and continues, while `force_approval` fails closed and prevents replanning around the gate: it fails the run, and `_try_replan` plans nothing for a run that is already `failed`.
- `cli_server.py` constructs the standalone `kirocrew run TASK.md` runner without an approval callback. Use `force_approval`, not `requires_approval`, for an action that must not execute unattended.
- The dashboard supplies the callback and renders Approve/Deny controls in the project detail view.

## Parallel Execution

Parallel groups are throttled to prevent resource exhaustion from simultaneous kiro-cli cold starts. Each kiro-cli cold start spawns MCP server child processes, so concurrent tasks multiply startup pressure.

The planning prompt asks for steps numbered from 1, each with its own `step` number, and
`depends_on` lists those numbers. A model may still count from 0, and that count read as
one from 1 drops the first dependency and moves the others back by one step.
`parse_tasks` therefore decides the count for the whole reply (`_first_step_number`): a
step that depends on the number just before its own position counts from 1, since from 0
it would wait for itself; else a dependency on 0 counts from 0; else the reply's `step`
numbers decide when they agree; else 1. Only what the parser itself reads takes part: an
entry without a title, the first step's own dependencies, a boolean and a fraction name no
step and decide nothing. The stored `Task.index` and `depends_on` always count from
1, and so do plan edits, which are not re-read this way (pinned by
`test/test_plan_reply_step_numbers.py`).

A parsed plan (LLM or YAML) goes through `task_planner.normalize_cross_group_deps`: a
step that depends on any member of an earlier wave also gets that wave's other members
whose index is below its own, and keeps every dependency it declared. A wave member at
or after the step's own index is never added (pinned by `test/test_plan_mode.py`).

Every resolved task in a parallel group is dispatched at once and an
`asyncio.Semaphore` caps how many run simultaneously, so a slot freed by a
finished task is refilled immediately (`TaskRunner._execute_tasks`, `taskrunner_parts/run_steps.py`):

```python
# bound ONCE per execution; a git run's steps share one worktree
max_parallel_steps = 1 if run.branch_name else self._max_parallel_steps
sem = asyncio.Semaphore(max_parallel_steps)

async def _run_bounded(t: Task) -> bool:
    async with sem:
        if run.status != "running":  # a sibling paused or failed the run
            return False
        if await _past_limit(self, run):  # siblings used up the time or the tokens
            return False                  # asked again once the step has its lane slot
        return await self._execute_single_task(run, t, history_key, session_key=...)

results = await asyncio.gather(
    *(_run_bounded(t) for t in resolved),
    return_exceptions=True,
)
```

**A git run runs its steps one at a time**, commit and review included, whatever the
setting says. Its steps share one worktree: `commit_step` stages every change in it and
a rejected step is taken back with `git reset --hard`, so two steps at once put each
other's files into the wrong commit, and a rejection deleted a file that another, passed
step had made. The cost is time: a group takes the sum of its steps, not the longest
one. The step prompt therefore marks a group `(parallel)` only on a run without git.
Running git steps together again needs a worktree for each step, merged back in order.

For a run without git the limit is `self._max_parallel_steps`, computed in `__init__` as
`min(taskrunner.max_parallel_steps, compute_memory_sized_parallel_cap(cfg))` and
re-derived at every run entry (see *Live config* below):

- `compute_memory_sized_parallel_cap` is the **host-safe ceiling**: available
  memory and the learned/configured per-agent memory cost size the result, then
  `agent.subagent_auto_max` caps it, never below 3 (3 when memory cannot be
  read), so the auto value is never 0. It carries the memory arithmetic the
  subagent cap does not use (`compute_max_subagents` is the
  `subagent_auto_max` ceiling, because the spawn floor bounds subagents per start)
  because no per-start memory floor prices a TaskRunner step. CPU is
  deliberately not a sizing term; the adaptive controller reacts to failing
  work instead.
- A positive `taskrunner.max_parallel_steps` may only **lower** it (intentional
  throttling for cost / rate limits). `0` or unset means "use the ceiling".
- An explicit knob value can therefore never raise concurrency above the
  host-safe maximum. A test that asserts a specific concurrency **must** pin
  `compute_memory_sized_parallel_cap`, or it measures the runner's hardware
  rather than the knob — a small CI runner computes 3.

### Live config: `taskrunner.max_parallel_steps`, `workspace_dir`, `test_command`, `require_verification`

The gateway constructs one `TaskRunner` from these four fields, but none is
boot-only. `_refresh_from_config()` runs at the entry of `run()`, `plan()` and
`execute_plan()`: it reads `live.snapshot()` (the watcher's last applied config,
a plain attribute read), re-applies the clamp above to the parallel cap and
`_resolve_workspace_dir` (the same sensitive-path validation the constructor
runs) to the workspace, and takes the test command and the verification rule as
config holds them. So a write from any writer takes effect on the NEXT run
without a restart. Before the watcher has primed there is no snapshot and the
refresh is skipped -- a `load()` there would parse and validate the file on the
event loop these entry points run on -- so the constructor's values stand until
the first run after priming.

Sizing the ceiling reads the host's available memory and the sub-agent cost log
(`cost_samples.jsonl`), and those three entries run on the gateway's event loop,
where a read that an on-access scanner or a saturated disk holds stalls every
session. So an entry does not let the refresh size it: it awaits
`_live_config_with_cap()`, which reads the snapshot and sizes the ceiling for it
on a worker thread, and hands both to `_refresh_from_config(cfg, auto_cap)` with
no await in between. When a reload lands during the hop the helper sizes the
ceiling again for the new snapshot, so the pair it returns is always the live
snapshot and that snapshot's own ceiling: the entry adopts what a refresh reading
the snapshot itself would, and an entry whose read was slow never puts an older
config back over the one a later entry adopted. With no config baseline or no
snapshot the helper returns `None` without reading anything and the entry skips
the refresh. `execute_plan()` awaits it directly after reserving the start, ahead
of the checks it makes under that reservation, so the hop adds no yield between
one of those checks and the refresh. The synchronous form
(`_refresh_from_config()` with no arguments, and the constructor's clamp, which
runs once per gateway start) still sizes the ceiling
on the calling thread. Three rules keep this predictable:

- **A running execution keeps its values.** `_execute_tasks` binds the cap into a
  local before its first group and every group of that run uses it; the work dir
  is bound into `run.work_dir` at entry; the test command and the verification
  rule are bound on the run object by `run_steps._run_verification` as
  `_execute_tasks` starts, and every step of that execution reads them back. A
  reload adopted by a later entry never resizes, re-targets or re-verifies an
  execution already in flight; a resume is a new execution, so a command set
  after a run failed for want of one is used when the run resumes.
- **Only a MOVED field is adopted.** The runner records the `taskrunner.*` values
  config held at construction; a field whose value differs from that baseline is
  taken from config, a field that is unchanged keeps the constructor's argument.
  An embedder or test that passes an explicit `max_parallel_steps=2`,
  `workspace_dir=...`, `test_cmd=...` or `require_verification=True` is therefore
  not overridden by a `config.json` that never
  mentioned them, and writing a field back to its construction-time value
  restores the constructor's target exactly. Clearing `workspace_dir` returns to the
  per-run folders under the base `work_dir` the runner was handed, as a restart with
  the field cleared does, even when the runner was built with a workspace.
- **A rejected `workspace_dir` keeps the current target.** The validator's
  `ValueError` (sensitive / credential path, already SEL-audited) is logged at
  WARNING and the previous work dir stays in force.

Per-task sessions (`taskrunner:{task_id}:task{N}`) are reset in a `finally`
block after the gather, so sessions are cleaned up even if `CancelledError`
interrupts it.

There is no per-index stagger delay or `os.getloadavg()` load guard — the
semaphore and the host-safe ceiling are the only throttling mechanisms.


## Runs Persistence

Persistent, non-cron runs are snapshotted throughout their lifecycle to the
registry file (`runs.json`, or the per-home name below) and loaded by `__init__`. The
file is in the `work_dir` the constructor was handed (`_registry_dir`), which is Kiro
Crew's own `taskrunner_main` folder. `taskrunner.workspace_dir` never moves it: that
setting can name the user's repository, and it can change while the list of runs must
stay whole. Only a caller that hands no `work_dir` keeps the registry in its workspace. Admission, plan/task edits, progress, terminal transitions, and
deletion all await the fsync-backed snapshot path. See
[Task snapshot persistence](#task-snapshot-persistence) for the full record,
privacy exclusions, failure handling, and ordering contract.

Every data home on one workspace root, the default or a custom one (see
[config](config.md#workspace-root)), shares that folder. So a `KIROCREW_HOME` override
names its registry there `runs-<data_home_id>.json` (the
`session_work_dir.data_home_id()` a run-dir marker records), and a gateway lists and
rewrites only its own home's runs (`_own_runs_file`). The default home and every folder
outside the root keep `runs.json`. Every write goes to the file `_load_runs` read.
Both macOS bases (`/Volumes/workplace` and `~/workplace`) count as the default root, so a
volume mounting later never changes a folder's name.

Earlier versions kept the registry in `taskrunner.workspace_dir` when that was set. A
start with the setting on a folder copies the rows of the registry there into its own
file, once per folder (`_adopt_workspace_rows`). A run that is only in the old file is
added. Of a run that both files hold with different content the row with the later time
stays, in the place the own row had: the latest `started_at` or `finished_at` of the run
and of its steps, as a run that died has no end time. When the row of the workspace is
taken, the own version is replaced and kept nowhere. On a tie the own row stays, and the
other version stays in the old file only: an edit sets no time. A full plan edit also
drops the times of the steps and leaves the run `planned`, so for an own row in that state
only the times of the run count. The log names each such run, both files and the version
taken. The rows keep the order of their files, the newer file last, because the last row
is the latest run. Only a list is read, and only a row the restore itself can read is
taken (`_row_times`), so none can block a later save. An older shared `runs.json`
there gives only this home's rows. The file in the workspace is never written, moved or
deleted.

`<registry file>.adopted` maps each folder to `true` when every row of its file was read.
Until then (a volume that is not mounted yet, a missing file, a row whose session record
cannot be read) it maps to the ids this home listed so far. Saves go on, and the next
start tries again and leaves out the listed runs that were deleted meanwhile. When our
own files cannot be read or written, saves are refused until the next start, which copies
again, so a deleted run does not come back.

On the first start under a per-home name, `_adopt_home_rows` copies the shared
`runs.json` rows whose `taskrunner:<task_id>:runtime` session record is in this
home's own session history (binding the run's execution writes it) into the new
per-home file; the shared file is never written, moved or deleted. Rows it
cannot attribute stay there, and a warning names the file and counts them. If the
copy cannot finish (a read or the write fails; a record whose first line is
corrupt counts as unattributed, since no restart could read it), the start fences
writes until a restart, so no new snapshot creates the per-home file and ends the retry. A later
start reads its own file and copies nothing. Pinned by
`test_taskrunner_atomic_persistence.py::TestRegistryPerDataHome`.

A plan's default work directory is provisional until the plan is accepted. A
failed attempt removes that taskrunner-owned directory; an explicit caller
workspace is never removed.

## Access Paths

| Path | Entry Point | Behavior |
|------|-------------|----------|
| CLI | `kirocrew run TASK.md` | Blocking, stdout progress, `--no-test` flag (each step reports verification `skipped`) |
| Slack | `task run <spec>`, `task run status`, `task run cancel` (alias `project run`), and the `/task run …` slash form | Keyword interception (`messaging/commands.py:task_command_reply`); a bare `run <path>` is not matched |
| Dashboard | REST API + Tasks UI panel | See API Endpoints below |

## API Endpoints

The `/api/projects` alias (list, get, rename, delete) answers only the owner and an admitted Shared Crew teammate; any other dashboard session gets 403 `owner_only`.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/taskrunner` | Status with all runs, each with its `task_details` |
| POST | `/api/taskrunner` | Start from file path or inline (`__inline__:` prefix). With `content`, a file path's text as the calling chat read it (`task_run` sends it), the run uses that text and the path only names the run |
| POST | `/api/taskrunner/cancel` | Cancel specific (`{task_id}` in body) or all |
| POST | `/api/taskrunner/plan` | Decompose input into a planned project. `"include_memory": false` plans and later runs every step without the memory group |
| POST | `/api/taskrunner/plan/cancel` | Cancel planning |
| POST | `/api/taskrunner/from-chat` | Create or update a plan from chat-provided steps |
| DELETE | `/api/taskrunner/{task_id}` | Delete finished run from memory + disk |
| PATCH | `/api/taskrunner/{task_id}/name` | Rename a project (`name` must be a string, else 400; trimmed; blank is 400 here and no change on the `PUT /api/projects/{id}` alias) |
| PATCH | `/api/taskrunner/{task_id}/tasks/{index}` | Edit a pending task |
| PUT | `/api/taskrunner/{task_id}/plan` | Replace the planned task list |
| POST | `/api/taskrunner/{task_id}/retry` | Retry from step N (`{from_step}` in body) |
| POST | `/api/taskrunner/{task_id}/pause` | Pause a running project |
| POST | `/api/taskrunner/{task_id}/execute` | Execute or resume a planned project |
| POST | `/api/taskrunner/{task_id}/to-chat` | Open task results in a chat slot for manual review: `task-review-<token>`, linked to the `taskrunner:<task_id>:chat:<token>` session minted for it and owned by the app the task ran for, which passes the per-slot checkpoint on it ([App Kit platform §13](app-kit-platform.md)); export and rewind still refuse an app any slot with a linked session, this one included. Reopened from History by the dashboard user, its transcript comes back as a tab named by its transcript stem and bound to that session (`metadata_codec.slot_args`), so new turns keep landing in it; an incognito or temporary transcript's mode is admitted for that session key (`_read_memory_mode`), so the tab keeps that mode's limits. An app's resume stays unbound. The first POST for a completion appends the run summary and starts an agent turn on it: for a planned run, the one-line ask `PLAN_CHAT_ASK` and then the `# Task Plan: <task_id>` summary; otherwise the `# Task Review` summary. The summary is the task runner's text, so it goes out as injected context and a picture it names reaches the model as its path; its row carries `TEXT_INJECTED_META_KEY`, so a regenerate re-runs it the same way. The chat is named `Plan: <task_id>` or `Review: <spec>` and pinned as a reload restores a saved title (`_titled`, origin `user`), so the end of that turn never hands the name to the auto-titler. A completion is one run attempt in one state, keyed on the task id, the run's start time, its status and the branch (plan or review). The plan branch also carries a digest of the plan summary, so a POST after the plan's steps were edited opens a new chat with the current plan. A status the run settles out of during cleanup (`cancelling`, `pausing`) counts as the one it settles on, and the finish time is left out because the runner stamps it again after announcing the completion. An in-memory map on the dashboard state records the slot each one opened. While that slot is open, a repeat POST returns it with no second summary and no new turn; a concurrent POST waits for the first one's slot. Executing, resuming or retrying a run stamps a new start time and opens a new slot, as does the run reaching its outcome after a POST while it was going, and a POST after the slot was closed or the gateway restarted |
| GET | `/api/taskrunner/{task_id}/plan-context` | Return a planned run's plan text (`plan_to_chat_context`), the summary `to-chat` writes into the run's plan chat under the one-line ask `PLAN_CHAT_ASK`; 404 when the run is missing or not planned. No dashboard page reads it: a planned run's **Chat** calls `to-chat`, and the client's `planContext` has no caller |
| GET | `/api/taskrunner/{task_id}/plan.yaml` | Export the plan as YAML |
| POST | `/api/taskrunner/refine` | Start background user-input → task-spec refinement; progress arrives via `refine` WS events or GET polling |
| GET | `/api/taskrunner/refine` | Refine status |
| POST | `/api/taskrunner/refine/cancel` | Cancel refine |
| POST | `/api/taskrunner/refine/answer` | Legacy answer hook; current refine never enters a question wait, so ordinary calls return 409 |
| POST | `/api/reveal` | Reveal a path in the host file manager for a direct-local caller; remote or launcher-less cases return a clipboard-copy fallback |

The mutating task-runner routes, and its reads (the status, `plan-context`, `plan.yaml` and the
refine status), pass `require_owner_for_dashboard_caller`: a dashboard-user
request (`app == ""`) must be the dashboard owner (`require_owner_dashboard_request`,
403 `owner_only`); an internal-secret loopback caller (the `task_run` MCP tool) and an
app token keep the controls that already govern them (the app is confined to its
manifest's declared paths). `POST /api/taskrunner` with a non-inline spec path
screens it through `_validate_spec_path` (`hooks.validate_file_path`, off the event
loop): a traversal, a missing file or a UNC/laundered link answers
`400 invalid_spec_path`, and a sensitive credential path answers `403 access_denied`.

An app caller (a non-empty `app` claim) that names an `agent` on `POST /api/taskrunner`, `POST
/api/taskrunner/plan` or `POST /api/taskrunner/{task_id}/execute` must name one of its own agents:
`_foreign_agent_refusal` (`dashboard/handlers/taskrunner_app_agent.py`) runs the proof `ctx.turns`
holds a turn to (`agent_turn_sdk._not_own_denial`, off the event loop): the file the session
resolver picks for the
name, `agent.spec_pins` applied, must be the `<app>--<agent>.json` the app bridge wrote. A file's
stem (`<app>--<agent>`, the only name of a spec that declares none) passes too, when it starts
with the app's own `<app>--` prefix and the resolver picks `<stem>.json` in the user agents folder
(`_own_filed_stem`). That test reads no install record and no manifest, so it answers the same
while an install is damaged or an update runs; a `.json` file the owner made by hand under that
prefix runs by its stem, as it did before the check. A markdown spec under the prefix is refused by
every name, and so is a spec file that has a second hard link, the app's own filed copy included:
the resolver reads no such file. Any other
name, a name pinned to another file, a name two specs declare with no pin, a non-string or a proof
that cannot run answers `403 not_own_agent` before fair admission, the inline spec write and the
runner. On execute, a run that has begun keeps its agent, so the name must also be the one the run
keeps: the route refuses a mismatch early (`_kept_agent`), and `execute_plan(app_agent=)` compares
again under its start reservation and raises `AgentTurnRefused` on a mismatch, answered the same
way. Each such request files one `app_isolation` SEL row (`taskrunner.start`, `.plan`, `.execute`):
`denied` as a refused spawn's is, `allowed` with the agent named (on execute in one `finally`,
whatever way the request ends). A caller with no app claim is not judged there.

A request that names no agent (absent, `""` or `null`) would run on the owner's default agent, so one
that carries an installed app's claim is refused `403 app_agent_required`, with one `denied`
`app_isolation` row and before fair admission, the inline spec write and the runner: on start and
plan always, and on execute and retry (`taskrunner.retry`; retry takes no agent) when the run keeps
no agent (`_run_agent`). A run that keeps an agent runs it, and a reference to no run is the
runner's to answer. So a `task_run` call, which posts no agent, starts nothing when it carries an
installed app's claim. A request whose claim starts with `local-grant:` (a Crew API grant's
session) or `owner-remote:` (the owner's remote credential) is not judged for naming none: it is
answered as before. The rule reads the app claim the request carries; how that claim is set is
not part of it.

Task Runner is off by default (`taskrunner.enabled` defaults to `false`, and only a
literal `true` turns it on), so a new install shows no Task Runner. An upgraded
install keeps the state it had: the gateway, off the event loop once the dashboard
socket is bound (after `KIROCREW_READY`, in `gateway_runtime/service_boot.py`), so the
boot never waits on it, stores `taskrunner.enabled` once in `config.json` when the file
holds no bool (`taskrunner_switch.settle_task_runner_default`). That load writes the
marker below only on a home that has none, so it never changes an earlier build's. The proof
of an earlier build is a `connections_ui_migrated.json` marker without the
`taskrunner_new_home` field this build adds when it writes that marker; the marker
is read only as a regular file, at most 4 KiB, and one it cannot read decides
nothing. An upgrade stores the old `projects` record's state while the install
holds it, else `true` (those builds read any value but a literal `false` as on); a
new home stores `false`; a missing `config.json` is left to the default document the
start writes, which holds `false`. No config load and no CLI command writes it, a
stored bool, a malformed section and an unreadable file are never touched (the load reports the file), and a contended lock is tried again,
single-shot each time, about every 0.5 s for up to 10 tries off the loop (past that
the next start settles it). The write leaves the `meta` stamp as it is, since pending migrations
read the old version. A non-bool `taskrunner.enabled` in `config.local.json` is read
as unset, so `config.json`'s value shows through: only a literal `true` turns Task
Runner on, and the overlay file is not rewritten. Shortcut: a home no 0.7+ build loaded cleanly reads as new. Starting is refused while Task Runner is turned off (`taskrunner.enabled`,
Settings > Display > Sidebar): `POST /api/taskrunner` answers 409 `app_disabled`
("Task Runner is turned off. Turn it on in Settings > Display > Sidebar to start
tasks.") before any inline spec is written. The code is still `app_disabled`, the
answer these starts gave while Task Runner was the built-in app `projects`, whose
record's off state the boot cleanup carried into the setting
(app-kit-platform.md § Folding a built-in into core). Until that record is
retired, and while neither `config.json` nor `config.local.json` holds
`taskrunner.enabled` itself (a written key is the choice, as the carry treats it),
the check reads it as well (the `builtin`-origin record only, never an app a user
installed under the same name), so an off record (the owner's protected
disable included) refuses the start on a gateway started without the dashboard,
which never runs the cleanup, and after a cleanup whose write failed. An on record
never turns it on, and the cleanup carries only an off record, since the record sits
in a tree in-sandbox code can write. `POST /api/taskrunner/plan`, `/from-chat`, `/refine`,
`/{task_id}/execute` and `/{task_id}/retry` answer the same before a plan is
made, a refine session started or a run admitted (`_task_runner_disabled`).
The `task_run` MCP tool relays the start refusal, and
the chat command `task run <spec>` replies with that sentence. A saved
`task-plan` workflow is refused the same way before it is planned:
`POST /api/workflows/definitions/{ref}/run` answers 409 `app_disabled`,
`/workflow <name>` replies with that sentence and the `workflow_run` MCP tool
relays it. Saved Python workflows do not read the switch. Only a literal
`false` turns it off, and every start reads it through
`taskrunner_switch.task_runner_off`, so no restart is needed. The same check keeps
the `apps` governance allowlist deciding Task Runner under its old app name: a
policy that leaves `projects` out refuses every start with the policy's reason.

### Status Response

A partial example; each run also carries `name`, `auto_approve`,
`auto_approve_remaining_secs`, `original_input`, `source`, `spec_content`,
`lessons_learned`, `commits` and `groups`, and each task detail carries
`depends_on`, `requires_approval`, `force_approval` and its timestamps
(`task_reporter.build_status`).

```json
{
  "running": true,
  "runs": [{
    "task_id": "my-task_1771822344",
    "running": true,
    "status": "running",
    "spec": "/path/to/spec.md",
    "spec_name": "my-task",
    "started_at": 1771822344.0,
    "finished_at": 0,
    "tasks": 3,
    "current_task": 2,
    "completed": 1,
    "failed": 0,
    "skipped": 0,
    "error": "",
    "tokens_used": 5000,
    "replan_count": 0,
    "task_details": [{
      "index": 1, "title": "Create handler", "description": "...",
      "status": "passed", "verification": "not_configured", "error": "", "result": "...(bounded)...", "attempts": 1
    }],
    "work_dir": "/path/to/work/dir",
    "branch_name": "kirocrew/task/my-task_1771822344"
  }]
}
```

## Execution Limits

`task_models.py` owns retry, recovery, replan, total-task, timeout, token-budget, progress-file, and session-prefix constants; `TaskRunner` owns the persistence filename (`_RUNS_FILE`); the concurrent-run fallback (`_MAX_CONCURRENT_TASKS`) lives in `taskrunner_parts/run_lifecycle.py` and the parallel-step fallback (`_MAX_PARALLEL_TASKS`) in `taskrunner_parts/run_inputs.py`, both still importable from `kiro_crew.taskrunner`. `task_executor.execute_task()`, `TaskRunner._try_replan()`, `TaskRunner._watchdog_loop()`, and `task_executor.run_tests()` consume those bounds. `test_scenarios_v2_logic.py` pins retry exhaustion and `test_taskrunner_planning.py::test_replan_blocked_by_step_limit` pins the total-task boundary, so documentation names the enforcement seams instead of copying tunables.

The global timeout and the watchdog's stall bounds compare a run's AGE, not two wall-clock readings. `started_at` and `last_task_time` stay wall-clock for display and `runs.json`; `_MonotonicAge` keeps an awake-clock reading (`platform_compat.awake_now()`) of each. The one for `started_at` is taken where the run is stamped (a new run, a restart, a retry) and shared by `_execute_tasks` and `_watchdog_loop`, so the executor and the watchdog cannot disagree, and a wall-clock step neither times out or stall-cancels a healthy run nor spares one past its bound. The age is awake time: the awake clock stands still while the host is suspended, so a suspend is neither timeout nor stall time on Linux, macOS or Windows. The steps' own `asyncio` deadlines stay on the event loop's clock, `time.monotonic()`, which counts a sleep on Windows through Python 3.12. `test_taskrunner_run_steps.py::TestGlobalTimeoutClock` and `TestWatchdog::test_watchdog_measures_stalls_on_the_monotonic_clock` pin the step cases; a suspend on Linux or macOS reads as their forward step, the wall clock moving while the awake clock does not, and their `windows_sleep` rows pin a Windows sleep, where the wall clock and `time.monotonic()` both move while the awake clock does not.

## Declared step status

A step's turn ending normally says only that the agent stopped. A YAML workflow
agent may therefore name `status_file`: a path, relative to the step's work
directory, where the step reports its own outcome as a JSON object.
`decompose_yaml` accepts it only as a non-empty relative path with no `..` part
(`task_status_file.validate_status_file`), and it round-trips through
`runs.json`, `plan_to_yaml` and a plan edit. The plan chat's Tasks JSON names
`status_file` on every step (`""` for none), as it names `force_approval`, and
`update_plan_tasks` reads it from the edited item: a value sets it (a path outside
the work directory is refused), `null` or `""` clears it, and an item without the
key in an edit that names it on another item has none, so a step inserted, removed
or moved in that JSON keeps its own. Only an edit that names `status_file` on no
item keeps the old step's value at the same index. That is the step editor
(`ProjectDetailPage`), which edits every step in place and sends no
`status_file`, so a step it renames, even to another step's title, keeps its
declaration.

When a step that names one lands its turn, `task_executor.execute_task` reads the
file off the loop (`task_status_file.declared_failure`) before the test command
and the review run. A `"status"` of `"failed"` (any case) fails the step with the
error `The step reported failure in <file>: <reason>`, quoting a `reason`,
`error` or `message` string from the file, redacted and bounded. A file that is
missing, unreadable, outside the work directory once symlinks resolve, larger
than `STATUS_FILE_MAX_BYTES`, not valid JSON or not a JSON object fails it the
same way, because the step said it would write it. The bytes go to `json.loads`
whole, so UTF-8, UTF-16 or UTF-32, with or without a byte-order mark, is read as
written. The gateway reads it, not the step, so the read goes through
`hooks.safe_read_file_bytes_nolink` held to the work directory: a sensitive
path (`~/.aws/credentials` in a work directory that is the
home directory), a hardlinked inode, or a FIFO or other non-regular file is refused
without being read or opened for blocking, and that refusal (`could not be read
safely`) fails the step too. Any other status, or none,
lets the step go on to verification and review unchanged, unless its reply ends with
an `[OPTIONS:]` ask (below) or an unattended run refused one of its calls (Scope
limitation, below). The file is read as
found: a file an earlier run left in the same work directory counts.

A failure the step declared is not retried and not re-planned around. It also
fails the run (`run.status = "failed"`, `run.error = "Task N failed: ..."`), and
`_try_replan` plans nothing for a run that is already `failed`, so the step's
dependents never start and the DAG does not continue on the data the step said
is incomplete. The usual `Error: Task N/M failed` notice and failure lesson follow. A
resume (`execute_plan`) runs the step again. Pinned by
`test/test_taskrunner_status_file.py`.

A step whose final reply ends with a complete `[OPTIONS: ...]` trailer (the shared
`messaging.renderer.split_options_trailer` parse) asked the user to choose, and no one
reads a step's turn live, so it has not finished. `task_executor.execute_task` reads the
result right after the declared status file, before verification, so a test command
never runs for it, and this covers the review-rejected retry too: the step returns to
`PENDING` with `task.error` = `Waiting on input: <question>` (the reply's last paragraph
and its choices) plus "Edit this step with your answer, then Resume.", which the Task
Runner page shows on the step (with Smart notification on, "To answer, add your answer to
the task description, save it, then press Resume.", since the bell's card leads to that
editor); a `running` run turns `paused` with the question in
`run.error` (`kirocrew run` prints it and exits 1); and a `Task N needs input` notice
names the question. No failure notice or lesson follows, and, as for a denied approval,
the workflow run gets no finish for the step: Resume runs it again under the same agent
id, so it reads as a step a pause cut (`workflows.md`). `_try_replan` plans
nothing for a `paused` run (a denied approval's pause included), so the steps after it
never start, and a sibling still queued behind `taskrunner.max_parallel_steps`, or still
waiting for its runner-lane slot, does not start once the run has left `running`
(paused, or failed by a declared status file): the run is checked again when the slot
is granted, the sibling's admitted row is cancelled, and it stays `PENDING`. The step's
edits are not committed for it: they go with the worktree when the run ends, unless a
sibling in the same wave passes and commits the worktree. A step with a `status_file`
that asks instead of writing it fails the run through that check, which reads first.
Resume runs the step again from its description, so the person edits it with the answer
first. Only the trailer is read: a step that says in prose that it is blocked still
passes. Pinned by `test/test_taskrunner_planning.py` and `test/test_taskrunner_taskq.py`.

## Test verification

Execution and verification are separate outcomes. `TaskStatus.PASSED` says a
step's work completed; `Task.verification` says whether the operator's test
command proved it, as a `VerificationStatus` value (`task_models.py`):

| Verdict | When |
|---|---|
| `passed` | the configured command ran and exited 0. The only verified verdict |
| `failed` | it exited non-zero (a failing test, pytest collecting no tests, a timeout) |
| `skipped` | tests are turned off (`--no-test`), or the command could not start (a missing program or working directory) |
| `not_configured` | `taskrunner.test_command` is empty |
| `""` | no verdict yet. `Task.__setattr__` (`task_models.py`) clears the verdict whenever a step's status is set to `pending` or `in_progress`. That one rule covers every reset (`retry_from_task`, a resume or restart through `execute_plan`, a pause, crash recovery, an approval denial) and each attempt's start, so a pending or running step never reports an earlier verdict, in memory, in `runs.json` or in the status payload. A step that finished keeps its verdict while it waits for review |

The command comes only from `taskrunner.test_command` in `config.json`: an argv
list, run without a shell (on Windows a `.cmd` or `.bat` program runs through
`cmd.exe`, below) through the same sandboxed, process-group-reaped spawn as
before (`task_executor.run_tests`). Nothing infers a command from the
project, and an in-sandbox agent cannot write one, because `config.json` is a
read-only sandbox leaf (security.md). The gateway and `kirocrew run` pass both
keys to `TaskRunner(test_cmd=..., require_verification=...)` at construction, and
each run entry adopts a changed value with no restart ("Live config" above). Where
the agent sandbox is off, `config.json` is writable by the agent, as it is for every
other setting. A malformed list loads as empty, never trimmed, since dropping one element would run
a different command; a list with an empty-string element is malformed too, and
loads as empty without a warning.

The exit status alone is the verdict. `run_tests` keeps only the tail of a
failing log (2,000 characters, cut by `credential_cut.cut_tail` in a worker thread, so
the kept end holds no part of a credential), so output text never decides it. A runner that exits 0 without
running a test (pytest with every test skipped, for example) therefore reads
`passed`; choose a command that fails on zero tests. A `failed` verdict takes the
existing bounded retry path (`MAX_RETRIES`, loop detection).

`run_tests` returns `None` instead of a success boolean when the command could
not start, the same on every platform. Before the spawn it checks that the work
directory is a directory and, on POSIX, that `argv[0]` resolves the way the child
resolves it: a bare name on the child's `PATH` with the spawn's own resolver
(`sandbox._resolve_spawn_target`), a path from the work directory. On POSIX the
program is exec'd in the child, by the spawn shim or by a sandbox wrapper, so a
missing one would otherwise be only an exit status (the shim's 127) and read
`failed`. On Windows the parent's `CreateProcess` resolves the program and raises
`FileNotFoundError`, which maps to `None` too. It appends only `.exe` to a bare
name, so after that error `windows_programs.windows_batch_argv` looks the name
up with PATHEXT on the gateway's `PATH` and, when it finds an absolute `.cmd` or
`.bat` file (npm's `npm.cmd`, for example), `run_tests` runs again with that
path in place of the name, through the same sandboxed spawn. Windows runs a
batch file through `cmd.exe`, which reads the arguments after it as a terminal
does; they are the operator's own, as in `["cmd", "/c", ...]`. A command that
starts by name is never looked up. An exec that fails in the child
after the check (a script whose `#!` interpreter is missing, for example) still
exits non-zero and reads `failed`.

With `taskrunner.require_verification` off (the default), a `skipped` or
`not_configured` step still passes as before and reports its verdict. With it
on, only `passed` lets a step pass. A step whose verifier did not run fails on
that attempt, without a retry. With tests off or no command, no agent turn can
change that. A command that could not start is a fault in the configured command
or its environment, not in the step's work. A path-style program resolves from
the work directory, so a turn could create it, but the verdict would then come
from a program the agent wrote. `_execute_tasks` fails the run before its first step when no command
will run (an empty command, or `--no-test`). Required mode judges steps as they
run: a step that passed before the key was turned on (stored verdict `""`) is kept
by a resume and is not re-verified.

`runs.json` keeps each step's verdict across a restart, `/api/taskrunner`
returns it in `task_details`, and `format_completion_summary` counts only
`passed` as verified. Pinned by `test/test_taskrunner_verification.py`.

## Notifications

Notifications with a run are prefixed with `[run.name]`, falling back to the spec path stem, via `_notify(title, body, run=run)`. The table lists the main events; it is not exhaustive (approval, denial and context-compression notices also exist). `kirocrew run` (`cli_server._run_task`) prints each line of a notice's title and body, and of a failed or paused run's error, through `terminal_safe.safe_terminal_line`, so text a model wrote there (a step title, question or error) cannot drive the terminal.

| Event | Title | Body |
|-------|-------|------|
| Task started | Task started | Spec name + the folder the run was started for |
| Plan ready | Plan ready | Step list |
| Task passed | Done: Task N/M | Title + bounded result preview |
| Task failed | Error: Task N/M failed | Title + error |
| Step asked the user | Task N needs input | Title + the question + "Edit this step with your answer, then Resume." (Smart notification on: "In Task Runner, add your answer to the task description, save it, then press Resume.") |
| Task completed | Task completed | Steps passed/failed, elapsed, tokens, folder (for a git run, the repository its branch is in: the run's worktree is removed as it ends; a worktree `finalize` keeps for work the branch lacks (§ Git Coordination, Finalize) is named instead, with a `Worktree kept:` line and the branch marked as checked out there), full step list |
| Task error | Error: Task error | Exception message |
| Run stopped before a step | Error: Task failed | The run's error: planning made no step, or the run's folder was off its git branch when a step was to start (`git_coord.mark_step_start`) |
| Stall warning | Warning: Task may be stalled | Minutes since last activity |
| Session reset | Watchdog: cancelling stalled task | Minutes + resetting |
| Process died | Error: Task N: process died | Recovery count; for the death that fails the step, the give-up reason |
| Resumed after a restart | Resumed after a gateway restart | The run continues from its checkpoint |
| Lesson learned | Lesson learned | Rule text (only for a lesson the store kept; one it declined as a copy is logged with its reason, never announced or listed) |
| Replan started | Re-planning (attempt N/2) | Failed step title + error |
| Revised plan | Revised plan | New step count + titles |
| Possible loop | Warning: Possible loop | Same error repeated Nx |
| Token budget | Error: Token budget exceeded | Usage vs budget |
| Passed step not saved | Error: Task not saved | The step is done, the run is paused; see Task snapshot persistence |
| Branch ready | Branch: `name` | Shown in completion summary |

The completion summary's step list and `TASK_PROGRESS.md` mark each step from one
map, `task_reporter.TASK_STATUS_ICONS`: Passed, Failed, Running, Reviewing,
Pending, Skipped, Cancelled. So a step a replan skipped shows Skipped in the
summary, not Failed. The summary uses Failed for a status the map does not
have. `load_checkpoint` reads a passed line led by `Passed` or, in a file
written before the words, by U+2705. Pinned by
`test/test_taskrunner_verification.py`.

### Where a notification lands: the originating conversation

Each place that makes a run (`start_background`, `plan`, the dashboard's
new-from-steps route, and `_load_runs` for a restored run) records the
conversation the run was started FROM in `TaskRunner._run_session_keys`
(task_id → key) through `_register_run_origin`, before it binds the run's
execution and so before any turn runs under the run's keys; `plan` drops it again
when the plan fails. `_register_run_origin` is the only writer
(`test_run_origin_is_registered_at_mint`). `runs.json`
carries it as the run's `origin_session_key`, and `_load_runs` puts it back, so a
run a restart recovered still knows its conversation. `_notify` resolves it from
`run.task_id` and hands it to `task_reporter.notify`, which forwards it to the
sink. It is dropped when the run is pruned or deleted; a notification with no run
attached carries no key. A stored key is only a hint: the sink resolves it at
delivery time, so a conversation that no longer resolves (its tab closed, its
channel binding gone) gets nothing and the bell keeps the notice.

The sink is what decides where a notice goes. Every notice reaches the dashboard
bell. The one notice a run cannot proceed without is an approval request, so the
gateway's `_task_notify` tries the governed cross-surface channel ladder first
(`_deliver_channel_reply`, see [slack-gateway](slack-gateway.md)) and keeps the
owner Slack DM as the fallback, so a Telegram-only operator is told about an
approval their task is waiting on.

The notices that say something happened to the run that the person who started it
from a chat would otherwise never see also reach that conversation
(`dashboard/task_run_notices.py`, chosen in `reaches_origin` by how the title
ends, so a run whose name holds one of these words, behind the `[label]` prefix,
does not route its other notices there): a step's runtime died (`Error: Task N:
process died`, and the watchdog's `Error: Watchdog: ACP process died`), and a gateway
restart interrupted the run (`Run not auto-resumed`, `Resumed after a
gateway restart`). The sink appends the notice,
title then body as the bell shows them, to the open dashboard tab showing the
conversation (`dashboard_slot_key`) as an assistant-role `taskrunner_notice`
system notice row (`dashboard/system_notices.py` and its frontend twin
`website/src/lib/systemNotice.ts`), so no scan reads it as a turn, and sends it to
the channel conversation behind the key through the same governed ladder. A Slack
conversation has no ladder and gets the bell only. The startup restore rebuilds the
open tabs before the adoption sweep runs, so a restart's notices find the tab.

The end of a run, good or bad, is not one of them: no turn of the chat waits for the
run. So the `task_run` reply tells the agent not to promise a message in the
conversation and to name the Task Runner page as the place that shows the end.

`task_reporter.NotifyCallback` is `Union[SessionAwareNotify, LegacyNotify]`, not
one widened signature:

- `SessionAwareNotify` — `(title, body, task_id="", *, session_key="")`;
- `LegacyNotify` — `Callable[[str, str, str], Awaitable[None]]`, the shape of the
  CLI's printer and of three-argument test doubles.

No single signature is satisfied by both, so the union is what keeps mypy
checking the arity of each. `notify()` widens the CALL only when there is a
conversation to carry AND `_accepts_session_key(callback)` confirms the sink
takes the keyword; otherwise it makes the exact three-argument call a
legacy sink is written against. The probe is not paranoia:
`notify()` swallows sink failures at debug level, so an unconditional keyword
handed to a legacy sink would silently stop that sink's notifications with
nothing logged above debug, and a `TypeError` retry cannot tell an arity
mismatch from one raised inside the sink's own body.

## Git Coordination

A task rooted in an existing git repository runs on an isolated branch via
`git_coord.py`; a non-git folder runs in place without initializing a repository:

- **Existing repo**: `git worktree add` creates an isolated working directory; the user's checkout stays untouched. The plan is written before the worktree exists, so its paths name that checkout. The step's Instructions and its review say so (`task_prompt.checkout_note`): work on the same path in the worktree, never change the checkout or run a command in it, and use a file there only when git does not track it. The task's own text is never rewritten, because a file can have to hold the checkout's path (a service file, a config), and that must not become the path of a worktree that is deleted. The note is for the agent and no fence.
- **Long paths on Windows**: the run's git runner (`git_coord._git`: worktree add and remove, a step's add, commit and reset) passes `-c core.longpaths=true`, so a worktree holding a tracked path past 260 characters is added, committed in and removed whatever the user's git config says.
- **Hooks that leave a job running**: the run's git runner (`git_coord._git`, and the repository probe `_probe_git_repo`) reads git's stdout and stderr while git runs, then for `git_coord_output.EXIT_DRAIN_SECS` (5 s) after it exits, and then returns what it read (`git_coord_output.read_until_exit`). A hook whose background job keeps git's output open (`job &` with no redirect, or `nohup job &`, since `nohup` redirects only a terminal) therefore holds a step commit (`post-commit`) or a worktree add (`post-checkout`) at most that long after git exits, and one warning names the command and the work dir. The pipes stay open: their readers go on reading and dropping what the job writes until it closes them, so the job keeps running and never writes to a closed pipe (which would end it with `SIGPIPE`). Such a held read keeps none of the output (it is handed back and the buffers emptied at the deadline), only two descriptors and two reader tasks; it ends with the job, or when the event loop closes. At most `git_coord_output.MAX_HELD_READS` (16) reads are held at once: a read that reaches the deadline while that many are held has its pipes closed instead, so its job's next write to them fails, and the warning says so. The reads already held are left alone. A hook git waits for, such as a `pre-commit` that runs a test suite, is not cut short: no time bound applies while git runs. Each pipe keeps at most `git_coord_output.MAX_KEPT_BYTES` (64 MiB) for the caller: past it the pipe is still read, so git never stops on a full pipe, and what arrives is dropped, counted and named in one warning. A call that runs git for what it does (the step's add and commit, a reset, a revert, a worktree add or remove, `merge-base --is-ancestor`: `git_coord._git_effect`) is decided by git's exit status alone, and its stdout is neither required whole nor decoded strictly: the commit or reset is made by the time git exits, so a step commit that prints more than the cap is still recorded in the run's commit list. A read whose head is enough (the step diff and the state summary, which only feed a prompt, and the worktree's `git status --porcelain`, where only whether it lists anything counts: `_git(..., partial=True)`) gets the head of a longer output; any other read raises rather than act on part of a value. A failed git's error decodes stderr with replacement and says how many bytes of it were dropped, so a hook's non-UTF-8 output or a character cut at the cap or the drain does not hide what git said.
- **Branch and worktree name**: `git_coord._safe_task_name` keeps a task id that is already a valid ref and path component; any other id is rewritten to `[A-Za-z0-9._-]`, cut and given an 8-character hash of the id. The cut is 200 characters. On Windows the cut is 32, and a valid id past 41 characters is rewritten too, so every name stays within 41: Git for Windows refuses a `$GIT_DIR` past 220 characters even with `core.longpaths`, and a worktree's is `<repo>/.git/worktrees/<name>`, which leaves about 160 characters for the repo path.
- **Non-git folder**: `git_enabled` becomes false; no repository, branch, commit, revert, or git-diff review is created.
- **Windows repository at a long path**: at a folder path of `git_coord.WINDOWS_REPO_PATH_LIMIT` (248) characters or more (UTF-16 units, as Win32 counts), Git for Windows answers "not a git repository" for a real repository and, past 259, `CreateProcess` refuses the folder as a working directory (`NotADirectoryError`, WinError 267). When the probe (`git_coord._probe_git_repo`) answers no, the spawn refused the folder or git could not start there (another `OSError`), and the folder exists on Windows at that length (read in the `\\?\` extended-length form, so `LongPathsEnabled=0` does not hide it) and the nearest `.git` in it or above it is a repository (a `.git` folder in place holding git's own `HEAD` (a non-empty file), `objects` and `refs`, checked without git and without opening any of them; a non-empty `.git` file in place, a linked worktree's or submodule's `gitdir:` file, counts without being read and an empty one ends the walk; a `.git` folder in place that is not a repository is walked past as git does, and a link or junction (a Windows name surrogate) is not followed but ends the walk, while a reparse point that holds its own data, such as a cloud-files placeholder, counts as in place), `init_workspace` raises `git_coord.WorkspacePathTooLong`. The spec path makes a folder of that length in that `\\?\` form too (`git_coord.long_path_spelling`), and a shorter one as it is, so with long paths off a long folder reaches the check instead of failing on the folder. Both first-run callers (the plan path and the spec path) let it through, so the run fails before a step with an "Error: Task error" notice that names the path, its length and the limit, even while the gateway stops. While the length check runs where it would refuse (a folder path that long in or under a repository, which `git_coord.is_a_long_repo_path` finds without git, before the spec path plans and in `init_workspace` on both paths), the run holds `Project.progress_kept`, saved with the run before the check starts and cleared once it passes: a refusal, a raise of the check, a cancel, a pause, a stop or a crash there leaves `TASK_PROGRESS.md` as an earlier run wrote it, and nothing that ends the run writes it, neither its driver nor `_settle_stopped_run` when the paused run is cancelled later. A long folder with no repository gets no mark, so a run there writes it as before. A retry clears the mark when it starts. A restart or retry of a run with no worktree checks again before it resets any step, running git only where the folder check would refuse (`git_coord.refuse_a_long_repo_path`), and is refused with that message, or with `Run <id> not found` when the run was deleted while the check ran; one the check stopped (`progress_kept`) is refused before any reset, wherever the repository is now, when it has no steps (told to start the spec again) or when no long repository is at its folder now, as after a move that took the folder or only its contents (told to start a new run from its spec or plan), so `TASK_PROGRESS.md` stays, while any other run with no steps restarts as before; a retry, which runs with no worktree, is also refused where git reads that repository, told to start a new run from its spec or plan, so only a missing git or folder lets it run in place, while a restart that git can read gets its worktree from `init_workspace` (`WorkspacePathTooLong` is a `ValueError`, so the dashboard answers 400), the steps' results kept. None of them ever runs in the user's checkout. A missing `git`, a missing folder, a long folder with no repository above it, a shorter path and every POSIX run keep the answers above.
- **A repository in the runner's own work dir**: with no workspace set, the spec's own `{spec_stem}-{hash}` work dir (or a plan's) that is itself the top of a repository holds one an earlier run's step made (`git init`), not the user's checkout. `run` and `plan` set `Project.owns_task_dir` for the folder they made, never for an old `{spec_stem}` folder a run keeps, which may have been a workspace the user set (persisted, so a resume after a restart reads it too), a workspace given when a plan is executed clears it, and `init_workspace` then runs the run in place, unless that folder is itself a link or junction with git off, as in a non-git folder, so its files stay there instead of in a worktree `finalize` removes. A user's repository the work dir sits inside is isolated as before.
- **Per-step commits (git runs)**: `git add -A && git commit` after each passed step.
- **Revert on failure (git runs)**: `git reset --hard HEAD~1` when review fails, before retry. When a sibling step of the same parallel group committed on top of the rejected step's commit meanwhile, only the rejected step's own commit is taken back (`git revert --no-edit <sha>`), so the sibling's commit stays on the branch. The ledger check, the `HEAD` check and the reset or revert all run under the run's commit lock, so a sibling's commit that waits on it waits out the reset's bounded Windows retry too (at most about half a second plus git time).
- **State summary**: `git log --oneline` + `git diff --stat` is injected when git coordination is active.
- **Review diff**: what the step changed since it began (`git_coord.get_step_diff`, capped at 8000 characters) feeds the independent review session. It is measured from the branch's `HEAD` when the step began (`Task.start_sha`, recorded by `git_coord.mark_step_start`, in memory only) to the step's own commit (`Task.commit_sha`, in memory only), so commits the agent made itself are shown and an earlier step's are not. With no recorded start it is the step's own commit, and with neither it is empty, which fails the review. A non-git run, a step whose commit failed, and a step that provably changed nothing (`git_coord.step_changed_nothing`: `HEAD` is where the step began and the worktree lists no change) use the generic review prompt. Every review of a git step also lists what git ignores in the worktree (`git_coord.ignored_paths`: single files first, at most 20, with the number left out, or the words that the list could not be read), because it is deleted with it. The reviewer rejects a step whose requested file is only there, and the `resume_hint` says to `git add -f` it.
- **A passed step's work is kept**: a git run's steps run one at a time (see Parallel Execution), so a commit, its review and its reset concern one step. Two cases remain, and neither loses passed work: a rejected commit that also holds an earlier step's files (a passed step's own commit had failed, `Task.commit_failed`, saved with the run, or an error had named the run's folder as the place of work that no commit took, `Project.keep_worktree`, and the user retried from a later step; `Task.commit_carries_passed_work`) is not taken back, and the `resume_hint` says so; a rejected step's re-run passes its second review only on a clear verdict that the task is done. That review fails closed like the first, keeps a `resume_hint` when it does not pass (a new one when the re-run's commit stays), and does not re-run the step again.
- **A worktree off the run's branch**: `git symbolic-ref --quiet HEAD` has to name the run's branch (`git_coord.on_run_branch`); a detached, other or unreadable `HEAD` does not. It is asked live: before a step starts (`mark_step_start`: the run fails, the step stays pending, and `_execute_single_task` sends `Error: Task failed` with that error), before each commit and each reset (`left_run_branch`: the step and the run fail, and nothing is committed or reset there), and before the worktree is removed (`finalize`: it is kept, and `run.error` names it, whatever ended the run). The first two begin `run.error` with what to do (restart the run, which runs every task again), then name the step by its title, the branch and the folder. Each time an error names the folder, `Project.keep_worktree` is set, and `finalize` keeps the folder on that mark as well: one git call that failed must not cost the work when git answers again a moment later. The mark never removes anything. It is saved with the run, because a retry after a restart ends with `finalize` too. While the gateway stops, neither check fails the run: it stays `running` and the restart runs the step (`begin_shutdown`). So a step that runs `git checkout -b` in the run's folder ends the run, and the step prompt tells the agent to stay on the run's branch. A retry or resume leaves that folder, its `HEAD` and its registration alone and adds a new worktree at another path. When git cannot add it, `run.error` says so and, when the branch is checked out in another folder, names that folder; the log says the same. git's own text is in neither, because a checkout filter or a hook can print a secret there.
- **Known limits**: a revert that fails is aborted and logged and the ledger stays as it was, as with a failed reset, so the retry runs on top of the rejected attempt. A failed step's uncommitted edits stay in the worktree, and the next step's commit takes them.
- **Finalize**: an owned worktree is cleaned up when the run exits, a retried run included (`retry_from_task` finalizes and asks for history consolidation as `execute_plan` does, once its worktree is vouched for), except when a gateway stop cut the run short (§ Crash Recovery): that worktree is kept for the resume. A worktree that holds a passed step's uncommitted work is kept too (`git_coord.keeps_worktree`, which the completion notice asks as well): a step whose commit failed (a `pre-commit` hook that exits non-zero, for one) while `git status --porcelain --untracked-files=all` in the worktree listed a change (a new file counts whatever the repository's `status.showUntrackedFiles` says) carries `Task.uncommitted_work` (set by `commit_step`; a status that cannot be read counts as a change), and that step passed. The run's next commit that succeeds or finds nothing to commit clears the mark on every step, since `git add -A` stages every change git does not ignore, with one exception: a folder that is a git repository with a commit of its own (a step's `git init` and commit, or a clone) is staged as a gitlink (mode 160000), a pointer to that commit, and its files reach no commit. So after each such commit `commit_step` lists the gitlinks in `HEAD` (`git ls-tree -r -d`, which reads folders, not files), and while the folder of one of them holds anything (the branch holds none of a nested repository's files, edits or history), it marks that step and every passed step, and keeps the mark of a step already marked (one still in review when a parallel step commits) (`git_coord_nested.holds_a_nested_repo_pointer`; a tree or folder that cannot be read counts as holding files, and so does a link or junction on the way to one, which is never followed). A gitlink whose folder is empty, as `git worktree add` leaves a submodule, is a bare pointer and keeps nothing; a checked-out submodule keeps the worktree even when clean, since telling it from an edited one means running git in it, whose own config can run commands. The mark is kept through a pause, a cancel and a failed step as well as at the end, since every one of those ends in `finalize`, and the resume or retry then works in the kept worktree. A rejected step's nested repository is not taken back: `revert_step` drops its pointer and the folder stays in the worktree, where the step's retry finds it. A run's commits are made one at a time (a lock per worktree), so that commit staged after every marked step's files existed. A worktree that is not on the run's branch is kept as well. Nothing else keeps a worktree: a step that is not passed when the run ends (failed, or paused on an ask, also after one of its own commits failed) leaves its edits to go with it, and so does a file git ignores, except a git repository in an ignored folder: `git add -A` stages nothing there, not even a gitlink, so the same check also walks the ignored paths `git ls-files --others --ignored --exclude-standard --directory` lists, off the event loop and never through a link or junction (a link's target is outside the worktree and stays), and a repository under one marks the steps as a gitlink's folder does (`git_coord_nested._holds_an_ignored_repo`; a list or folder that cannot be read counts). A repository counts as git recognises one: a `.git` entry (folder, file or link), its name matched in any case since a case-folding volume opens `.GIT` as `.git`, or a bare layout (a `HEAD` file beside `objects` and `refs` folders, as `git clone --bare` or `--mirror` makes, matched in any case; git lists a folder that keeps one tracked file entry by entry, so the folder each listed path sits in is checked for one too). Every such repository counts, a clean clone of a dependency a build or an installer fetched (CMake `_deps`, `pip install -e git+...` under `.venv/src`) too: telling it from one holding a step's commits, staged or edited files means running git in it, whose own config can run commands. That costs a kept worktree on such runs, never data. A removal git refuses (on Windows, a file another process holds open in the worktree; a locked worktree anywhere) leaves the folder on disk and logs one warning with the run id and git's first error line; the run ends as it would have.
- **Review chat**: once the worktree is gone (`git_coord.workspace_is_valid` fails), the review `POST /api/taskrunner/{task_id}/to-chat` opens names the repository and the run's branch instead, says the branch is not checked out there, and tells the agent to work in a separate worktree of it and remove that worktree when done, so a retry can add the run's own again. A worktree still in place (one kept by `git_coord.keeps_worktree`, or by a gateway stop) is named as before.
- **Resume recovery**: a retry — and a restart of a run that already had a
  worktree — validates the saved worktree's path, repository,
  and branch before dispatching more steps. A lost worktree is recreated from
  its original repository and existing task branch only when a surviving Git
  pointer positively identifies the stale checkout; an arbitrary replacement
  directory is left untouched and the retry fails closed. The identified
  checkout is renamed aside before it is deleted, so the delete can only ever
  destroy the tree that was validated -- never whatever happens to occupy the
  path afterwards. Ownership is proved a second time against the renamed tree,
  because the first proof and the rename are separate moments: anything that
  arrived in between is put back and the retry fails closed. A set-aside tree
  that cannot be deleted is logged and left on disk beside the recreated
  worktree rather than failing the retry.

Git discovery or first-run worktree initialization failure is non-fatal — the
task continues without git coordination, except `WorkspacePathTooLong` (above), which fails the run. A resumed run (retry or restart of a run
that already had a worktree) whose worktree is lost and cannot be recreated
fails closed instead of continuing without git isolation. This governs
`fresh=True` restarts too: `fresh` resets task results, not git identity, so a
fresh restart of a run that already owns a task branch resumes that branch
under the same validate-or-fail-closed contract rather than minting a new
worktree — recovery keeps every prior step commit reachable, and a run whose
branch is truly gone fails closed; the escape is planning the task again from
scratch. A restart is also refused while the previous run's background task is
still finishing, because the terminal status is persisted before the old
finalizer removes the worktree.

## Cycle Detection

`task_executor.execute_task()` tracks consecutive identical errors:

- 2nd identical error → ⚠️ warning notification
- 3rd identical error → step FAILED with "Loop detected" message
- Different error resets the counter
- `AcpProcessDied` (process crash) does NOT count — crashes don't pollute the error tracker
- A turn error that says the harness needs a new sign-in
  (`llm_helpers.acp_error_needs_sign_in`, typed tags only) never reaches the
  counter: the step fails on that attempt with the sign-in message, and so does
  the run, so `_try_replan` plans no turn on the same harness. With or without a
  task queue. Pinned by `test/test_task_signed_out_fails_fast.py`.

Applies to both exception errors and test failure outputs.

Identity is `_error_fingerprint`, not raw string equality. A fingerprint is the
`FAILED` / `ERROR` summary lines when the text is a test run (the `run_tests`
tail truncation makes the head of the output the unstable part), otherwise the
first `_ERROR_FINGERPRINT_LINES` lines. Only genuinely volatile forms are
masked -- hex addresses, durations, `port N` / `pid N`, and timestamps -- and
whitespace is collapsed.

Bare digit runs are identity and are never masked. `error variant 1` and
`error variant 2` are successive cases of the same parametrized run, and
`assert 3 == 0` and `assert 1 == 0` are different assertions; collapsing them
would report a steadily-advancing agent as a loop and overwrite the real error
with "Loop detected" on the third attempt. Pinned by
`test/test_task_error_fingerprint.py::TestErrorFingerprint` and by
`test/test_scenarios_v2_logic.py::TestScenarioCycleDetection::test_different_errors_no_cycle`.

Bracketed pytest parametrize ids (`test_x[1s]`, `test_x[30m]`) are identity, not
noise, and are left unmasked so a volatile pattern cannot collapse the
successive cases of a `pytest -x` run that steps through time-unit ids. Only a
`[...]` ATTACHED to an identifier is a node id; one masking pass
(`_FINGERPRINT_MASK_RE`) alternates the node-id span against the volatile
patterns and returns a matched node-id span verbatim while masking every other
match. A bracketed log prefix that stands on its own (`[2026-09-29T05:00:00Z]
...`, `[pid 9912]`, `[120ms]`) is NOT a node id, so its volatile contents are
still masked and an error whose only moving part is such a prefix still compares
equal across retries.

Test-run identity is the pytest short-summary (`FAILED` / `ERROR`) lines PLUS
each failure's location -- the `E` assertion lines and the
`<path>:<line>: <ExcType>` traceback lines, all of which `run_tests` keeps in
the tail. The location is folded in because on a non-tty pytest truncates each
short-summary line after ` - ` to the terminal width: without the location, a
test that the agent is converging on -- it fixes one assertion and the same test
then fails at the next -- would share one truncated summary line across attempts
and be mis-read as a loop. A different failing line or assertion now yields a
different fingerprint, while a genuinely stuck test (same location, same
assertion, only a volatile value moving) still collapses to one.

Fingerprints are comparison-only; `task.error` always keeps the raw text.

## Step Prompt Context

`task_prompt.build_task_prompt()` assembles context for each step (async):

1. **Role prompt** — autonomous execution agent identity + git branch awareness
2. **Git context** (git runs) — `git_coord.get_state_summary()` (log + diff stat)
3. **Working memory** (whenever non-empty, git or not) — `run.memory.summary()`
4. **Full Execution Plan (follow strictly)** — every task by group, passed ones
   marked done and the current one marked, with dependencies and a short description;
   a step a revised plan replaced (`superseded`) is left out
5. **Original Context** (`run.original_input`) or else **Original Spec**
   (`run.spec_content`), first 2000 characters
6. **Current Task (N/M)** — title and description
7. **Previous Attempt Failed** (attempt > 1 with an error) — the previous error
   (a process death or a dependency wait re-runs the same attempt, so the re-run
   keeps the error that attempt started with; a death adds its own line, quoting
   only the re-run attempt's own partial output)
8. **Resume (do not restart)** (whenever `resume_hint` is set, at any attempt) —
   the instruction to inspect current repository and session state first
9. **Instructions** — the closing rules, git or non-git variant (git: stay on the run's
   branch in the run's folder)

`resume_hint` is set when a step's `AcpProcessDied` may have left its prompt
run: the death carries `ambiguous_delivery` (a stdin stall the live child may
still read past), or the attempt had already produced output or a tool call. A
mid-stream compaction after output sets it too, since it can end in a session
reset that restates the step. A review rejection sets it for the step's re-run, with the review's issue in it
(`task_review_verdict.rejected_step_hint`). When no commit was undone (none was there, or the
revert conflicted), it says that what the step did, inside or outside the work folder, is
still there and must not be done twice. When the commit was undone, it says that the file
changes in it are gone and the whole task must be done, starting from what is there: the re-run goes on in the same chat,
which still says the files were written, and an agent that is told only the issue corrects
that and leaves the rest of the step out. A verbatim retry would run its tools again, and the death keeps the attempt
number, so the hint cannot ride on the attempt > 1 guard. It is cleared ONLY
when the step passes, and a death does not replace a review's hint. It survives an
`[OPTIONS:]` question, a failed test, every give-up, a Resume or
retry of the failed run (which restarts the step at attempt 1 in the same work
dir), and the automatic replan, whose prompt is told the failed step may
already have run. Keeping it costs one inspection; dropping it risks repeated
side effects.

## Self-Review

Review by the run's own agent in a separate session (`taskrunner:{task_id}:review`). No second agent or model takes part, and the step's prompt says so (`build_task_prompt`):

- Step set to `REVIEWING` status before review starts (visible in UI as 🔍)
- Only set to `PASSED` after review succeeds
- Reads the step's actual diff (`git_coord.get_step_diff`, first 8000 characters) as the proof of the work, not the LLM's self-report
- Reads the end of the step's own result too (`task_review_verdict._own_report`, redacted, last 4000 characters), with and without a diff, and only against the step: when it says that the step was not done, or that a command, test or check which has to succeed failed and was not put right, the reviewer answers false. That also holds when the step was told to report such a failure, and planned steps often are: only the review can mark it failed. A failure does not count when finding or reporting failures is the whole purpose of the task. So a step whose own result says it failed is not shown as Done, also with no test command; without one, `verification` stays `not_configured` (see Test verification)
- Reads the reviewer's verdict, not JSON its reply quotes from the diff: in a reply with prose around its JSON the first object with a falsy `ok` and an `issue` decides wherever it stands; with none, the first object shaped like the asked-for answer (a boolean `ok`, at most an `issue`); with none, and no boolean `ok` in the reply's first object, the first object whose `ok` cannot be read (below); a reply with none of these, and a pure-JSON reply, read their first object as before. So in a reply that carries a verdict, a quoted config line or API response like `{"ok": false, "error": ...}` does not decide the step, and a quoted `{"ok": true}` does not outrank a rejection that names its issue; a quoted bare `{"ok": false}` before an approval, or a quoted `{"ok": false, "issue": ...}` anywhere, rejects the step (one re-run)
- Reads an `ok` sent as the text `true` or `false`, in any case and trimmed, as exactly that boolean, before the rules above apply (`llm_helpers.read_llm_flag`), so a reply decides the same way in either form. A null, zero or empty `ok` is a rejection. Any other `ok` is no verdict: the step fails as unverified (below), with the reply's `issue` in the error
- Redacts the reviewer's `issue` (`platform.redact_via_context`, so a companion's credential policy applies) before it reaches `task.error`, the log or the run's blockers, because it can quote a secret from the diff
- Separate session = no bias from having written the code
- The generic review prompt (`task_review_verdict.no_diff_review_prompt`) is used only for a non-git run, or for a git step whose commit failed or that provably changed nothing (one that only reads, or only runs a command). It carries the step's description and says that a step which only runs a command, or acts outside the work folder, can leave no file and is not rejected for that
- A review that ends on a throttle or another transient backend error is asked again on a fresh session, up to `TRANSIENT_RETRIES` times on the same waits as an interactive turn (`task_model_retry.retried_when_throttled`), with `stream_and_collect`'s own retry off so that the two do not multiply; only the last try's error counts below
- **Fails closed.** A review that raises (one whose turn was cut at `max_tokens` or `max_turn_requests` included; its usage row is still written), a verdict whose `ok` cannot be read, no verdict at all on a step that changed nothing, on a re-run, or while git ignores something in the worktree or that cannot be read, or a git run whose step has no diff to show (unless its commit failed or it provably changed nothing), sets `task.error` to start with `_REVIEW_UNVERIFIED` and FAILS the step: no revert and no re-run, because a re-run would repeat any push or CR the step made and pass without a review
- Only a rejection (`{"ok": false}`, or an `ok` read as one) → revert commit → set `resume_hint`, which says whether the change was undone (see Step Prompt Context) → re-run the step once → re-commit on success → review again, because changed files do not show that the re-run succeeded. That review always needs a clear verdict (`need_verdict`), and it is told when git refused the re-run's commit (`commit_failed`), so it looks at the files instead of a diff; a re-run that fails sends the usual `Error: Task N/M failed` notice and failure lesson
- A step whose declared status file fails it never reaches the review (see Declared step status)

## Tool Approval

`task_executor.execute_task()` hands every permission request of a step turn to
`tool_permission.settle` with the step's ladder (`_step_permission_policy`, rebuilt
when a mode switch changes whose spec hooks gate the turn). In order:

1. The Hooks page's PreToolUse hooks, with the agent spec's own on a backend that never receives them, run first and fail closed: a deny, a hook with no verdict, or hooks that cannot be read block the call (`metadata.reason=spec_hook_deny`). Then the hook rules: a deny remains a denial, and an explicit hook auto-approval remains eligible. A hook auto-approval for a **shell** command is honoured only after `name_grant.refusal_for_event(event)` confirms each program name in the command still resolves to the program it appears to name; a refusal downgrades to the run's trust grant, then the interactive prompt (or the headless deny-by-default), and is audited as `outcome=auto_approve_declined` with `reason=name_grant`.
2. The run's own trust grant (below).
3. The mid-stream context check, which runs even for a request a hook or the run's trust already granted: past `_MID_STREAM_COMPACT_PCT` the request is rejected bare and the turn re-run after compaction.
4. When nothing grants the request, `on_tool_approval` decides it if the runner has a callback. The step does not wait its card out: it goes on after 30 s with the card open for 2 h (`_late_approvals_of`, `_CARD_SECS`), waits for the open cards when its turn has ended, and is told each answer as a further prompt of the same turn, whose text goes under `LateApprovals.heading`, by the sub-agent's rules ([subagent](subagent.md), *A card outlives its turn's wait*). The end of the attempt closes its cards; pinned by `test_late_approvals_unattended.py`. Without a callback the headless path rejects the tool with `headless_no_authorization`.

A mid-step agent switch (`EVENT_AGENT_SWITCHED`) rebuilds the ladder for the new agent's spec hooks and calls `spec_hooks.refuse_stale_switch`: when the switched-to agent auto-approves a capability a PreToolUse hook covers, those calls would never reach the permission request, so the turn is cancelled (`StaleProjectionError`) and the next claim resets the stale session.

The run's planning (`task_planner.decompose`), self-review (`task_executor.self_review`) and lesson (`run_reporting._call_llm_for_lesson`) turns have no step ladder. Each asks its session's `channel_spec_hooks.SessionSpecGate` first on every permission request, so on a backend that never receives the spec's hooks the agent's own PreToolUse hooks refuse a call before the turn's other checks and its approval, through an empty store (a Hooks-page hook does not refuse there). The planning turn writes the step's refusal row (`outcome=rejected`, `metadata.reason=spec_hook_deny`) and steers the deny notice; the review and lesson turns refuse through `stream_and_collect`'s `spec_hooks` (`outcome=denied`, the hook's reason in `error`, `mechanism=spec_hook`, or `spec_hook_refused` when a policy refused to run the hook). A lesson turn with no runtime key runs on the background session's own agent, so that agent's spec is the one asked.

The SEL row is written before any wire I/O for a refusal, and a refusal row that cannot be written is raised before the wire rather than delivered unaudited, as is an exception from the interactive handler; an approval is audited after the wire answered (`approved`, or `rejected_transport_floor` when the transport floor turned it into a rejection). A HOST refusal steers the in-band deny notice before the reject; the interactive handler's no and the compaction reject stay bare. The ladder's stages, the shared adapters and this surface's SEL rows (`TaskrunnerRows`) live in `tool_permission.py`; what reads or moves the run's own state (its trust grant `_RunTrust`, its log lines, the watchdog's activity stamp) stays in `task_executor.py`.

**Person-only directives are refused out loud.** A task runner turn is not a
person's, and no session applier reads its stream, so each turn observes
it with `person_only_directive_refuser` (`dashboard/session_directive_apply.py`,
the observer the cron turn, workflow steps, app turns and completion turns use) on
that turn's own key: each completed call to a directive in
`USER_ORIGIN_DIRECTIVES` (`directive_origin.py`) is refused with
`refuse_user_origin_directive` (its wording, and a SEL `denied` row). On the step
turn (`execute_task`) the refusals of every attempt lead `task.result`. The
self-review, decomposition and lesson turns are JSON turns, so their text is left
for the parse and the refusal lives only in its SEL row, as on a workflow
`schema=` step. Nothing is applied.

### Per-run auto-approve (trust) toggle

`Project.auto_approve` is a per-run trust-intent flag (default `False`); the live authorization is the scoped `SafetyOverride` grant described below. The intent is opt-in
at execute time via the dashboard (`auto_approve` in the execute/start request
body) and threaded through `execute_plan()`, `run()`, and `start_background()`.

- **Default off** → current interactive behavior (tool permission requests
  prompt via `on_tool_approval`, or deny-by-default when headless).
- **On** → the run's tool permission requests are auto-approved WITHOUT the
  interactive prompt, and the SEL tool-invocation audit records the approval
  with reason `run_auto_approve` (vs `hook_auto_approve` for an explicit hook
  trust).

Two guardrails remain intact for a trusted run:

- **Hook deny-lists / sensitive-path blocks** are evaluated BEFORE the
  auto-approve check, so a `TOOL_DENY` still rejects the tool.
- **`force_approval`** is a separate task-level path at the top of `execute_single_task()` and fails closed when no approval handler exists. **`requires_approval`** only prompts when that handler exists; without it, the task continues after a warning.

The mid-stream context-overflow check still runs before final approval.

### Provenance gate & fail-closed audit (`_gate_auto_approve`)

Both dashboard launch handlers (`POST /api/taskrunner` and
`POST /api/taskrunner/{task_id}/execute`) route the requested `auto_approve`
through the shared async `_gate_auto_approve()` provenance gate before honoring
it. Per-run trust is a human-at-the-dashboard decision, so a grant is honored
ONLY for a dashboard-context request (`request["app"] == ""`); an app/proxy
caller cannot mint trust even while claiming `source: "dashboard"`.

The grant decision is **SEL-audited fail-closed**. The audit is written
`critical=True` (a synchronous, raise-on-failure write) but **offloaded via
`asyncio.to_thread`** so the synchronous flush does not block the gateway event
loop while the `await` still surfaces a write failure. The write is contained in
the gate itself (not per-endpoint), so if the grant cannot be persisted to the
SEL trail it is **downgraded to denied** — an un-auditable grant is never
honored — and no unsanitized exception escapes as an HTTP 500 (CWE-755). This
invariant holds for every current and future launch caller.

Hardening measures scope the trust tightly. It is not the global `SafetyOverride`
singleton (which would leak trust to every session), but the authoritative grant
IS held by `SafetyOverride` — as a **task-scoped grant** — so per-run trust is
audited and expires through the same primitive the `backend-security-controls`
rule mandates, with no independent approval state living on the run:

- **SafetyOverride scoped grant (audited, TTL-bounded, slide-renewed)** — enabling `auto_approve` calls `safety_override().activate_scoped("taskrunner:{task_id}:autoapprove", source="dashboard")`, which fail-closed audits the activation to the SEL before committing and stamps the dashboard-window TTL. `is_scope_active(scope)` authorizes every approval; when the grant lapses or is absent after restart, the run intent is revoked and the tool falls through to interactive approval or denial. Each auto-approved tool call slides the grant within its hard ceiling, so an idle run lapses. `scope_remaining_secs()` feeds `build_status`; `Project.auto_approve` is only persisted UI intent, while `TaskRunner._grant_run_trust(run, enabled)` owns both intent and grant so they cannot diverge, and `_release_run_runtime()` revokes the grant at teardown. `activate_scoped` can refuse — an `approval_modes` deny of `yolo`, or an SEL audit write that fails — and `run.auto_approve` is set from the activation result, so a requested trust grant can end with the flag off.
- **Deny-by-default parsing** — the API reads `auto_approve` as `body.get(...)
  is True`, so only a literal JSON `true` enables trust; truthy non-booleans
  (`"false"`, `"0"`, `[]`, `{}`) do NOT.
- **Provenance gated at the boundary (label-based, shared by every launch endpoint)**
  — a single `_gate_auto_approve()` helper is applied by BOTH `api_taskrunner_start`
  AND `api_taskrunner_execute_plan` (and any future launch surface), so the gate can't
  drift between routes. It honors `auto_approve` only when the request is not
  app/proxy-embedded (`request["app"] == ""`, set by `token_auth_middleware` for the
  dashboard itself) — blocking an embedded app/proxy from minting trust even while
  claiming `source: "dashboard"` — and, on `start` (which carries a source claim),
  only when the caller EXPLICITLY declared `source == "dashboard"` (checked on the raw
  claimed value, so an omitted/unknown source cannot inherit trust via coercion). The
  decision is SEL-audited (`auto_approve_grant` with endpoint + claimed-vs-resolved
  source + `request["app"]`). Residual: a raw token-holder is indistinguishable from
  the dashboard UI (the gateway's trust model is "token == user"), so this remains a
  declared-label gate; a sub-principal auth model would be a platform-level follow-up.
- **Reset on crash-recovery + affirmative re-grant on resume** — a run recovered from
  an active state (`running`/`pausing`/`cancelling`) on gateway restart has
  `auto_approve` forced `False` and its scoped grant deactivated in `_load_runs()`;
  and because a grant is torn down at run teardown, the dashboard toggle re-syncs from
  the *live* grant (`auto_approve_remaining_secs > 0`), not stale persisted intent —
  so resuming a paused/planned run shows the toggle UNCHECKED and requires an
  affirmative re-grant rather than a click on a pre-checked box.

### Scope limitation (cron / MCP unattended runs)

Per-run trust is reachable only through the dashboard launch endpoints' `_gate_auto_approve()` check. `cli_server.py` does not request it when it constructs the standalone runner, so `kirocrew run TASK.md` cannot turn on run-scoped tool approval. With no `on_tool_approval` callback, the step's permission ladder rejects every tool request that lacks explicit hook approval; `test_taskrunner_autoapprove.py::test_headless_no_authorization_rejects` pins this fail-closed posture. A step that had any call refused on that rung, in any attempt, fails at the end of its first completed turn and fails its run, unless that turn ends with an `[OPTIONS:]` ask, which pauses the run as before (`task_unattended.fail_on_unattended_refusals`), like a declared status-file failure: it is not retried or re-planned around, because the run's authorization is fixed and another turn would be refused alike. The error names how many calls were refused and the `hooks.auto_approve_tools` remedy, so `kirocrew run` exits 1 instead of reporting the step passed. Pinned by `test_taskrunner_autoapprove.py::test_headless_refused_call_fails_the_step_and_its_run` and `::test_a_refusal_in_an_abandoned_attempt_still_fails_the_step`.

This tool-authorization default does not convert `requires_approval` into an unattended task gate: `execute_single_task()` continues a `requires_approval` task when no `on_approval` callback exists. A spec that needs an attended task boundary uses `force_approval`; the standalone CLI then stops as failed rather than proceeding.

## Watchdog

Activity-aware stall detection. Tracks `run.last_task_time` which is bumped on:
- Every text chunk during LLM streaming
- Every tool approval (auto or interactive)
- Step/approval gate entry
- AcpProcessDied recovery

Only fires when there is truly ZERO activity for the stall period. A run with a step that waits
for a person's answer to an open card after its turn is skipped (`_approval_waiting` on the run,
a count, since parallel steps share the run), and its idle time starts again at the answer.

- Sustained inactivity first emits a warning notification, then resets the session and enters `AcpProcessDied` recovery.
- Resets the current step session: `taskrunner:{task_id}:task{current_task}`
- Stall flag cleared on recovery (can fire again if retry also stalls)
- `last_task_time` reset after recovery (fresh window for retry)
- Watchdog cancelled in `finally` block when task finishes
- **Cannot delete or cancel a task** — only resets ACP session

## Session Management

- Each step: `taskrunner:{task_id}:task{N}` — fresh session per step, reset after completion (owned by `task_executor.py`)
- Decomposition: `taskrunner:{task_id}:decompose` (throwaway, reset in finally) (owned by `task_planner.py`)
  - Returns `{"steps": [...]}` (or `{"tasks": [...]}`) or a bare JSON array of steps
- Self-review: `taskrunner:{task_id}:review` (separate session, reset in finally) (owned by `task_executor.py`)
- Context compaction between steps routes through `SessionManager.compact_if_needed(key)`, preserving the gateway's deduplication, cooldown, turn-semaphore exclusion, and skills reinjection. A `"busy"` decline is retried later with no direct `provider.compact()` fallback. Its shared post-check uses the attempt's immediate effect verdict (`_POST_COMPACT_RESET_PCT`) and awaits a reset before the next step cold-starts; deferred readings only damp later growth, while the mid-stream overflow guard covers the interim.
- The mid-stream overflow handler compacts in place and resets the session if that does not complete. On a backend of `ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION` (Strands) it also resets when the compaction completes and leaves the reading at or over `_MID_STREAM_COMPACT_PCT` (`session_compaction_kept_session.task_compaction_outcome`): a compaction that reports no size leaves the reading where it was, the next tool call would tear the step down again, and the handler's last try would fail a task that went on when Strands was reset there. On a backend `messaging.commands.compact_unsupported_backend(client)` names, it skips the `/compact` call and its wait and resets the session straight away, since the wait could only time out. The `/compact` prompt turn is bounded by `messaging.commands.start_compaction` (`COMPACT_PROMPT_TIMEOUT_SECS`), as on the chat channels; a turn that outlives it resets the session like a failed compaction.

Every step gets `is_new=True` on its first message, which triggers full `ContextBuilder` injection: user preferences, active projects, recent history, semantic memory, lessons, episodic memory queried by the step prompt, and triggered skills. The budget matches a normal chat session.

## Dynamic Refine

The Compose mode's **Refine into Spec** action uses a single-shot LLM call to rewrite the user's rough
natural language input into a structured task specification. No tools, no file
reading, no clarifying questions — just a fast spec rewrite.

1. User describes task in natural language
2. LLM rewrites it into a structured spec (Goal / Requirements / Acceptance Criteria)
3. Spec appears in the editable textarea — the user can edit it, then start it with the ordinary Run control

**No tools allowed during refine** — all tool calls are rejected. The refiner's
only job is to produce a better-written spec from the user's input.

**WS events**: `refine` type with `{status, text, error}` fields. A refine whose turn the
backend never finished (stop reason `timeout` or `stale_recover`) or cut at a limit
(`max_tokens` or `max_turn_requests`) ends with status `error`
and an error that names the stop reason, with the partial text still sent beside it, so it
cannot pass for a finished spec. However the turn ends, the final `refine` event and the GET
status carry the text without kiro-cli's complete `[STEERING steer-…]` acks
(`messaging.driver.strip_steering_markers`): the line acknowledges the deny's steer and is
not the spec. A line that only quotes a directive tool's marker is dropped the same way
(`session_directive.strip_quoted_markers`): the refine turn runs the default spec, which
pre-grants the directive tools, so they run without a permission request.

## Dashboard UI (Projects Page)

The page uses a left run rail plus a detail/compose area. The rail defaults to
260px, is resizable from 220–460px, and can collapse to a 48px strip.

- **Run rail**: always present; compact run cards show status, name, progress, live auto-approve state, and cancel/delete controls. The top action starts a new task. Runs are listed newest first by `started_at`, sorted on the client (`listedRuns` in `website/src/pages/ProjectsPage.tsx`); the API keeps the registry's insertion order. Equal stamps put the later-inserted run first. A run is stamped when it starts, when a plan is executed, and on Restart (`retry_from_task`), so a restarted run moves to the top. A plan that has not run yet has `started_at` 0 and sits at the bottom.
- **Compose area** (no run selected): **Compose**, **From Spec**, and **From YAML** modes share `AgentSelector` and an optional workspace override.
- **Compose mode**: task text, **Refine into Spec**, **Plan**, per-run auto-approve, and **Run** controls; planning has a cancellable `PlanningBanner`.
- **From Spec / From YAML**: editable text plus file upload, **Run**, and **Plan**. YAML mode states that a workflow-shaped document bypasses the LLM decomposer.
- **Project detail** (`ProjectDetailPage`): Idea/Tasks tab bar. A failed run shows its `error` under the bar: a run can fail with no failed step to read a reason from.
  - **Idea tab**: read-only spec content + **Edit in Chat**.
  - **Tasks tab**: DAG/Phased view toggle with `DagView` and `PhasedView`.
    Typed task edits (`pendingEdits`) stay unsaved until Save, so opening another run or New task from the rail, a run's Chat or Edit in Chat, an in-app route change or a reload asks first through the shared confirm dialog; Discard drops the edits.
- **Run actions**: planned runs offer Execute/Chat/Discard; running runs offer Pause/Cancel; paused runs offer Resume; terminal runs offer the applicable Chat/Restart/Schedule actions. Chat opens the chat `POST /api/taskrunner/{task_id}/to-chat` creates for the run instead of staging an auto-send into a new session.
- **Updates**: `push_refresh("taskrunner")` on notifications plus 3s polling.

### Task snapshot persistence

`runs.json` is the ordinary JSON list of retained task records, including each
run's captured `execution_context`, input, results and diagnostic state, and the
conversation it was started from (`origin_session_key`, see Notifications). Each
task entry carries its `resume_hint` (see Step Prompt Context) and its declared
`status_file` (see Declared step status), restored on load so they survive a
gateway restart; the `/api/taskrunner` status payload does not expose them. Each
task entry also carries its `verification` verdict (see Test verification), which
the status payload does return, and its `created_at`, `started_at` and
`finished_at` step times (a row written before them loads as never stamped). There is
no private sidecar, hidden directory or separate public projection. Incognito and
Temporary runs are omitted according to their captured mode; cron runs are also
excluded from this registry. The registry is saved as soon as each step passes
(`_save_passed_step`, before the Done notice, the queue row and the workflow view say so), in a parallel group and in a revised plan too, so a crash
while another step runs does not carry the passed one out again. When that save fails, the step stays passed in memory but is not
announced, the run is paused with an error that says so, and no further step starts. Resume
goes on after that step; a restart before any later save works still runs it again. A run
the registry never holds (`is_saved_run`) has nothing to save there and is not paused. Restored records reuse their captured identity,
rather than reconstructing membership from a task name or the current selection.

The event loop snapshots its owned registry; a worker writes it with
`atomic_write(..., fsync=True)`. A sequence number and write lock prevent a delayed
older worker from overwriting a newer successful snapshot. An older worker behind
a newer failed attempt raises instead of claiming success. Write failures raise a
sanitized `TaskSnapshotError`; a later successful snapshot can retry the operation.
Async persistence drains its owned worker before propagating cancellation,
including repeated cancellation. Admission, edits, deletion and completion await
acknowledged writes. The synchronous compatibility helper alone is best-effort.

Admission failures roll back their in-memory registration; failed deletion
restores the entry so another delete can retry. Retry resolves its bound history
before resetting results and reserves the canonical run ID against concurrent
starts. A failed write or cancellation restores task fields and run state in
place; the selected agent changes only after acknowledgment. Handoff follows
without another await, and the reservation is released on failure or handoff.
Terminal-write failures still stop watchdogs and release background bookkeeping,
but do not publish a successful workflow terminal or remove its recovery worktree.
A failed completion write cannot send a completed notification. Done observers
retrieve finalization exceptions and log their type; awaiters still receive the
original exception, and cancellation is not logged as failure.

Restore reads this same registry. Unreadable storage leaves the file untouched
and fences subsequent snapshot writes until restart after recovery. Invalid JSON
is preserved as `.corrupt` (the rename is retried through the Windows sharing window
off the event loop). When the rename still fails, the file stays in place and
subsequent snapshot writes are fenced until restart, so the corrupt bytes are never
overwritten, and the log claims a sidecar only after the rename succeeded. An invalid snapshot shape or
malformed execution context refuses restore and fences writes; it is not hydrated
through a hidden row or downgraded to Global memory. An obsolete
`{"task_id": ..., "private_payload": true}` reference, which 0.7.0-insider.1 to .5
wrote for a member task whose payload lived in the hidden
`memory_stores/.task-runs/` sidecar, refuses the row, never the runner: a row of
exactly that shape is never hydrated or run and is left out of the restored runs;
the other rows restore, and one warning names the left-out task ids and says their
payloads were not read, so those tasks cannot resume and must be re-created. Restore
writes nothing for them and does not fence snapshot writes on them, so the next
snapshot rewrites the registry without those rows; a restart that finds the same
rows again restores the same way and warns again. Any other `private_payload` row
still refuses restore. Other per-record construction failures leave later valid rows
restorable while marking recovery incomplete and fencing writes. A legacy record
with no execution-context field retains the ordinary Global compatibility path;
an explicitly malformed field does not take that fallback. Existing crash recovery
resets interrupted task states and withdraws active runs' auto-approve grants.

`save_progress` writes `TASK_PROGRESS.md` beside a spec only for persistent runs
with a spec path. Its elapsed time runs from the run's `started_at` to its
`finished_at`, or to now while the run has none: a resume clears `finished_at`
as it stamps a new `started_at`, as a restart does. Ad-hoc saved
plans have no spec file and create no project-visible progress file. Progress writes are best-effort; `load_checkpoint` returns no
checkpoint when it cannot read one and otherwise recognizes completed task titles.
A resume reads the same lines through `load_checkpoint_steps`, which names each
completed task by the number and the title on its line, and `run` skips a step only
when both match. Two steps of one plan can share a title, and a title alone would
also skip the one that did not pass. A completed step the new plan gives another
number therefore runs again.
A start reads the file whatever started it (`kirocrew run`, `task_run`, a chat, Slack, a
schedule), and carries on only a run that did not complete and whose spec text is the
same: `save_progress` writes a short hash of the text on a `**Text:**` line, and
`load_checkpoint_steps` returns no checkpoint for a file whose `**Status:**` is
`completed` or whose hash is another one. So a schedule whose last run failed skips the
steps that run passed. A file with no `**Text:**` line, from an earlier version, is taken
as written for this text. Which folder a run works in does not depend on these two lines: a finished run's file still ties its spec to the old `{spec_stem}` folder (see the work-dir bullet). These lines count only above `## Tasks`, and an error, which can
be a command's output, is written indented, so no line of it reads as the file's own.
A save rewrites the file in place, so it keeps its owner, group, mode and ACL, and
it claims the room the file grows into before it changes a byte: on a local
filesystem that overwrites in place (not a copy-on-write one such as btrfs or ZFS,
nor a network mount), a save that runs out of space leaves the previous checkpoint
whole. It is not a rename, so a process killed in the middle of the rewrite itself
can still leave a mixed file.

These writes are not a transaction across task snapshots, workflow-run files,
project checkpoints, workspaces or external effects. A process exit after commit
but before reply can leave an unacknowledged task. Cancellation after a successful
write can likewise leave disk ahead of an in-memory rollback until a later persist.
Durability inherits `atomic_write`'s fsync/platform limits and does not provide
cross-process writer coordination or repair deleted files.

### Task diagnostics and retention

Persistent tasks keep their execution context and diagnostic state in the ordinary
task record; there is no separate hidden member snapshot or protected-session
diagnostic scope. Incognito and Temporary tasks skip durable task persistence
according to the captured mode. Ordinary credential redaction, authorization and
provider-retention controls remain independent requirements.
